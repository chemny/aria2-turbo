"""Read-only aria2 sampling. Supplement, never replace, the existing project history."""
import json, logging, math, re, time, sqlite3, ntpath
from contextlib import closing
from urllib.parse import quote, urlsplit, unquote
from urllib.request import urlopen
from threading import Thread
from pathlib import Path
import download_history as history
from download_recovery import Recovery

RANGE_ROOT = Path(__file__).resolve().parents[1] / 'engine'

def read_ranges(now):
    try:
        doc=json.loads((RANGE_ROOT/'status.json').read_text(encoding='utf8'))
        rows={}
        for x in doc['rows']:
            if not re.fullmatch('range-[0-9a-f]{24}',x['gid']):continue
            if now-doc['at']>30 and x['status']!='complete':
                x.update(stage='pending',error='分段服务未更新',speed_bps=0,connections=0)
            if x['stage']=='pending':x.update(status='paused',speed_bps=0)
            x['error_code']=None
            rows[x['gid']]=x
        return rows
    except (OSError,ValueError,TypeError,KeyError):return {}

FIELDS=['gid','status','totalLength','completedLength','downloadSpeed','connections','dir','files','errorCode','errorMessage']
def reason(item):
    if item.get('status')!='error':return ''
    msg=item.get('errorMessage') or ''
    match=re.search(r'(?:status(?: code)?[= :]+|HTTP/\d(?:\.\d)?\s+)([45]\d\d)\b',msg,re.I)
    if match:
        code=match[1]
        return 'HTTP '+code+' '+{'403':'访问被拒绝','404':'文件不存在','401':'需要验证','429':'请求过于频繁'}.get(code,'请求失败')
    for key,title in [('timed out','连接超时'),('resolve','域名解析失败'),('refused','连接被拒绝'),('certificate','证书验证失败'),('checksum','校验失败'),('disk space','磁盘空间不足')]:
        if key in msg.lower():return title
    code=str(item.get('errorCode',''))
    return '连接超时' if code=='2' else ('aria2 错误 '+code if code.isdigit() else '下载失败')

def convert(item):
    files=item.get('files') or [{}]
    first=files[0]
    path=first.get('path','')
    uri=(first.get('uris') or [{}])[0].get('uri','')
    name=ntpath.basename(path) or ntpath.basename(unquote(urlsplit(uri).path)) or item['gid']
    directory=ntpath.dirname(path) or item.get('dir','')
    if path.startswith('/'):directory=path.rsplit('/',1)[0]
    if len(files)>1:path=directory
    total=int(item.get('totalLength') or 0)
    done=int(item.get('completedLength') or 0)
    return dict(gid=item['gid'],name=name,dir=directory,path=path,status=item['status'],
                completed=done,total=total,pct=round(100*done/total,1) if total else None,
                connections=int(item.get('connections') or 0),speed_bps=int(item.get('downloadSpeed') or 0),
                error=reason(item),error_code=item.get('errorCode') if item.get('status')=='error' else None)

def record(rows):
    if not rows:return
    history.capture_stopped(rows)
    with closing(sqlite3.connect(history.DB,timeout=1)) as db,db:
        db.execute('CREATE TABLE IF NOT EXISTS transfer_details(id TEXT PRIMARY KEY,path TEXT,seconds REAL,reason TEXT)')
        db.executemany("""INSERT INTO transfer_details VALUES(?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET path=coalesce(nullif(excluded.path,''),path),
        seconds=coalesce(excluded.seconds,seconds),reason=coalesce(nullif(excluded.reason,''),reason)""",
        [('aria2:'+x['gid'],x['path'],x.get('seconds'),x['error']) for x in rows])

def recent(live=()):
    projects={}
    rank={'paused':0,'waiting':1,'active':2}
    for item in live:
        project=history.project_for(item.get('path'))
        state=item['status']
        if project and state in rank:
            key,_,member=project
            group=projects.setdefault(key,{})
            if member not in group or rank[state]>rank[group[member]]:
                group[member]=state

    with closing(sqlite3.connect(history.DB,timeout=1)) as db:
        history.setup(db)
        db.row_factory=sqlite3.Row
        details='transfer_details'
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='transfer_details'").fetchone():
            details='(SELECT NULL id,NULL path,NULL seconds,NULL reason WHERE 0)'
        sql=history.PROJECTS.split('SELECT MAX(CASE')[0]+"""
        SELECT MAX(CASE WHEN latest=1 THEN title END) name,
          SUM(bytes) bytes, MAX(ended) ended, MAX(CASE WHEN latest=1 THEN source END) source,
          CASE WHEN SUM(status='error')>0 THEN 'error' WHEN SUM(status='removed')>0 THEN 'removed' ELSE 'complete' END status,
          CASE WHEN COUNT(*)=1 THEN MAX(seconds) END seconds,
          GROUP_CONCAT(NULLIF(path,''), char(10)) paths, project,
          SUM(CASE WHEN project<>members.id THEN 1 ELSE 0 END) grouped,
          json_group_array(json_object('member',member,'name',name,'reason',reason,'id',members.id))
            FILTER (WHERE status='error') failures
        FROM members LEFT JOIN """+details+""" AS t USING(id)
        GROUP BY project ORDER BY ended DESC,project DESC"""
        result=[]
        for r in db.execute(sql):
            row=dict(r)
            paths=(row.pop('paths') or '').splitlines()
            live_members=projects.get(row.pop('project'),{})
            grouped=bool(row.pop('grouped'))
            try:row['path']=ntpath.commonpath(paths) if len(paths)>1 else (paths[0] if paths else '')
            except ValueError:row['path']=''

            failures=json.loads(row.pop('failures'))
            row['failed_files']=[
                {'name':item['member'] if grouped else item['name'],
                 'gid':item['id'].removeprefix('aria2:'),
                 'reason':'连接超时' if item['reason']=='aria2 错误 2' else (item['reason'] or '下载已中断')}
                for item in failures if item['member'] not in live_members
            ]
            if live_members:
                row['status']=max(live_members.values(),key=rank.__getitem__)
            elif grouped and row['status']=='error':
                row['status']='partial_error'
            result.append(row)
        return result

