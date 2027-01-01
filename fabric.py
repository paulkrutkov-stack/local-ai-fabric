"""Local AI Memory Fabric R3.1: profile calibration + loopback OpenAI API gateway."""
from __future__ import annotations
import argparse, contextlib, ctypes, hashlib, hmac, json, os, re, secrets, signal, socket, subprocess, sys, threading, time
from dataclasses import dataclass,asdict
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request,error

GIB=1024**3; MIB=1024**2
MODEL_FILE='Qwen3-Coder-Next-UD-IQ4_XS.gguf'
MODEL_SHA='abf56d7fe8a0a99c15d220c13de4aa57b69cfba6ef4c2a007b56e34d7b40cd11'
MODEL_SIZE=38429272064
FABRIC='fabric-80b-iq4'
OLLAMA_MODELS={'fabric-qwen35':'qwen3.6:35b','fabric-80b-q2':'hf.co/unsloth/Qwen3-Coder-Next-GGUF:UD-Q2_K_XL'}
OLLAMA='http://127.0.0.1:11434'; BACKEND='http://127.0.0.1:11435'; GATEWAY='http://127.0.0.1:11436'
MAX_BODY=8*1024**2; OUT_TOKENS=256

class FabricError(RuntimeError):pass
def need(ok,code):
    if not ok:raise FabricError(code)
def atomic_json(path,value):
    tmp=path.with_name(path.name+'.'+secrets.token_hex(4)+'.tmp')
    try:
        with tmp.open('x',encoding='utf8') as f:json.dump(value,f,indent=2,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)
def read_json(path):return json.loads(path.read_text('utf8'))
class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
OPENER=request.build_opener(request.ProxyHandler({}),NoRedirect())
def open_local(url,body=None,token=None,timeout=30):
    need(any(url.startswith(x+'/') for x in (OLLAMA,BACKEND,GATEWAY)),'NONLOCAL_BACKEND_DENIED')
    headers={'Content-Type':'application/json'}
    if token:headers['Authorization']='Bearer '+token
    data=json.dumps(body,ensure_ascii=False).encode('utf8') if body is not None else None
    return OPENER.open(request.Request(url,data=data,headers=headers),timeout=timeout)
def call(url,body=None,token=None,timeout=30):
    with open_local(url,body,token,timeout) as r:return json.load(r)
def format_gib(n):return round(n/GIB,3) if n is not None else None

