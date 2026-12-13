"""Per-file native aria2 tuning, with no proxy or extra file writers."""
import hashlib, json, re, time
from pathlib import Path
from urllib.parse import urlsplit
import http.client,ssl
CTX=ssl.create_default_context()
MB=1048576
STATE=Path(__file__).with_name('segment-boost.json')
view={}
state={}
rpc=None

def save(**values):
    state.update(values)
    tmp=STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(state),encoding='utf8')
    tmp.replace(STATE)

def call(method,*args):
    return rpc('aria2.'+method,list(args))

def publish(phase,**kw):
    global view
    view=dict(gid=state['gid'],phase=phase,name=Path(state['path']).name,**kw)

def check(url,size,offset):
    if not re.fullmatch(r'https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[^?#]+',url):return
    c=http.client.HTTPSConnection('huggingface.co',timeout=10,context=CTX)
    try:
        c.request('HEAD',urlsplit(url).path)
        r=c.getresponse()
        digest=r.headers.get('X-Linked-ETag','').strip('"')
        tag=r.headers.get('X-Xet-Hash','')
        u=urlsplit(r.headers.get('Location',''))
        if not (u.scheme=='https' and (u.hostname or '').endswith('.hf.co') and
                int(r.headers.get('X-Linked-Size',0))==size and
                all(re.fullmatch('[a-f0-9]{64}',v) for v in (digest,tag))):return
    finally:c.close()
    c=http.client.HTTPSConnection(u.hostname,timeout=10,context=CTX)
    try:
        c.request('GET',u.path+'?'+u.query,headers={'Range':f'bytes={offset}-{offset}'})
        r=c.getresponse()
        if (r.status==206 and r.headers.get('Content-Range')==f'bytes {offset}-{offset}/{size}'
                and r.headers.get('ETag','').strip('"')==tag and len(r.read(2))==1):return digest
    finally:c.close()

def plan(opts,hosts):
    split=int(opts['split'])
    per=int(opts['max-connection-per-server'])
    if not 0<split<=128 or not 0<per<=16:return []
    return [(n,min(n,16)) for n in (8,16,32,64,128)
            if n<=hosts*16 and n>=split and (n>split or min(n,16)>per) and min(n,16)>=per]

def eligible(r):
    return (r['status']=='active' and len(r.get('files',[]))==1 and not r.get('bittorrent')
            and int(r['totalLength'])>=4096*MB and int(r['totalLength'])-int(r['completedLength'])>=1024*MB
            and int(r['completedLength'])>0 and not r.get('verifiedLength')
            and r.get('verifyIntegrityPending')!='true' and Path(r['files'][0]['path']+'.aria2').is_file())

def alone():
    s=call('getGlobalStat')
    return int(s['numActive'])==1 and int(s['numWaiting'])==0

def apply(level,phase):
    g=state['gid']
    r=call('tellStatus',g)
    if not (alone() and eligible(r) and r['files'][0]['path']==state['path'] and
            int(r['totalLength'])==state['size']):return False
    split,per=level
    save(phase='normal')
    if call('changeOption',g,{'split':str(split),'max-connection-per-server':str(per)})!='OK':
        return False
    save(phase=phase,level=level,at=time.time(),warm=True)
    return True

def prepare(r,rate):
    global state
    gid=r['gid']
    f=r['files'][0]
    urls={x['uri'] for x in f['uris']}
    if not urls or any(not u.startswith('https://') for u in urls):return
    o=call('getOption',gid)
    if any(o.get(k) for k in ['header','http-user','http-passwd','http-proxy','all-proxy']):return
    if int(o.get('max-download-limit',0)) or o.get('continue')!='true' or o.get('allow-overwrite')=='true':return
    size=int(r['totalLength'])
    bits=''.join(format(int(c,16),'04b') for c in r['bitfield'])[:int(r['numPieces'])]
    idx=bits.rfind('0')
    if idx<0:return
    sha=o.get('checksum','').removeprefix('sha-256=')
    if not re.fullmatch('[0-9a-f]{64}',sha):
        if len(urls)!=1 or o.get('checksum'):return
        sha=check(next(iter(urls)),size,idx*int(r['pieceLength']))
    if not sha:return
    # Multiple mirrors are eligible only when aria2 already enforces the SHA-256.
    hosts=len({urlsplit(u).hostname for u in urls})
    levels=plan(o,hosts)
    state={}
    save(version=3,gid=gid,path=f['path'],size=size,sha=sha,phase='normal',history=[],
         best=rate,baseline=rate,best_level=[int(o['split']),int(o['max-connection-per-server'])],
         levels=levels[1:],restored=False)
    if levels and rate<32*MB:apply(levels[0],'trial')
    publish(state['phase'])

def verify():
    p=Path(state['path'])
    publish('checking')
    if p.stat().st_size!=state['size'] or Path(str(p)+'.aria2').exists():
        save(phase='mismatch')
    else:
        h=hashlib.sha256()
        with p.open('rb') as f:
            for buf in iter(lambda:f.read(4*MB),b''):h.update(buf)
        save(phase='verified' if h.hexdigest()==state['sha'] else 'mismatch')
    publish(state['phase'])

def step(r):
    phase=state['phase']
    if r['status']=='complete':
        if r['files'][0]['path']==state['path']:verify()
        else:save(phase='ended')
        return
    if r['status'] in ('removed','error'):
        save(phase='ended')
        publish('ended')
        return
    if r['status']!='active' or not alone():
        if phase=='trial':save(phase='normal')
        return
    servers=call('getServers',state['gid'])[0]['servers']
    effective=sum(int(x['downloadSpeed'])>0 for x in servers)
    publish(phase,connections=int(r['connections']),effective=effective)
    if phase!='trial':return
    now=time.time()
    done=int(r['completedLength'])
    elapsed=now-state['at']
    if state.get('warm'):
        if elapsed>=25 and done>0:save(warm=False,at=now,mark=done)
        return
    if elapsed<45:return
    rate=(done-state['mark'])/elapsed
    save(history=state['history']+[[state['level'],round(rate)]])
    if rate>state['best']*1.06:
        save(best=rate,best_level=state['level'],phase='boost')
        if state['levels']:
            level=state['levels'][0]
            save(levels=state['levels'][1:])
            apply(level,'trial')
    else:
        save(phase='normal')
        if done>state['mark']:apply(state['best_level'],'boost' if state['best']>state['baseline'] else 'normal')

def watch(func):
    global rpc,state
    rpc=func
    if STATE.exists():
        state=json.loads(STATE.read_text())
        if state.get('version')!=3:
            state={k:state[k] for k in ('gid','size','sha','path')}
            save(phase='normal',version=3)
        publish(state['phase'])
    seen=set()
    if state:seen.add(state['gid'])
    sample=None
    while True:
        time.sleep(3)
        try:
            if state.get('phase') in ('trial','boost','normal'):
                try:row=call('tellStatus',state['gid'])
                except Exception as exc:
                    if getattr(exc,'code',None)==400:save(phase='ended')
                    continue
                step(row)
                if row['status']=='active':continue
            if not alone():
                sample=None
                continue
            row=call('tellActive')[0]
            g=row['gid']
            if g in seen or not eligible(row):
                sample=None
                continue
            now=time.time()
            if not sample or sample[0]!=g:
                sample=(g,now,int(row['completedLength']))
            elif now-sample[1]>=30:
                rate=(int(row['completedLength'])-sample[2])/(now-sample[1])
                sample=None
                if rate>0:
                    seen.add(g)
                    prepare(row,rate)
        except Exception as exc:
            if state:publish('error',error=type(exc).__name__)