BATCH_STATE = Path(__file__).with_name('download-batch-state.json')


def model_file(uri):
    url=urlsplit(uri)
    parts=url.path.strip('/').split('/',4)
    if (url.scheme!='https' or url.netloc!='huggingface.co' or url.query or
            len(parts)!=5 or parts[2]!='resolve'):
        return None
    owner,repo,_,revision,path=map(unquote,parts)
    if not all(re.fullmatch(r'[A-Za-z0-9_.-]+', x) and x not in ('.','..')
               for x in (owner,repo,revision)):
        return None
    return (owner,repo,revision),path


class ModelSizes:
    def __init__(self):
        self.cache={}
        self.attempts={}
        self.worker=None

    def _fetch(self,repos):
        for owner,repo,revision in repos:
            key=(owner,repo,revision)
            url=f'https://huggingface.co/api/models/{owner}/{repo}/tree/{quote(revision)}?recursive=true'
            try:
                with urlopen(url,timeout=5) as response:
                    entries=json.loads(response.read(2_000_000))
                sizes={entry['path']:entry['size'] for entry in entries
                       if entry.get('type')=='file' and isinstance(entry.get('size'),int)}
            except (OSError,ValueError,TypeError,KeyError):
                continue
            if len(self.cache)>=64:self.cache.pop(next(iter(self.cache)),None)
            self.cache[key]=sizes

    def fill(self,raw,live,now):
        missing=set()
        for item in raw:
            row=live[item['gid']]
            files=item.get('files') or []
            if row['total'] or len(files)!=1:
                continue
            sources={match for entry in files[0].get('uris',[])
                     if (match:=model_file(entry['uri']))}
            if len(sources)!=1:
                continue
            repo,path=next(iter(sources))
            size=self.cache.get(repo,{}).get(path)
            if size and size>=row['completed']:
                row['total']=size
                row['pct']=round(row['completed']*100/size,1)
            elif repo not in self.cache and now-self.attempts.get(repo,0)>=60:
                missing.add(repo)
        if missing and (self.worker is None or not self.worker.is_alive()):
            repos=sorted(missing)[:4]
            self.attempts={key:at for key,at in self.attempts.items() if now-at<60}
            self.attempts.update((repo,now) for repo in repos)
            self.worker=Thread(target=self._fetch,args=(repos,),daemon=True)
            self.worker.start()