def memory():
    if os.name=='nt':
        from ctypes import wintypes as w
        class PI(ctypes.Structure):
            _fields_=[('cb',w.DWORD)]+[(s,ctypes.c_size_t) for s in ('CommitTotal','CommitLimit','CommitPeak','PhysicalTotal','PhysicalAvailable','SystemCache','KernelTotal','KernelPaged','KernelNonpaged','PageSize')]+[(s,w.DWORD) for s in ('HandleCount','ProcessCount','ThreadCount')]
        x=PI();x.cb=ctypes.sizeof(x)
        ps=ctypes.WinDLL('psapi',use_last_error=True);fn=ps.GetPerformanceInfo;fn.argtypes=[ctypes.POINTER(PI),w.DWORD];fn.restype=w.BOOL
        if not fn(ctypes.byref(x),x.cb):raise ctypes.WinError(ctypes.get_last_error())
        return {'available_mib':int(x.PhysicalAvailable*x.PageSize/MIB),'total_mib':int(x.PhysicalTotal*x.PageSize/MIB),'commit_pct':100*x.CommitTotal/max(1,x.CommitLimit)}
    data={}
    for line in Path('/proc/meminfo').read_text().splitlines():
        k,v=line.split(':',1);data[k]=int(v.strip().split()[0])
    return {'available_mib':data['MemAvailable']//1024,'total_mib':data['MemTotal']//1024,'commit_pct':100*data['Committed_AS']/max(1,data['CommitLimit'])}
def helper(argv,timeout=15):
    return subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf8',errors='replace',timeout=timeout,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
def gpu():
    p=helper(['nvidia-smi','--query-gpu=name,memory.total,memory.free,memory.used','--format=csv,noheader,nounits'])
    need(p.returncode==0,'NVIDIA_SMI_FAILED')
    lines=[l.split(',') for l in p.stdout.strip().splitlines() if l.strip()];need(len(lines)==1,'R3_EXPECTS_ONE_NVIDIA_GPU')
    name,total,free,used=[x.strip() for x in lines[0]];return {'name':name,'total_mib':int(total),'free_mib':int(free),'used_mib':int(used)}
def physical_reads():
    if os.name!='nt':return None
    try:
        p=helper(['powershell.exe','-NoProfile','-NonInteractive','-Command',"$v=Get-CimInstance Win32_PerfRawData_PerfDisk_PhysicalDisk -Filter \"Name='_Total'\"; if($v){$v.DiskReadBytesPersec.ToString([Globalization.CultureInfo]::InvariantCulture)}"],20)
        return int(p.stdout.strip()) if p.returncode==0 and p.stdout.strip().isdigit() else None
    except (OSError,subprocess.TimeoutExpired,ValueError):return None
def proc_reads(proc):
    if os.name!='nt' or proc is None:return None
    try:
        from ctypes import wintypes as w
        class IOC(ctypes.Structure):_fields_=[(s,ctypes.c_ulonglong) for s in ('ReadOperationCount','WriteOperationCount','OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]
        k=ctypes.WinDLL('kernel32',use_last_error=True);f=k.GetProcessIoCounters;f.argtypes=[w.HANDLE,ctypes.POINTER(IOC)];f.restype=w.BOOL
        x=IOC();return int(x.ReadTransferCount) if f(w.HANDLE(int(proc._handle)),ctypes.byref(x)) else None
    except (OSError,AttributeError):return None
def delta(a,b):return b-a if a is not None and b is not None and b>=a else None
@dataclass(frozen=True)
class Profile:
    name:str; host_mib:int; direct:str; context:int
    def __post_init__(self):
        need(self.host_mib in (4096,6144,8192,10240,12288,14336),'INVALID_HOST_CACHE')
        need(self.direct in ('0','1','auto'),'INVALID_DIRECT_IO')
        need(self.context in (4096,8192,16384,32768),'INVALID_CONTEXT')
    def args(self):return ['-c',str(self.context),'-np','1','-t','8','--moe-cache-fit','--moe-cache-host-mib',str(self.host_mib),'--load-mode','mmap','--cache-ram','0']
    def env(self):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith(('LLAMA_ARG_','LLAMA_MOE_CACHE_')) and k.upper()!='LLAMA_API_KEY'}
        if self.direct=='auto':env.pop('LLAMA_MOE_CACHE_DIRECT_IO',None)
        else:env['LLAMA_MOE_CACHE_DIRECT_IO']=self.direct
        return env
    def required_mib(self):return self.host_mib+6500+max(0,(self.context-4096)//8)
def profiles(available,context):
    b=Profile('8G-direct',8192,'1',context);out=[b]
    largest=max([h for h in (8192,10240,12288,14336) if Profile('x',h,'1',context).required_mib()<=available],default=8192)
    if largest>8192:out.append(Profile(f'{largest//1024}G-direct',largest,'1',context))
    out.append(Profile('8G-mmap',8192,'0',context))
    if largest>8192:out.append(Profile(f'{largest//1024}G-mmap',largest,'0',context))
    return out
# Identical hashes observed on the user's actual 4K and 16K runs.
REFERENCE_HASHES=('83191c8916a9e56e2f57736a032a3576fd66b01004b8f885454feebefcf6a197','2e89bd22183373e9fc88050d703e8a84f79d485d30b62d48726afee60e4ff132')
def day_profiles(available,context):
    out=[Profile(f'{h//1024}G-direct',h,'1',context) for h in (4096,6144,8192,10240,12288,14336)]
    return [p for p in reversed(out) if p.required_mib()<=available][:1]
def reference_matches(r):
    return tuple(x.get('output_sha256') for x in r.get('runs',[]))==REFERENCE_HASHES
def compare_workloads(results):
    baseline=next((r for r in results if r['profile']['name']=='8G-direct' and r['status']=='PASS'),None)
    for r in results:
        if r['status']!='PASS':continue
        hashes=[x['output_sha256'] for x in r['runs']]
        r['matches_baseline']=bool(baseline and hashes==[x['output_sha256'] for x in baseline['runs']])
    return bool(baseline)
def choose(results):
    valid=[r for r in results if r.get('status')=='PASS' and r.get('matches_baseline',True) and r.get('min_ram_mib',0)>=2048 and r.get('tok_s',0)>0]
    if not valid:return None
    maxspeed=max(r['tok_s'] for r in valid);close=[r for r in valid if r['tok_s']>=0.95*maxspeed]
    if all(r.get('disk_read_gib') is not None for r in close):return min(close,key=lambda r:(r['disk_read_gib'],r['profile']['host_mib'],-r['tok_s']))
    return min(close,key=lambda r:(r['profile']['host_mib'],-r['tok_s']))
def port_free(port):
    with socket.socket() as s:
        if os.name=='nt':s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        try:s.bind(('127.0.0.1',port));return True
        except OSError:return False
def verify_file(root):
    p=root/'models'/MODEL_FILE;need(p.is_file() and p.stat().st_size==MODEL_SIZE,'IQ4_MODEL_MISSING_OR_SIZE_MISMATCH')
    memo=root/'controller'/'iq4_verified.json';ident={'size':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns,'sha256':MODEL_SHA}
    try:
        if read_json(memo)==ident:return p
    except (OSError,ValueError):pass
    print('VERIFY_IQ4_SHA256 (one-time)...',flush=True)
    with p.open('rb') as f:h=hashlib.file_digest(f,'sha256').hexdigest()
    need(h==MODEL_SHA and p.stat().st_mtime_ns==ident['mtime_ns'],'IQ4_SHA256_MISMATCH');atomic_json(memo,ident);return p
def runtime(root):
    paths=list((root/'b13801').rglob('llama-server.exe'));need(len(paths)==1,'B13801_SERVER_NOT_FOUND_OR_AMBIGUOUS');return paths[0]
def active_ollama():
    try:obj=call(OLLAMA+'/api/ps',timeout=4)
    except error.URLError as e:
        if isinstance(e,error.HTTPError):raise FabricError('OLLAMA_PS_HTTP_FAILED') from e
        if isinstance(e.reason,ConnectionRefusedError) or getattr(e.reason,'winerror',None)==10061:return set()
        raise FabricError('OLLAMA_PS_UNAVAILABLE') from e
    need(isinstance(obj.get('models'),list),'OLLAMA_PS_INVALID')
    return {str(m.get('name') or m.get('model')) for m in obj['models']}
def stop_owned_ollama(model):
    if model in active_ollama():
        call(OLLAMA+'/api/generate',{'model':model,'prompt':'','keep_alive':0,'stream':False},timeout=30)
        deadline=time.monotonic()+30
        while model in active_ollama() and time.monotonic()<deadline:time.sleep(.5)
        need(model not in active_ollama(),'OWNED_OLLAMA_UNLOAD_FAILED')

class Server:
    def __init__(self,root,model,profile,log_dir):
        self.root=root;self.model=model;self.profile=profile;self.log_dir=log_dir;self.token=secrets.token_hex(24);self.proc=None;self.fd=None;self.thread=None;self.stop_event=threading.Event();self.mutex=threading.RLock();self.failure=None;self.min_ram=10**9;self.max_commit=0.0;self.started=0.;self.ready_seconds=0.;self.last_print=0.
    def start(self):
        need(not active_ollama(),'OLLAMA_MODEL_LOADED_STOP_IT_FIRST')
        m=memory();g=gpu();need(m['available_mib']>=self.profile.required_mib(),'NOT_ENOUGH_FREE_RAM_FOR_PROFILE');need(g['free_mib']>=4096,'NOT_ENOUGH_FREE_VRAM');need(port_free(11435),'BACKEND_PORT_BUSY')
        exe=runtime(self.root);self.log_dir.mkdir(parents=True,exist_ok=True)
        args=[str(exe),'-m',str(self.model),'--host','127.0.0.1','--port','11435','--api-key',self.token,'--alias',FABRIC,'--cors-origins','localhost',*self.profile.args()]
        self.fd=(self.log_dir/'server.log').open('wb');self.started=time.monotonic()
        try:
            self.proc=subprocess.Popen(args,stdout=self.fd,stderr=subprocess.STDOUT,cwd=exe.parent,env=self.profile.env(),creationflags=getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
            self.thread=threading.Thread(target=self.watch,name='memory-watch',daemon=True);self.thread.start()
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                self.check()
                try:
                    if call(BACKEND+'/health',token=self.token,timeout=2).get('status')=='ok':
                        found=call(BACKEND+'/v1/models',token=self.token,timeout=3)
                        need(any(m.get('id')==FABRIC for m in found.get('data',[])),'WRONG_BACKEND_MODEL')
                        self.ready_seconds=time.monotonic()-self.started;print(f'SERVER_READY {self.profile.name} {self.ready_seconds:.1f}s',flush=True);return self
                except (OSError,ValueError):pass
                time.sleep(.5)
            raise FabricError('BACKEND_READY_TIMEOUT')
        except BaseException:self.stop();raise
    def check(self):
        if self.failure:raise FabricError(self.failure)
        need(self.proc is not None and self.proc.poll() is None,'BACKEND_EXITED')
    def watch(self):
        low=high=0
        while not self.stop_event.wait(2):
            try:
                if self.proc.poll() is not None:return
                m=memory();a=m['available_mib'];c=m['commit_pct'];self.min_ram=min(self.min_ram,a);self.max_commit=max(self.max_commit,c)
                low=low+1 if a<1024 else 0;high=high+1 if c>92 else 0
                if time.monotonic()-self.last_print>30:
                    self.last_print=time.monotonic();print(f'WATCH {self.profile.name} RAM={a}MiB COMMIT={c:.1f}% PROCESS_READ={format_gib(proc_reads(self.proc))}GiB',flush=True)
                if a<512 or low>=3 or high>=3:raise FabricError('MEMORY_SAFETY_GATE')
            except Exception as e:
                self.failure=str(e);self.stop_event.set();self.kill_owned();return
    def kill_owned(self):
        with self.mutex:
            p=self.proc
            if p is None or p.poll() is not None:return
            try:
                if os.name=='nt':p.send_signal(signal.CTRL_BREAK_EVENT)
                else:p.send_signal(signal.SIGINT)
                p.wait(timeout=5)
            except (OSError,subprocess.TimeoutExpired):
                try:p.terminate();p.wait(timeout=5)
                except (OSError,subprocess.TimeoutExpired):
                    if p.poll() is None:p.kill();p.wait(timeout=10)
    def stop(self):
        self.stop_event.set();self.kill_owned()
        if self.thread and self.thread is not threading.current_thread():self.thread.join(timeout=4)
        if self.fd:self.fd.close()
    def complete(self,prompt):
        self.check();d0=physical_reads();p0=proc_reads(self.proc);start=time.monotonic()
        r=call(BACKEND+'/completion',{'prompt':prompt,'n_predict':OUT_TOKENS,'temperature':0,'seed':42,'ignore_eos':True,'cache_prompt':False,'stream':False,'return_tokens':False},self.token,600)
        self.check();d1=physical_reads();p1=proc_reads(self.proc)
        t=r.get('timings',{});n=int(t.get('predicted_n',0));ms=float(t.get('predicted_ms',0));need(OUT_TOKENS<=n<=OUT_TOKENS+4 and ms>0,'BENCHMARK_TOKEN_COUNT_MISMATCH')
        return {'tokens':n,'decode_ms':ms,'tok_s':1000*n/ms,'prompt_tokens':int(t.get('prompt_n',0)),'prompt_ms':float(t.get('prompt_ms',0)),'disk_read_gib':format_gib(delta(d0,d1)),'process_read_gib':format_gib(delta(p0,p1)),'wall_s':round(time.monotonic()-start,2),'output_sha256':hashlib.sha256(str(r.get('content','')).encode()).hexdigest()}

PROMPTS=("Write detailed Python source code implementing an immutable event log with revision-aware payment reconciliation, integer largest-remainder allocation, validation, clear error messages, tests and documentation. Start with Python source code.\n", "Write a detailed technical design for a local architectural drawing parser: immutable input, normalized primitives, view graph, geometric constraints, uncertainty, tests, and safe failure handling. Include pseudocode and detailed test cases.\n")
def cache_log(path):
    result={'gpu_cache_mib':None,'host_cache_mib':None,'direct_io':'NOT_LOGGED','fallback':False}
    if not path.is_file():return result
    with path.open('r',encoding='utf8',errors='replace') as f:
        for line in f:
            for field,key in (('moe-cache-mib','gpu_cache_mib'),('moe-cache-host-mib','host_cache_mib')):
                m=re.search(r'--'+field+r'\s*:\s*(\d+)',line)
                if m:result[key]=int(m.group(1))
            if 'reading the uploaded experts with direct I/O' in line:result['direct_io']='CONFIRMED_LOG'
            if 'direct I/O read failed' in line or 'no direct I/O for' in line:result['fallback']=True
    return result
def benchmark(root,context,day=False):
    model=verify_file(root);need(not active_ollama(),'OLLAMA_MODEL_LOADED_STOP_IT_FIRST')
    now=time.strftime('%Y%m%d-%H%M%S');folder=root/'controller'/'benchmarks'/(now+'-'+secrets.token_hex(3));folder.mkdir(parents=True)
    mem=memory();print('PREFLIGHT',json.dumps({'memory':mem,'gpu':gpu()},ensure_ascii=False),flush=True)
    results=[];candidates=day_profiles(mem['available_mib'],context) if day else profiles(mem['available_mib'],context)
    need(candidates,f'NO_SAFE_DAY_PROFILE: available={mem["available_mib"]}MiB minimum={Profile("4G-direct",4096,"1",context).required_mib()}MiB context={context}')
    for prof in candidates:
        r={'profile':asdict(prof),'status':'SKIPPED','runs':[]};results.append(r);server=None
        try:
            if memory()['available_mib']<prof.required_mib():raise FabricError('NOT_ENOUGH_FREE_RAM_FOR_PROFILE')
            print('PROFILE',prof,flush=True);server=Server(root,model,prof,folder/prof.name).start()
            for prompt in PROMPTS:
                result=server.complete(prompt);r['runs'].append(result);print('RUN',json.dumps(result),flush=True)
            r.update(status='PASS',tok_s=round(1000*sum(x['tokens'] for x in r['runs'])/sum(x['decode_ms'] for x in r['runs']),3),
                disk_read_gib=round(sum(x['disk_read_gib'] for x in r['runs']),3) if all(x['disk_read_gib'] is not None for x in r['runs']) else None,
                min_ram_mib=server.min_ram,max_commit_pct=server.max_commit,ready_s=server.ready_seconds)
        except Exception as e:r['reason']=str(e);r['status']='SKIPPED' if 'NOT_ENOUGH_FREE_RAM' in str(e) else 'FAIL';print('PROFILE_'+r['status'],str(e),flush=True)
        finally:
            if server:server.stop()
            r['observed_cache']=cache_log(folder/prof.name/'server.log')
            atomic_json(folder/'results.json',{'context':context,'model_sha256':MODEL_SHA,'results':results})
        time.sleep(2)
    if day:
        for r in results:
            if r['status']=='PASS':r['matches_baseline']=reference_matches(r)
        baseline_ok=any(r.get('matches_baseline') for r in results)
    else:baseline_ok=compare_workloads(results)
    winner=choose(results) if baseline_ok else None
    report={'version':1,'model_sha256':MODEL_SHA,'context':context,'results':results,'baseline_ok':baseline_ok,'winner':winner}
    atomic_json(folder/'results.json',report)
    print('=== SUMMARY ===',flush=True)
    for r in results:print(r['profile']['name'],r['status'],r.get('tok_s'),r.get('disk_read_gib'),r.get('min_ram_mib'),r.get('reason',''), 'MATCH='+str(r.get('matches_baseline','N/A')),flush=True)
    print('REPORT='+str(folder/'results.json'),flush=True)
    need(winner,'NO_SAFE_MATCHING_PROFILE_PASSED_PREVIOUS_PROFILE_UNCHANGED')
    atomic_json(root/'controller'/'best_profile.json',{'version':1,'model_sha256':MODEL_SHA,'profile':winner['profile'],'benchmark':str(folder/'results.json')})
    print('BEST_PROFILE='+winner['profile']['name'],flush=True);print('FABRIC_BENCHMARK=PASS',flush=True)

def calibrated_profiles(root,context):
    # The completed on-disk reports are the source of truth, not just the last winner.
    # Older reports remain available after a daytime calibration.
    records={}
    for path in sorted((root/'controller'/'benchmarks').glob('*/results.json')):
        try:
            d=read_json(path)
            if d.get('version')!=1 or d.get('context')!=context or d.get('model_sha256')!=MODEL_SHA or not d.get('baseline_ok'):continue
            for r in d['results']:
                p=Profile(**r['profile'])
                if p.context!=context or p.direct!='1' or not reference_matches(r) or not r.get('matches_baseline') or not choose([r]):continue
                records[(p.host_mib,p.direct)]=r
        except (OSError,ValueError,KeyError,TypeError,FabricError):continue
    return list(records.values())
def selected_profile(root,context=None):
    if context is None:
        try:
            d=read_json(root/'controller'/'best_profile.json')
            need(d['version']==1 and d['model_sha256']==MODEL_SHA,'PROFILE_MODEL_CHANGED')
            context=Profile(**d['profile']).context
        except (OSError,ValueError,KeyError,TypeError,FabricError):context=4096
    available=memory()['available_mib']
    verified=calibrated_profiles(root,context)
    valid=[r for r in verified if Profile(**r['profile']).required_mib()<=available]
    winner=choose(valid)
    if winner:
        p=Profile(**winner['profile'])
        print(f'PROFILE_SELECTED={p.name} CONTEXT={context} AVAILABLE_MIB={available}',flush=True)
        return p
    raise FabricError(f'NO_CALIBRATED_PROFILE_FITS: context={context} available={available}MiB; run daytime benchmark at same context')
def validate_context(root,context):
    need(context==16384,'VALIDATION_EXPECTS_16K')
    p=selected_profile(root,context)
    folder=root/'controller'/'validation'/(time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3))
    folder.mkdir(parents=True)
    markers=('PINE-7391','COBALT-4826','AMBER-9163')
    lines=['Read all records. Remember the three labeled verification codes.']
    for i in range(1,901):
        lines.append(f'Record {i:04d}: standard inspection record for routine data validation.')
        if i in (20,450,875):
            j=(20,450,875).index(i);lines.append(f'VERIFICATION {chr(65+j)} = {markers[j]}')
    lines.append('Return only the three verification codes A, B, C in order, separated by spaces.')
    server=None
    try:
        server=Server(root,verify_file(root),p,folder).start()
        start=time.monotonic()
        r=call(BACKEND+'/v1/chat/completions',{'model':FABRIC,'messages':[{'role':'user','content':'\n'.join(lines)}],'stream':False,'temperature':0,'max_tokens':128},server.token,1800)
        server.check()
        answer=r['choices'][0]['message'].get('content') or ''
        n=int(r.get('usage',{}).get('prompt_tokens',0))
        order=all(x in answer for x in markers) and [answer.index(x) for x in markers]==sorted(answer.index(x) for x in markers)
        result={'profile':asdict(p),'prompt_tokens':n,'answer':answer,'matches':sum(x in answer for x in markers),'ordered':order,'seconds':round(time.monotonic()-start,2),'min_ram_mib':server.min_ram,'max_commit_pct':server.max_commit}
        result['pass']=10000<=n<context and order and server.min_ram>=2048
        atomic_json(folder/'results.json',result)
        print('LONG_CONTEXT',json.dumps(result,ensure_ascii=False),flush=True)
        print('REPORT='+str(folder/'results.json'),flush=True)
        need(result['pass'],'LONG_CONTEXT_VALIDATION_FAILED')
        print('FABRIC_LONG_CONTEXT=PASS',flush=True)
    finally:
        if server:server.stop()

class Dispatcher:
    def __init__(self,root,context=None):
        self.root=root;self.context=context;self.server=None;self.owned_ollama=None
    def stop_fabric(self):
        if self.server is not None:
            self.server.stop();self.server=None
    def prepare(self,alias):
        if alias==FABRIC:
            if self.owned_ollama:
                stop_owned_ollama(self.owned_ollama);self.owned_ollama=None
            need(not active_ollama(),'EXTERNAL_OLLAMA_MODEL_LOADED')
            if self.server:
                try:self.server.check();return BACKEND,FABRIC,self.server.token
                except FabricError:self.stop_fabric()
            model=verify_file(self.root);prof=selected_profile(self.root,self.context)
            self.server=Server(self.root,model,prof,self.root/'controller'/'serve_logs'/secrets.token_hex(5)).start()
            return BACKEND,FABRIC,self.server.token
        if alias in OLLAMA_MODELS:
            self.stop_fabric();model=OLLAMA_MODELS[alias]
            if self.owned_ollama and self.owned_ollama!=model:
                stop_owned_ollama(self.owned_ollama);self.owned_ollama=None
            loaded=active_ollama()
            need(not loaded-{model},'EXTERNAL_OLLAMA_MODEL_LOADED')
            # Only a model we load from an empty backend can be released by us.
            if not loaded:
                need(memory()['available_mib']>=12000,'NOT_ENOUGH_RAM_FOR_OLLAMA')
                self.owned_ollama=model
            return OLLAMA,model,None
        raise FabricError('UNKNOWN_MODEL')
    def close(self):
        self.stop_fabric()
        if self.owned_ollama:
            try:stop_owned_ollama(self.owned_ollama)
            except Exception as e:print('OLLAMA_UNLOAD_WARNING',str(e),flush=True)
            self.owned_ollama=None

def gateway_token(root):
    p=root/'controller'/'gateway_key.txt'
    if p.exists():
        key=p.read_text('ascii').strip();need(len(key)==48 and all(x in '0123456789abcdef' for x in key),'INVALID_GATEWAY_KEY_FILE');return key
    key=secrets.token_hex(24)
    with p.open('x',encoding='ascii') as f:f.write(key)
    return key
def request_body(body):
    need(isinstance(body,dict),'INVALID_JSON_BODY')
    need(isinstance(body.get('model'),str) and body['model'] in {FABRIC,*OLLAMA_MODELS},'UNKNOWN_MODEL')
    need(isinstance(body.get('messages'),list) and body['messages'],'MESSAGES_REQUIRED')
    need(not body.get('n') or body['n']==1,'ONLY_ONE_COMPLETION_SUPPORTED')
    return dict(body)
class GatewayHTTP(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False
    def __init__(self,addr,dispatcher,key):
        self.dispatcher=dispatcher;self.api_key=key;self.request_lock=threading.Lock()
        super().__init__(addr,Handler)
    def server_bind(self):
        if os.name=='nt':self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        return super().server_bind()
class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    def log_message(self,*args):pass
    def send_json(self,code,obj):
        data=json.dumps(obj,ensure_ascii=False).encode('utf8')
        self.send_response(code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def reject(self,code,msg):self.send_json(code,{'error':{'message':msg,'type':'fabric_error','code':code}})
    def authorized(self):
        if not hmac.compare_digest(self.headers.get('Authorization','').encode('utf8'),'Bearer '.encode()+self.server.api_key.encode('ascii')):
            self.reject(401,'FABRIC_API_KEY_REQUIRED');return False
        return True
    def do_GET(self):
        if not self.authorized():return
        if self.path=='/v1/models':
            self.send_json(200,{'object':'list','data':[{'id':x,'object':'model','owned_by':'local-fabric','created':0} for x in (FABRIC,*OLLAMA_MODELS)]})
        elif self.path=='/health':
            self.send_json(200,{'status':'ok','backend_loaded':self.server.dispatcher.server is not None})
        else:self.reject(404,'UNKNOWN_ENDPOINT')
    def do_POST(self):
        if not self.authorized():return
        if self.path!='/v1/chat/completions':self.reject(404,'ONLY_CHAT_COMPLETIONS_SUPPORTED');return
        try:
            n=int(self.headers.get('Content-Length') or '0')
            need(0<n<=MAX_BODY,'INVALID_BODY_SIZE')
            body=request_body(json.loads(self.rfile.read(n)))
        except (ValueError,FabricError,UnicodeError) as e:self.reject(400,str(e));return
        if not self.server.request_lock.acquire(blocking=False):self.reject(429,'FABRIC_BUSY_ONE_REQUEST_AT_A_TIME');return
        started=False
        try:
            host,model,token=self.server.dispatcher.prepare(body['model']);body['model']=model
            with open_local(host+'/v1/chat/completions',body,token,timeout=900) as response:
                ctype=response.headers.get('Content-Type','application/json')
                if body.get('stream') and 'text/event-stream' in ctype:
                    self.send_response(200);self.send_header('Content-Type',ctype);self.send_header('Cache-Control','no-cache');self.send_header('Connection','close');self.end_headers();started=True
                    # Forward SSE unchanged (tool-call fragments included).
                    for line in response:self.wfile.write(line);self.wfile.flush()
                else:
                    data=response.read(32*1024**2+1);need(len(data)<=32*1024**2,'BACKEND_RESPONSE_TOO_LARGE')
                    self.send_response(response.status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(data)));self.end_headers();started=True;self.wfile.write(data)
        except error.HTTPError as e:
            if not started:
                data=e.read(256*1024)
                self.send_response(e.code);self.send_header('Content-Type',e.headers.get('Content-Type','application/json'));self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:
            if not started:self.reject(503,str(e))
            else:print('STREAM_INTERRUPTED',type(e).__name__,flush=True)
        finally:self.server.request_lock.release()

@contextlib.contextmanager
def instance_lock(root):
    p=root/'controller'/'instance.lock'
    with p.open('a+b') as f:
        f.seek(0,2)
        if not f.tell():f.write(b'0');f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            except OSError as e:raise FabricError('FABRIC_ALREADY_RUNNING') from e
        else:
            import fcntl
            try:fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as e:raise FabricError('FABRIC_ALREADY_RUNNING') from e
        try:yield
        finally:
            f.seek(0)
            if os.name=='nt':msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(f.fileno(),fcntl.LOCK_UN)

def serve(root,context):
    key=gateway_token(root);dispatch=Dispatcher(root,context)
    need(port_free(11436),'GATEWAY_PORT_BUSY')
    server=GatewayHTTP(('127.0.0.1',11436),dispatch,key)
    print('FABRIC_GATEWAY_READY='+GATEWAY+'/v1',flush=True)
    print('API_KEY_FILE='+str(root/'controller'/'gateway_key.txt'),flush=True)
    print('MODELS='+','.join((FABRIC,*OLLAMA_MODELS)),flush=True)
    print('Local only. One request at a time. Ctrl+C to stop.',flush=True)
    try:server.serve_forever(poll_interval=.5)
    except KeyboardInterrupt:pass
    finally:server.server_close();dispatch.close()
    print('FABRIC_GATEWAY_STOPPED',flush=True)
def status(root):
    print('MEMORY',memory(),flush=True)
    try:print('GPU',gpu(),flush=True)
    except Exception as e:print('GPU_UNAVAILABLE',str(e),flush=True)
    try:print('OLLAMA_LOADED',sorted(active_ollama()),flush=True)
    except Exception as e:print('OLLAMA_UNAVAILABLE',str(e),flush=True)
    try:print('BEST_PROFILE',read_json(root/'controller'/'best_profile.json'),flush=True)
    except (OSError,ValueError):print('BEST_PROFILE=NOT_CALIBRATED',flush=True)
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path.home()/'Downloads/local_ai_fabric')
    parser.add_argument('action',choices=['benchmark','serve','status','validate'])
    parser.add_argument('--context',type=int,choices=[4096,8192,16384,32768])
    parser.add_argument('--day',action='store_true',help='calibrate a single direct I/O profile that fits current RAM')
    a=parser.parse_args();root=a.root.resolve()
    need(root.is_dir(),'FABRIC_ROOT_MISSING');(root/'controller').mkdir(exist_ok=True)
    if a.action=='status':status(root);return
    with instance_lock(root):
        if a.action=='benchmark':benchmark(root,a.context or 4096,a.day)
        elif a.action=='validate':validate_context(root,a.context or 16384)
        else:serve(root,a.context)

if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:print('FABRIC_CANCELLED',flush=True);sys.exit(130)
    except Exception as e:print('FABRIC_STOPPED='+str(e),flush=True);sys.exit(1)
