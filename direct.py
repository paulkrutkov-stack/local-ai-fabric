"""Isolated direct GGUF pilot; preserve installed Fabric R3.1 and Ollama files."""
from __future__ import annotations
import hashlib, re, subprocess, threading, time
from pathlib import Path
import fabric

MODELS={
'fabric-qwen35-direct':{'ollama':'qwen3.6:35b','arch':'qwen35moe','quant':'Q4_K_M','sha':'d372de8e934898a59e6ccfabc3368474711384d8f1fd4d22d87a3f0a45400cdc'},
'fabric-80b-q2-direct':{'ollama':'hf.co/unsloth/Qwen3-Coder-Next-GGUF:UD-Q2_K_XL','arch':'qwen3next','quant':'Q2_K','sha':'0d2a9559ca1f30a1fcba6b8c31947f371e43039ca589fbccc567059a1579dc0d'},
}
SEED=20261230

def need(ok,msg):
    if not ok:raise RuntimeError(msg)

def source_path(show,model):
    need(show.get('model_info',{}).get('general.architecture')==model['arch'],'MODEL_ARCH_CHANGED')
    need(show.get('details',{}).get('quantization_level')==model['quant'],'MODEL_QUANT_CHANGED')
    expected='sha256-'+model['sha']
    matches=set()
    for line in show.get('modelfile','').splitlines():
        if not re.match(r'^FROM\s+',line):continue
        p=Path(re.sub(r'^FROM\s+','',line).strip().strip('"')).resolve()
        if p.name==expected and p.is_file():matches.add(p)
    need(len(matches)==1,'EXACT_MODEL_BLOB_NOT_FOUND')
    p=matches.pop()
    with p.open('rb') as f:need(f.read(4)==b'GGUF','NOT_A_GGUF')
    return p

def verify_blob(root,alias,model):
    show=fabric.call(fabric.OLLAMA+'/api/show',{'model':model['ollama']},timeout=30)
    p=source_path(show,model)
    memo=root/'controller'/'direct_blob_verified.json'
    try:verified=fabric.read_json(memo)
    except (OSError,ValueError):verified={}
    st=p.stat()
    identity={'path':str(p),'size':st.st_size,'mtime_ns':st.st_mtime_ns,'sha256':model['sha']}
    if verified.get(alias)!=identity:
        print('VERIFY_BLOB_SHA256 '+alias+' SIZE_GIB='+str(round(st.st_size/1024**3,2)),flush=True)
        with p.open('rb') as f:h=hashlib.file_digest(f,'sha256').hexdigest()
        now=p.stat()
        need(h==model['sha'] and (st.st_size,st.st_mtime_ns)==(now.st_size,now.st_mtime_ns),'MODEL_BLOB_HASH_MISMATCH')
        verified[alias]=identity
        fabric.atomic_json(memo,verified)
    print('MODEL_BLOB_OK='+alias+' ARCH='+model['arch']+' QUANT='+model['quant'],flush=True)
    return p

class AliasServer(fabric.Server):
    def __init__(self,root,model,profile,log_dir,alias,thinking_off):
        super().__init__(root,model,profile,log_dir)
        self.alias=alias;self.thinking_off=thinking_off
    def start(self):
        # R3.1 lifecycle and memory watchdog, but explicit truthful model alias.
        need(not fabric.active_ollama(),'OLLAMA_MODEL_LOADED_STOP_IT_FIRST')
        m=fabric.memory();g=fabric.gpu()
        need(m['available_mib']>=self.profile.required_mib(),'NOT_ENOUGH_FREE_RAM_FOR_PROFILE')
        need(g['free_mib']>=4096,'NOT_ENOUGH_FREE_VRAM')
        need(fabric.port_free(11435),'BACKEND_PORT_BUSY')
        exe=fabric.runtime(self.root)
        self.log_dir.mkdir(parents=True,exist_ok=True)
        args=[str(exe),'-m',str(self.model),'--host','127.0.0.1','--port','11435','--api-key',self.token,'--alias',self.alias,'--cors-origins','localhost','--jinja',*self.profile.args()]
        if self.thinking_off:args+=['--chat-template-kwargs','{"enable_thinking":false}']
        self.fd=(self.log_dir/'server.log').open('wb');self.started=time.monotonic()
        try:
            self.proc=subprocess.Popen(args,stdout=self.fd,stderr=subprocess.STDOUT,cwd=exe.parent,env=self.profile.env(),creationflags=getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
            self.thread=threading.Thread(target=self.watch,name='memory-watch',daemon=True);self.thread.start()
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                self.check()
                try:
                    if fabric.call(fabric.BACKEND+'/health',token=self.token,timeout=2).get('status')=='ok':
                        found=fabric.call(fabric.BACKEND+'/v1/models',token=self.token,timeout=3)
                        need(any(x.get('id')==self.alias for x in found.get('data',[])),'WRONG_BACKEND_MODEL')
                        self.ready_seconds=time.monotonic()-self.started
                        print('SERVER_READY '+self.alias+' '+self.profile.name+' '+str(round(self.ready_seconds,2))+'s',flush=True)
                        return self
                except (OSError,ValueError):pass
                time.sleep(.5)
            raise RuntimeError('BACKEND_READY_TIMEOUT')
        except BaseException:self.stop();raise
    def watch(self):
        low=high=0
        while not self.stop_event.wait(2):
            try:
                if self.proc.poll() is not None:return
                m=fabric.memory();a=m['available_mib'];c=m['commit_pct']
                self.min_ram=min(self.min_ram,a);self.max_commit=max(self.max_commit,c)
                low=low+1 if a<2048 else 0
                high=high+1 if c>=88 else 0
                if time.monotonic()-self.last_print>30:
                    self.last_print=time.monotonic()
                    print(f'WATCH {self.alias} RAM={a}MiB COMMIT={c:.1f}% PROCESS_READ={fabric.format_gib(fabric.proc_reads(self.proc))}GiB',flush=True)
                if a<512 or low>=3 or high>=3:raise RuntimeError('DIRECT_MEMORY_SAFETY_GATE')
            except Exception as exc:
                self.failure=str(exc);self.stop_event.set();self.kill_owned();return

def respond(server,prompt,max_tokens):
    server.check();t=time.monotonic();read0=fabric.proc_reads(server.proc)
    body={'model':server.alias,'messages':[{'role':'user','content':prompt}],'stream':False,'temperature':0,'top_p':1,'seed':SEED,'max_tokens':max_tokens}
    r=fabric.call(fabric.BACKEND+'/v1/chat/completions',body,server.token,1200)
    server.check()
    choice=r['choices'][0];message=choice['message'];usage=r.get('usage',{})
    return {'text':message.get('content') or '','reasoning_chars':len(message.get('reasoning_content') or message.get('reasoning') or ''),'finish':choice.get('finish_reason'),'prompt_tokens':usage.get('prompt_tokens'),'output_tokens':usage.get('completion_tokens'),'wall_seconds':round(time.monotonic()-t,2),'profile':server.profile.name,'min_ram_mib':server.min_ram,'max_commit_pct':server.max_commit,'process_read_gib':fabric.format_gib(fabric.delta(read0,fabric.proc_reads(server.proc)))}
