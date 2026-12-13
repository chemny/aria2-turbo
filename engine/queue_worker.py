from engine import *
import logging, msvcrt
QUEUE=ROOT/'queue'
SNAP=ROOT/'status.json'

def register(url,directory,name,sha):
    directory=Path(directory).resolve()
    name=name or unquote(urlsplit(url).path.rsplit('/',1)[-1])
    if not name or name in ('.','..') or re.search(r'[<>:"/\\|?*\x00-\x1f]',name) or name.rstrip(' .')!=name or os.path.isreserved(name):
        return 'standard'
    dst=directory/name
    key=hashlib.sha256(str(dst).casefold().encode()).hexdigest()[:24]
    ticket=QUEUE/(key+'.json')
    if ticket.exists():return 'range-'+key
    if (directory/('.'+name+'.segments')).exists():raise ValueError('Reserved segmented path')
    if dst.exists() or Path(str(dst)+'.aria2').exists():return 'standard'
    if urlsplit(url).scheme!='https' or not (sha or urlsplit(url).hostname=='huggingface.co'):return 'standard'
    try:meta=probe(url,sha or None)
    except Exception:return 'standard'
    if meta['size']<LEVELS[-1]:return 'standard'
    directory.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(directory).free<3*meta['size']+M*512:return 'standard'
    QUEUE.mkdir(exist_ok=True)
    temp=QUEUE/(secrets.token_hex(16)+'.new')
    atomic(temp,dict(meta=meta,path=str(dst),created=time.time()))
    try:temp.rename(ticket)
    except FileExistsError:pass
    return 'range-'+key

def snapshot(key,j):
    parts=[p.snapshot() for p in j.parts]
    n=sum(p['completed'] for p in parts)
    if j.phase=='complete' and not getattr(j,'bench_logged',False):
        atomic(ROOT/(key+'.metrics'),dict(bytes=j.meta['size'],seconds=time.time()-j.started,
               mergeAt=getattr(j,'mergeAt',0),count=len(parts),tries=sum(p['tries'] for p in parts),
               levels=[x[3] for x in j.layout if len(x)>3],
               parents=[x[2]+1 for x in j.layout if len(x)>3]))
        j.bench_logged=True
    return dict(gid='range-'+key,name=j.dst.name,dir=str(j.dst.parent),path=str(j.dst),
                total=j.meta['size'],completed=n,connections=sum(p['connections'] for p in parts),
                pct=round(100*n/j.meta['size'],2),speed_bps=sum(p['speed'] for p in parts),
                status='waiting' if j.phase=='waiting' else 'active' if j.phase=='checking' else j.phase,
                stage=j.phase,parts=parts,error=j.error,seconds=round(time.time()-j.started,1))

def recycle(work):
    # Only the engine's own verified temporary pieces may go to the Recycle Bin.
    if any(not re.fullmatch(r'(?:[0-9]+\.(bin|json)|layout\.json)',x.name) or not x.is_file() for x in work.iterdir()):return
    subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
        "Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($env:RANGE_WORK,'OnlyErrorDialogs','SendToRecycleBin','ThrowException')"],
        env=dict(os.environ,RANGE_WORK=str(work)),timeout=30,check=True,creationflags=subprocess.CREATE_NO_WINDOW)

def capacity():
    try:
        from rpc_client import call
        rows = call("aria2.tellActive", [["connections", "gid"]])
        return max(0,16-sum(max(1,(int(r['connections'])+7)//8) for r in rows))
    except Exception:return 0

def run():
    QUEUE.mkdir(exist_ok=True)
    jobs={}
    server=Server(('127.0.0.1',0),Adapter).start()
    pool=cf.ThreadPoolExecutor(max_workers=18)
    while True:
        try:
            tickets=list(QUEUE.glob('*.json'))
            if not tickets and not jobs:
                time.sleep(3)
                continue
            for file in tickets:
                if file.stem in jobs:continue
                data=json.loads(file.read_text())
                j=Job(data['meta'],data['path'])
                if j.dst.exists():
                    j.phase='complete' if j.dst.is_file() and digest(j.dst)==j.meta['sha'] else 'pending'
                    if j.phase=='pending':j.error='目标文件已存在'
                elif Path(str(j.dst)+'.aria2').exists():
                    j.phase='pending'
                    j.error='已有普通下载任务'
                jobs[file.stem]=j
            tick(list(jobs.values()),pool,server,capacity())
            rows=[snapshot(key,j) for key,j in jobs.items()]
            atomic(SNAP,dict(at=time.time(),rows=rows))
            for key,j in list(jobs.items()):
                if j.phase=='complete' and (ROOT/(key+'.ack')).exists():
                    (QUEUE/(key+'.json')).rename(QUEUE/(key+'.'+str(time.time_ns())+'.done'))
                    jobs.pop(key)
                    (ROOT/(key+'.ack')).rename(QUEUE/(key+'.'+str(time.time_ns())+'.logged'))
                    pool.submit(recycle,j.work)
            if not jobs:atomic(SNAP,dict(at=time.time(),rows=[]))
        except Exception as e:logging.warning('%s',type(e).__name__)
        time.sleep(1)

if __name__=='__main__':
    if sys.argv[1]=='submit':
        print(register(sys.argv[2],sys.argv[3],os.environ.get('RANGE_NAME',''),os.environ.get('RANGE_SHA','')))
    elif sys.argv[1]=='run':
        logging.basicConfig(filename=str(ROOT/'worker.log'),level=logging.WARNING)
        with (ROOT/'worker.lock').open('ab') as lock:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            run()
