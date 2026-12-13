"""Bounded per-file recovery for aria2 HTTP downloads."""
import json
from urllib.error import HTTPError, URLError
import ntpath
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

STATE_FILE = Path(__file__).with_name('download-recovery.json')
STALL_SECONDS = 300
DELAYS = (30, 120, 300)
MAX_RESUMES = len(DELAYS)
LIVE_STATES = {'active', 'waiting', 'paused'}
# Keep options that preserve access, integrity, and safe continuation.
COPY_OPTIONS = {
    'checksum', 'check-integrity', 'header', 'referer', 'user-agent',
    'http-user', 'http-passwd', 'all-proxy', 'all-proxy-user', 'all-proxy-passwd',
    'http-proxy', 'https-proxy', 'no-proxy', 'http-proxy-user', 'http-proxy-passwd',
    'https-proxy-user', 'https-proxy-passwd', 'connect-timeout', 'timeout',
    'retry-wait', 'max-tries', 'min-split-size', 'file-allocation', 'max-download-limit',
}


def lookup(rpc,gid):
    try:
        return rpc('aria2.tellStatus',[gid])
    except HTTPError as exc:
        if exc.code!=400:
            raise
        message=json.loads(exc.read()).get('error',{}).get('message','')
        if message!=f'GID {gid} is not found':
            raise
        return None


def identity(path):
    return ntpath.normcase(ntpath.normpath(path)) if path else ''


def record_for(row, now, attempts=0):
    return {'name':row['name'], 'path':row['path'], 'bytes':row['completed'],
            'last':now, 'seen':now, 'attempts':attempts, 'phase':'', 'note':''}


