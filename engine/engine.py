"""Range adapter for isolated native aria2 workers. No production RPC mutations."""
import concurrent.futures as cf, hashlib, http.server, json, os, re, secrets, shutil
import subprocess, sys, threading, time, urllib.request as web, urllib.error
from pathlib import Path
from urllib.parse import urlsplit,unquote

ROOT=Path(__file__).resolve().parent
ARIA = Path(os.getenv("ARIA2C") or shutil.which("aria2c") or "aria2c.exe")
M=1048576
DELAYS=(30,120,300)
SLOTS=16
LEVELS=tuple(2_000_000_000//(2**i) for i in range(8))
def tier(n):
    return next((v for v in LEVELS if n>=v),0)

def gaps(size,used):
    start=0
    for a,b in sorted(used):
        if a>start:yield start,a
        start=max(b,start)
    if start<size:yield start,size

def seed(size):
    spans=[(0,size)]
    while len(spans)<SLOTS:
        a,b=max(spans,key=lambda x:x[1]-x[0])
        if not tier(b-a):break
        m=(a+b)//2
        spans.remove((a,b))
        spans.extend([(a,m),(m,b)])
    return [[a,b,-1] for a,b in sorted(spans)]


def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def atomic(path,data):
    tmp=path.with_suffix('.'+secrets.token_hex(5)+'.tmp')
    tmp.write_text(json.dumps(data),encoding='utf8')
    for n in range(10):
        try:tmp.replace(path);return
        except PermissionError:time.sleep(.05)
    tmp.replace(path)

def probe(url,expected=None):
    with web.urlopen(web.Request(url,method='HEAD'),timeout=12) as r:
        tag=r.headers.get('ETag','')
        size=int(r.headers['Content-Length'])
    if not re.fullmatch(r'"[^"]+"',tag) or size<16:raise ValueError('No strong ETag')
    if not expected and urlsplit(url).hostname=='huggingface.co':
        import http.client
        c=http.client.HTTPSConnection('huggingface.co',timeout=12)
        try:
            u=urlsplit(url)
            c.request('HEAD',u.path+('?'+u.query if u.query else ''))
            h=c.getresponse().headers
            if h.get('X-Xet-Hash')==tag.strip('"') and int(h.get('X-Linked-Size',0))==size:
                expected=h.get('X-Linked-ETag','').strip('"')
        finally:c.close()
    if not re.fullmatch('[a-fA-F0-9]{64}',expected or ''):raise ValueError('Need SHA256')
    meta=dict(url=url,size=size,tag=tag,sha=expected.lower())
    with section(meta,size-2,size-1) as r:
        if len(r.read(3))!=2:raise ValueError('Range unavailable')
    return meta

def section(meta,a,b):
    req=web.Request(meta['url'],headers={'Range':f'bytes={a}-{b}','If-Range':meta['tag'],'Accept-Encoding':'identity'})
    r=web.urlopen(req,timeout=60)
    if not (r.status==206 and r.headers.get('Content-Range')==f"bytes {a}-{b}/{meta['size']}"
            and r.headers.get('Content-Length')==str(b-a+1) and r.headers.get('ETag')==meta['tag']
            and r.headers.get('Content-Encoding','identity')=='identity'):
        r.close()
        raise ValueError('Source changed or ignored range')
    return r

class Server(http.server.ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=180
    def start(self):
        self.routes={}
        self.lock=threading.RLock()
        self.opened=self.peak=0
        threading.Thread(target=self.serve_forever,daemon=True).start()
        return self

class Adapter(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def send_error(self,*args):
        try:super().send_error(*args)
        except OSError:pass
    def do_GET(self):
        s=self.server
        part=s.routes.get(self.path)
        if not part:return self.send_error(404)
        m=re.fullmatch('bytes=([0-9]+)-([0-9]*)',self.headers.get('Range','bytes=0-'))
        if not m:return self.send_error(416)
        a,b=int(m[1]),int(m[2] or part.size-1)
        if not 0<=a<=b<part.size:return self.send_error(416)
        with s.lock:
            if part.opened>=8 or s.opened>=128:return self.send_error(503)
            s.opened+=1
            part.opened+=1
            part.peak=max(part.peak,part.opened)
            s.peak=max(s.peak,s.opened)
        try:
            self.connection.settimeout(60)
            partial='Range' in self.headers
            sent=False
            stream=None
            stop=0
            try:
                while a<=b and s.routes.get(self.path) is part:
                    # A delegated extent stays in the parent's local coordinate
                    # space. Never fetch it again or use its padding at assembly.
                    with part.lock:
                        end,delegated=part.boundary(a,b+1)
                    if delegated and stream:
                        stream.close()
                        stream=None
                    if not delegated and (not stream or a>=stop):
                        if stream:stream.close()
                        stop=end
                        stream=section(part.job.meta,part.lo+a,part.lo+stop-1)
                    if not sent:
                        self.send_response(206 if partial else 200)
                        if partial:self.send_header('Content-Range',f'bytes {a}-{b}/{part.size}')
                        self.send_header('Accept-Ranges','bytes')
                        self.send_header('Content-Length',str(b-a+1))
                        self.end_headers()
                        sent=True
                    if delegated:
                        buf=bytes(min(65536,end-a))
                    else:
                        buf=stream.read(min(65536,end-a,stop-a))
                        if not buf:break
                        with part.lock:
                            allowed,now_delegated=part.boundary(a,a+len(buf))
                            if now_delegated:continue
                            buf=buf[:allowed-a]
                            part.account(a,a+len(buf))
                    self.wfile.write(buf)
                    a+=len(buf)
            except ValueError:
                part.fatal='源文件或分段响应异常'
                if not sent:self.send_error(409)
            except urllib.error.HTTPError as e:
                if e.code in (401,403,404,410,416):part.fatal='HTTP '+str(e.code)
                if e.code==429:
                    delay=e.headers.get('Retry-After','60')
                    part.job.cool=time.time()+max(60,int(delay) if delay.isdigit() else 60)
                if not sent:self.send_error(503)
            except OSError:
                if not sent:self.send_error(503)
            finally:
                if stream:stream.close()
        except OSError:pass
        finally:
            with s.lock:
                s.opened-=1
                part.opened-=1

class Part:
    def __init__(self,job,i):
        self.job=job
        self.i=i
        self.lo,hi,self.parent=job.layout[i][:3]
        self.size=hi-self.lo
        self.holes=sorted((a-self.lo,b-self.lo) for a,b,k,*_ in job.layout if k==i)
        self.owned=self.size-sum(b-a for a,b in self.holes)
        self.path=job.work/('%02d.bin'%i)
        self.ctrl=Path(str(self.path)+'.aria2')
        self.mark=self.path.with_suffix('.json')
        self.opened=self.peak=self.count=self.speed=0
        self.lock=threading.RLock()
        self.ranges=[]
        self.fatal=''
        self.future=None
        self.saved=json.loads(self.mark.read_text()) if self.mark.exists() else dict(tries=0,status='waiting',due=0)
        if self.saved['status']=='done':
            if self.path.is_file() and self.path.stat().st_size==self.size and digest(self.path)==self.saved['digest']:
                self.count=self.owned
            else:self.update(status='pending',error='分段校验失败')
        elif self.path.exists() and not self.ctrl.exists():self.update(status='pending',error='缺少断点记录')
        elif self.saved['status']=='running':self.retry('进程中断')
        self.last=time.monotonic()
        self.sample=(self.last,self.count)

    def update(self,**kw):
        self.saved.update(kw)
        atomic(self.mark,self.saved)

    def retry(self,reason):
        t=self.saved['tries']
        if self.fatal or t>=3:self.update(status='pending',error=self.fatal or reason)
        else:self.update(status='retry',due=time.time()+DELAYS[t],error=reason)

    def boundary(self,a,end):
        for x,y in self.holes:
            if x<=a<y:return min(end,y),True
            if x>a:return min(end,x),False
        return end,False

    def candidate(self):
        if self.saved['status']!='running' or self.saved['tries'] or self.fatal or not self.count or self.count>=self.owned:return None
        with self.lock:
            return max(((b-a,a,b) for a,b in gaps(self.size,self.ranges+self.holes)
                        if b-a>=LEVELS[-1]),default=None)

    def account(self,a,b):
        with self.lock:
            spans=[]
            for x,y in sorted(self.ranges+[(a,b)]):
                if spans and x<=spans[-1][1]:spans[-1]=(spans[-1][0],max(y,spans[-1][1]))
                else:spans.append((x,y))
            self.ranges=spans
            count=sum(y-x for x,y in spans)
            if count>self.count:self.last=time.monotonic()
            self.count=count

    def snapshot(self):
        now=time.monotonic()
        t,n=self.sample
        if now-t>=1:
            self.speed=max(0,int((self.count-n)/(now-t)))
            self.sample=(now,self.count)
        return dict(index=self.i+1,parent=self.parent+1,completed=self.count,total=self.owned,connections=self.opened,
                    speed=self.speed if self.saved['status']=='running' else 0,**{k:v for k,v in self.saved.items() if k!='digest'})

    def run(self,s):
        token='/'+secrets.token_hex(24)
        s.routes[token]=self
        try:
            if self.path.exists() and not self.ctrl.exists():
                self.update(status='pending',error='缺少断点记录')
                return
            self.update(status='running',tries=self.saved['tries']+int(self.saved['status']=='retry'),error='')
            self.last=time.monotonic()
            args=[str(ARIA),'--no-conf','--enable-rpc=false','--stop-with-process='+str(os.getpid()),
                  '--file-allocation=none','--auto-file-renaming=false','--allow-overwrite=false','--continue=true',
                  '--always-resume=true','--auto-save-interval=2','--max-tries=5','--retry-wait=2',
                  '--timeout=60','--connect-timeout=60','--no-proxy=127.0.0.1','--no-netrc=true',
                  '-j1','-x8','-s8','-k1M','--piece-length=1M','-d',str(self.job.work),'-o',self.path.name,
                  'http://127.0.0.1:'+str(s.server_port)+token]
            with subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as p:
                while p.poll() is None:
                    if self.fatal or time.monotonic()-self.last>=300:
                        p.terminate()
                        p.wait()
                        break
                    time.sleep(.25)
                rc=p.returncode
            if not rc and self.path.stat().st_size==self.size and not self.ctrl.exists():
                self.count=self.owned
                self.update(status='done',digest=digest(self.path))
            elif rc in (9,13,16,17,18):self.update(status='pending',error='aria2 '+str(rc))
            else:self.retry('aria2 '+str(rc))
        except Exception as e:self.update(status='pending',error=type(e).__name__)
        finally:s.routes.pop(token,None)

class Job:
    def __init__(self,meta,dst):
        self.meta=meta
        self.dst=Path(dst)
        self.work=self.dst.with_name('.'+self.dst.name+'.segments')
        self.work.mkdir(exist_ok=True)
        self.cool=0
        self.phase='waiting'
        self.error=''
        self.mapfile=self.work/'layout.json'
        if self.mapfile.exists():
            prior=json.loads(self.mapfile.read_text())
            if prior['sha']!=meta['sha'] or prior['size']!=meta['size']:raise ValueError('identity')
            self.layout=prior['ranges']
        else:
            if any(self.work.iterdir()):raise ValueError('preexisting work')
            self.layout=seed(meta['size'])
            self.persist()
        self.parts=[Part(self,i) for i in range(len(self.layout))]
        list(self.extents())
        self.merge=None
        self.started=time.time()

    def persist(self):
        atomic(self.mapfile,dict(sha=self.meta['sha'],size=self.meta['size'],ranges=self.layout))

    def split(self,p):
        with p.lock:
            candidate=p.candidate()
            if candidate and (sum(x.size for x in self.parts)+candidate[0]//2>2*self.meta['size']):return None
            if not candidate:return None
            length,a,b=candidate
            cut=(a+b)//2
            child_id=len(self.layout)
            self.layout.append([p.lo+cut,p.lo+b,p.i,tier(length)])
            try:self.persist()
            except Exception:
                self.layout.pop()
                raise
            p.holes=sorted(p.holes+[(cut,b)])
            p.owned-=b-cut
            child=Part(self,child_id)
            self.parts.append(child)
            return child

    def extents(self):
        cursor=0
        for pos,i,a,n in sorted((p.lo+a,p.i,a,b-a) for p in self.parts
                                for a,b in gaps(p.size,p.holes)):
            if pos!=cursor:raise ValueError('extent coverage')
            yield self.parts[i],a,n
            cursor+=n
        if cursor!=self.meta['size']:raise ValueError('extent length')

    def assemble(self):
        self.phase='checking'
        temp=self.work/('merge-'+secrets.token_hex(6))
        try:
            if self.dst.exists() or Path(str(self.dst)+'.aria2').exists():raise FileExistsError()
            with temp.open('xb') as out:
                for p,offset,n in self.extents():
                    with p.path.open('rb') as f:
                        f.seek(offset)
                        while n:
                            buf=f.read(min(n,2*M))
                            if not buf:raise ValueError('short segment')
                            out.write(buf)
                            n-=len(buf)
                out.flush()
                os.fsync(out.fileno())
            if temp.stat().st_size!=self.meta['size'] or digest(temp)!=self.meta['sha']:
                self.error='SHA-256 校验失败'
                self.phase='pending'
                return
            if Path(str(self.dst)+'.aria2').exists():raise FileExistsError()
            if os.name=='nt':temp.rename(self.dst)
            else:os.link(temp,self.dst)
            self.phase='complete'
        except Exception as e:
            self.phase='pending'
            self.error=type(e).__name__

def tick(jobs,pool,server,limit=16):
    running=lambda j:sum(p.future is not None and not p.future.done() for p in j.parts)
    free=limit-sum(map(running,jobs))
    for job in jobs:
        if job.phase in ('complete','pending','checking') or running(job):continue
        states={p.saved['status'] for p in job.parts}
        if states=={'done'} and job.merge is None:
            job.mergeAt=time.time()-job.started
            job.phase='checking'
            job.merge=pool.submit(job.assemble)
        elif states<= {'done','pending'}:job.phase='pending'
    for _ in range(free):
        candidates=[]
        for j in jobs:
            if j.phase not in ('waiting','active') or j.cool>time.time():continue
            p=next((p for p in j.parts if (p.future is None or p.future.done()) and not p.opened
                    and p.saved['status'] in ('waiting','retry') and p.saved['due']<=time.time()),None)
            if p:candidates.append((running(j),p))
        if candidates:
            p=min(candidates,key=lambda x:x[0])[1]
        else:
            choices=[(c[0],part) for j in jobs if j.phase=='active' and j.cool<=time.time()
                     for part in j.parts if (c:=part.candidate())]
            if not choices:break
            _,parent=max(choices,key=lambda x:x[0])
            p=parent.job.split(parent)
            if not p:continue
        p.job.phase='active'
        p.future=pool.submit(p.run,server)