class Tracker:
    def __init__(self):
        self.members={}
        self.model_sizes=ModelSizes()
        self.recovery=Recovery()
        self.recovery_warning_at=0
        self.carried=0
        try:
            state=json.loads(BATCH_STATE.read_text(encoding='utf-8-sig'))
            self.resume=state if time.time()-state['at']<300 else None
        except (OSError,ValueError,KeyError,TypeError):
            self.resume=None
        self.live={}
        self.timers={}
        self.speed=[]
        self.progress=[]
        self.stopped=set()
        self.ready=False
        self.complete_count=0

    def collect(self,rpc):
        g=rpc('aria2.getGlobalStat')
        act=rpc('aria2.tellActive',[FIELDS])
        wait=[]
        for offset in range(0,int(g.get('numWaiting',0)),100):
            page=rpc('aria2.tellWaiting',[offset,100,FIELDS])
            wait.extend(page)
            if len(page)<100:break
        n=int(g.get('numStopped',g.get('numStoppedTotal',0)))
        count=int(g.get('numStoppedTotal',n))
        limit=min(n,max(30,count-self.complete_count)) if self.ready else n
        stops=[]
        for offset in range(0,limit,100):
            page=rpc('aria2.tellStopped',[-1-offset,min(100,limit-offset),FIELDS])
            stops.extend(page)
            if len(page)<100:break
        now=time.time()
        live={x['gid']:convert(x) for x in act+wait}
        self.model_sizes.fill(act+wait,live,now)
        stopped=[convert(x) for x in stops if x['gid'] not in live]
        finished={x['gid']:x for x in stopped}
        ranges=read_ranges(now)
        for gid,x in ranges.items():
            if x['status']=='complete':finished[gid]=x
            else:live[gid]=x
        for gid in self.live.keys()-live.keys()-finished.keys():
            if gid.startswith('range-'):continue
            try:
                item=convert(rpc('aria2.tellStatus',[gid,FIELDS]))
                if item['status'] in history.TERMINAL:finished[gid]=item
            except Exception:pass
        if live and not self.live:
            self.members.clear();self.progress.clear();self.speed.clear()
            self.carried=0
            if self.resume:
                prior=set(self.resume['live'])
                if prior.intersection(live):
                    self.carried=self.resume['completed']
                    self.members.update((gid,item) for gid,item in finished.items()
                                        if gid in prior and item['status']=='complete')
        self.resume=None
        for gid,x in self.live.items():
            if x['status']=='active' and gid in self.timers:
                timer=self.timers[gid]
                timer[0]+=max(0,now-timer[1])
        for gid,x in live.items():
            if x['status']=='active':
                if gid not in self.timers and (self.ready or not x['completed'] or gid in self.live):
                    self.timers[gid]=[0,now]
                if gid in self.timers:self.timers[gid][1]=now
        for gid,x in finished.items():
            if gid in self.timers:x['seconds']=round(self.timers[gid][0],1)
        pending=[x for gid,x in finished.items() if (gid,x['status']) not in self.stopped]
        if pending:
            record(list(reversed(pending)))
            self.stopped.update((x['gid'],x['status']) for x in pending)
        for gid in ranges.keys() & finished.keys():
            try:(RANGE_ROOT/(gid[6:]+'.ack')).touch()
            except OSError:pass
        for gid in self.live.keys()-live.keys():
            self.timers.pop(gid,None)
            x=finished.get(gid)
            if x and x['status']=='complete':self.members[gid]=x
            else:self.members.pop(gid,None)
        self.members.update(live)
        speed=int(g.get('downloadSpeed',0))+sum(x['speed_bps'] for x in ranges.values() if x['status']=='active')
        known_members=[item for item in self.members.values() if item['total']>0]
        unknown=len(self.members)-len(known_members)
        known_total=self.carried+sum(item['total'] for item in known_members)
        known_done=self.carried+sum(min(item['total'],item['completed']) for item in known_members)
        known_pct=round(100*known_done/known_total,2) if known_total else None
        known=known_pct is not None and not unknown
        total=known_total
        done=self.carried+sum(item['completed'] for item in self.members.values())
        pct=known_pct if known else None
        if self.live or live:
            self.speed.append([now,speed/1048576])
            self.speed=[p for p in self.speed if now-p[0]<=180]
            self.progress.append([now,known_pct,unknown])
            if len(self.progress)>720:self.progress=self.progress[::2]
        self.ready=True;self.complete_count=count;self.live=live
        active=[x for x in live.values() if x['status']=='active']
        waiting=[x for x in live.values() if x['status']!='active']
        paused=any(x['status']=='paused' for x in waiting)
        aria=dict(online=True,speed_bps=speed,upload_bps=int(g.get('uploadSpeed',0)),num_active=len(active),
                  num_waiting=len(waiting),num_stopped=count,active=active,waiting=waiting,stopped=stopped[:15])
        active_estimates=[
            math.ceil(max(0,item['total']-item['completed'])/item['speed_bps'])
            for item in active if item['total']>0 and item['speed_bps']>0
        ]
        completed=self.carried+sum(min(item['total'],item['completed'])
                                  for gid,item in self.members.items() if gid not in live)
        try:
            pending_state=BATCH_STATE.with_suffix('.tmp')
            pending_state.write_text(json.dumps({'at':now,'completed':completed,'live':list(live)}),encoding='utf-8')
            pending_state.replace(BATCH_STATE)
        except OSError:
            pass
        try:
            self.recovery.observe({g:x for g,x in live.items() if not g.startswith('range-')}, {g:x for g,x in finished.items() if not g.startswith('range-')},rpc)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            if now-self.recovery_warning_at>=60:
                logging.warning('aria2 recovery check deferred (%s)',type(exc).__name__)
                self.recovery_warning_at=now
        return dict(recovery=self.recovery.status(),time=time.strftime('%Y-%m-%d %H:%M:%S'),aria2=aria,total_bytes=total if known and live else 0,
                    downloaded_bytes=done if live else 0,pct=pct if live else None,
                    eta_sec=math.ceil(max(0,total-done)/speed) if live and known and speed and not paused else None,
                    progress_scope={'percent':known_pct,'known_total':known_total,'known_done':known_done,'unknown':unknown},
                    active_estimate={'seconds':max(active_estimates,default=None),'count':len(active_estimates)},
                    speed_history=[v for t,v in self.speed],speed_curve=list(self.speed),progress_curve=list(self.progress))