class Recovery:
    def __init__(self, state_path=STATE_FILE, clock=time.time):
        self.path = state_path
        self.clock = clock
        self.files = {}
        self.terminal = {}
        self.initialized = False
        self.last_poll = None
        try:
            state = json.loads(self.path.read_text(encoding='utf-8'))
            self.files = state['files']
            self.terminal = state['terminal']
            self.initialized = True
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def save(self):
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'files':self.files,'terminal':self.terminal},ensure_ascii=False),
                             encoding='utf-8')
        temporary.replace(self.path)

    @staticmethod
    def single_http(status, row):
        files = status.get('files') or []
        if len(files)!=1 or status.get('bittorrent') or not row['path']:
            return []
        if identity(files[0].get('path'))!=identity(row['path']):
            return []
        return list(dict.fromkeys(
            value for uri in files[0].get('uris',[])
            if (value:=uri.get('uri','')) and urlsplit(value).scheme in ('https','http')
            and not (urlsplit(value).hostname=='127.0.0.1' and urlsplit(value).path.startswith('/segment-'))
        ))

    def pending(self, state, reason):
        state.update(phase='pending', note=reason, seen=self.clock())
        self.save()

    def begin(self, state, phase, now):
        state.update(phase=phase, last=now, seen=now, note='')
        if phase!='park':
            state['attempts']+=1
        if phase=='requeue':
            state['next_gid']=secrets.token_hex(8)
            state['sent']=False
        self.save()

    def advance(self, gid, state, live, rpc, now):
        phase = state['phase']
        current = lookup(rpc,gid)
        # A manual action involving the same path takes precedence.
        for other, item in live.items():
            if other not in (gid,state.get('next_gid')) and identity(item['path'])==identity(state['path']):
                self.files.pop(gid,None)
                return

        if phase=='requeue':
            next_gid=state['next_gid']
            replacement=lookup(rpc,next_gid) if state.get('sent') else None
            if replacement:
                state.update(phase='',last=now,seen=now,bytes=int(replacement.get('completedLength') or 0))
                self.files[next_gid]=self.files.pop(gid)
                self.save()
                return
            if state.get('sent'):
                if now-state['last']>=15:
                    self.pending(state,'无法确认续传任务，需人工检查')
                return
            if not current or current.get('status')!='error' or current.get('errorCode')!='2':
                self.pending(state,'原任务已不可续传')
                return
            urls=self.single_http(current,state)
            path=Path(state['path'])
            if not urls or not path.is_absolute():
                self.pending(state,'缺少可用的原始下载地址')
                return
            partial=path.with_name(path.name+'.aria2')
            if (path.exists() or state['bytes']>0) and not partial.is_file():
                self.pending(state,'缺少断点记录，需人工确认')
                return
            old_options=rpc('aria2.getOption',[gid])
            if old_options is None:
                self.pending(state,'无法读取原下载设置')
                return
            options={key:value for key,value in old_options.items() if key in COPY_OPTIONS}
            options.update({'gid':next_gid,'dir':str(path.parent),'out':path.name,'continue':'true',
                            'always-resume':'true','auto-file-renaming':'false','allow-overwrite':'false',
                            'split':'8','max-connection-per-server':'8'})
            state.update(sent=True,last=now)
            self.save()
            if rpc('aria2.addUri',[urls,options])==next_gid:
                self.files[next_gid]=self.files.pop(gid)
                state.update(phase='',last=now,seen=now)
                self.save()
            return

        if not current:
            self.pending(state,'无法确认当前任务状态')
            return
        status=current['status']
        downloaded=int(current.get('completedLength') or 0)
        if phase in ('pause','park'):
            if status=='active' and (downloaded!=state['bytes']
                    or current.get('verifyIntegrityPending')=='true' or 'verifiedLength' in current
                    or 0<int(current.get('totalLength') or 0)<=downloaded):
                if phase=='pause':
                    state['attempts']-=1
                state.update(phase='',bytes=downloaded,last=now,seen=now)
            elif status=='active' and self.single_http(current,state):
                next_phase='unpause' if phase=='pause' else 'park_check'
                state['phase']=next_phase
                self.save()
                if rpc('aria2.pause',[gid])!=gid:
                    state.update(phase='',last=now)
            elif status=='active':
                self.pending(state,'当前文件类型无法安全自动续传')
            elif status=='error' and current.get('errorCode')=='2':
                if phase=='pause':
                    state['attempts']-=1
                state['phase']=''
            else:
                state.update(phase='',last=now,seen=now)
            return
        if phase=='park_check':
            if status=='paused':
                self.pending(state,'三次自动续传后仍无进展')
            elif status=='active' and now-state['last']>=30:
                self.pending(state,'三次自动续传后仍无进展')
            elif status not in LIVE_STATES:
                state['phase']=''
            return
        if phase=='unpause':
            if status=='active' and downloaded==state['bytes'] and now-state['last']<30:
                return
            if status=='paused':
                if rpc('aria2.unpause',[gid])==gid:
                    state.update(phase='',last=now,seen=now)
                elif now-state['last']>=30:
                    self.pending(state,'续传未能恢复，需人工检查')
            else:
                state.update(phase='',last=now,seen=now)

    def observe(self, live, finished, rpc):
        now=self.clock()
        if self.last_poll is not None and now-self.last_poll<5:
            return
        self.last_poll=now
        # Do not reopen old failures when enabling the monitor for the first time.
        new=[gid for gid in finished if gid not in self.terminal]
        for gid in new:
            self.terminal[gid]=now
        if not self.initialized:
            self.initialized=True
            new=[]
        if len(self.terminal)>2000:
            self.terminal=dict(list(self.terminal.items())[-1000:])

        live_paths={identity(item['path']):gid for gid,item in live.items() if item.get('path')}
        for gid in new:
            item=finished[gid]
            if (item.get('error_code')=='2' and item.get('path') and
                    identity(item['path']) not in live_paths and gid not in self.files):
                self.files[gid]=record_for(item,now)

        for gid,item in live.items():
            if not item.get('path'):
                continue
            state=self.files.setdefault(gid,record_for(item,now))
            if state['phase']=='pending':
                if item['status']=='active' and item['completed']>state['bytes']:
                    state.update(phase='',note='',attempts=0,bytes=item['completed'],last=now)
                else:
                    continue
            if state['phase']=='delay':
                if (item['status']=='active' and item['completed']==state['bytes']
                        and state['action']=='pause' and
                        (not item.get('total') or item['completed']<item['total'])):
                    state['seen']=now
                    continue
                state.update(phase='',note='',last=now,bytes=item['completed'])
            if state['phase']:
                continue
            if item['status']!='active' or item['completed']>state['bytes'] or now-state['seen']>30:
                state.update(bytes=item['completed'],last=now)
            state['seen']=now

        # Write the observations before making a single, targeted RPC change.
        self.save()
        remaining_action=1
        for gid in list(self.files):
            if gid not in self.files:
                continue
            state=self.files[gid]
            item=live.get(gid)
            end=finished.get(gid)
            if end and end['status']=='complete':
                self.files.pop(gid,None)
                continue
            if live_paths.get(identity(state['path']),gid) not in (gid,state.get('next_gid')):
                self.files.pop(gid,None)
                continue
            if state['phase']=='pending':
                continue
            if state['phase']=='delay':
                if end and (end['status']!='error' or end.get('error_code')!='2'):
                    state.update(phase='',note='')
                elif not item and state['action']=='pause' and not end:
                    continue
                else:
                    if end:
                        state['action']='requeue'
                    if now<state['due'] or not remaining_action:
                        continue
                    self.begin(state,state['action'],now)
            if not state['phase']:
                action=None
                if end and end['status']=='error' and end.get('error_code')=='2':
                    action='requeue'
                elif (item and item['status']=='active' and now-state['last']>=STALL_SECONDS
                      and (not item.get('total') or item['completed']<item['total'])):
                    action='pause'
                elif not item and end:
                    if state['attempts'] and end['status']=='error':
                        self.pending(state,'续传后仍出错')
                    else:
                        self.files.pop(gid,None)
                    continue
                elif not item and now-state['seen']>600:
                    self.files.pop(gid,None)
                    continue
                else:
                    continue
                if state['attempts']<MAX_RESUMES:
                    delay=DELAYS[state['attempts']]
                    state.update(phase='delay',action=action,due=now+delay,
                                 note='等待第 %d 次续传' % (state['attempts']+1))
                    continue
                if action=='requeue':
                    self.pending(state,'三次自动续传后仍超时')
                    continue
                if not remaining_action:
                    continue
                self.begin(state,'park',now)
            if not remaining_action:
                continue
            remaining_action-=1
            try:
                self.advance(gid,state,live,rpc,now)
            except (URLError, OSError):
                if now-state['last']>=30:
                    self.pending(state,'无法确认续传状态，需人工检查')
        self.save()

    def status(self):
        return {gid:{'name':entry['name'],'path':entry['path'],'attempts':entry['attempts'],
                     'pending':entry['phase']=='pending','phase':entry['phase'],'reason':entry['note']}
                for gid,entry in self.files.items() if entry['attempts'] or entry['phase'] in ('delay','pending')}
