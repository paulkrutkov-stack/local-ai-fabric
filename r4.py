"""Fabric R4: direct GGUF per-model adaptive cache and local tools protocol."""
from __future__ import annotations
import argparse, hashlib, json, secrets, threading, time, sys
from urllib.error import HTTPError
from pathlib import Path
import fabric, direct

ROOT=Path.home()/'.local-ai-fabric-oss'
CONTEXT=16384
ALIASES=('fabric-qwen35','fabric-80b-q2','fabric-80b-iq4')
MODEL_MAP={
 'fabric-qwen35':direct.MODELS['fabric-qwen35-direct'],
 'fabric-80b-q2':direct.MODELS['fabric-80b-q2-direct'],
}
LONG_MARKERS=('PINE-7391','COBALT-4826','AMBER-9163')
VERSION=4

def need(ok,msg):
    if not ok:raise RuntimeError(msg)
def read_or(path,default):
    try:return fabric.read_json(path)
    except (OSError,ValueError):return default
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def model_sha(alias):
    return MODEL_MAP[alias]['sha'] if alias in MODEL_MAP else fabric.MODEL_SHA

def make_long_prompt():
    lines=['Read all records. Remember the three labeled verification codes.']
    for i in range(1,901):
        lines.append(f'Record {i:04d}: standard inspection record for routine data validation.')
        if i in (20,450,875):
            j=(20,450,875).index(i)
            lines.append(f'VERIFICATION {chr(65+j)} = {LONG_MARKERS[j]}')
    lines.append('Return only the three verification codes A, B, C in order, separated by spaces.')
    return '\n'.join(lines)

def long_valid(r):
    text=r.get('text','');n=r.get('prompt_tokens') or 0
    return (10000<=n<CONTEXT and all(x in text for x in LONG_MARKERS) and [text.index(x) for x in LONG_MARKERS]==sorted(text.index(x) for x in LONG_MARKERS) and r.get('min_ram_mib',0)>=2048)

def candidates(root,alias,available):
    if alias==fabric.FABRIC:
        # IQ4 already has reference-matched calibrated profiles.
        verified=fabric.calibrated_profiles(root,CONTEXT)
        verified=[x for x in verified if fabric.Profile(**x['profile']).required_mib()<=available]
        result=[]
        while verified:
            w=fabric.choose(verified)
            if not w:break
            result.append(fabric.Profile(**w['profile']));verified.remove(w)
        return result
    # 10G is the highest actually tested workload profile for the new models.
    # Lower ones require an independent qualification before serving.
    return [p for h in (10240,8192,6144,4096) if (p:=fabric.Profile(f'{h//1024}G-direct',h,'1',CONTEXT)).required_mib()<=available]

class R4Dispatcher:
    def __init__(self,root,runtime_sha):
        self.root=root;self.runtime_sha=runtime_sha;self.server=None;self.alias=None
        self.registry=root/'controller'/'r4_qualified_profiles.json'
    def close(self):
        if self.server:
            self.server.stop();self.server=None
        self.alias=None
    def path_for(self,alias):
        if alias==fabric.FABRIC:return fabric.verify_file(self.root)
        return direct.verify_blob(self.root,alias+"-direct",MODEL_MAP[alias])
    def qualification_key(self,alias,profile):
        return f'{VERSION}/{alias}/{model_sha(alias)}/{self.runtime_sha}/{profile.context}/{profile.host_mib}/{profile.direct}/jinja'
    def qualify(self,server,alias,profile):
        entries=read_or(self.registry,{})
        key=self.qualification_key(alias,profile)
        mark='FABRIC_R4_OK_7391'
        smoke=direct.respond(server,'Return exactly this marker: '+mark,64)
        need(smoke['text'].strip()==mark,'R4_MARKER_FAILED')
        need(smoke['min_ram_mib']>=2048,'R4_SMOKE_RAM_LOW')
        if entries.get(key,{}).get('pass') is True:
            print('R4_PROFILE_ALREADY_QUALIFIED='+alias+' '+profile.name,flush=True);return
        print('R4_PROFILE_LONG_TEST='+alias+' '+profile.name,flush=True)
        result=direct.respond(server,make_long_prompt(),128)
        passed=long_valid(result)
        result.update({'pass':passed,'profile':profile.name,'model':alias})
        print('R4_LONG_CONTEXT '+json.dumps(result,ensure_ascii=False),flush=True)
        need(passed,'R4_LONG_CONTEXT_VALIDATION_FAILED')
        entries[key]=result
        fabric.atomic_json(self.registry,entries)
        print('R4_PROFILE_QUALIFIED='+alias+' '+profile.name,flush=True)
    def prepare(self,alias):
        need(alias in ALIASES,'UNKNOWN_MODEL')
        if self.alias==alias and self.server:
            try:self.server.check();return fabric.BACKEND,alias,self.server.token
            except Exception:self.close()
        self.close()
        need(not fabric.active_ollama(),'EXTERNAL_OLLAMA_MODEL_LOADED')
        blob=self.path_for(alias);time.sleep(.5)
        profiles=candidates(self.root,alias,fabric.memory()['available_mib'])
        need(profiles,'NO_SAFE_PROFILE_FITS '+alias)
        errors=[]
        for profile in profiles[:2]:
            if fabric.memory()['available_mib']<profile.required_mib():continue
            server=direct.AliasServer(self.root,blob,profile,self.root/'controller'/'r4_logs'/secrets.token_hex(5),alias,alias=='fabric-qwen35')
            try:
                print('R4_PROFILE_SELECTED='+alias+' '+profile.name,flush=True)
                server.start()
                self.qualify(server,alias,profile)
                self.server=server;self.alias=alias
                return fabric.BACKEND,alias,server.token
            except Exception as exc:
                server.stop()
                errors.append(str(exc))
                print('R4_PROFILE_FAILED='+alias+' '+profile.name+' '+str(exc),flush=True)
                if str(exc) in ('R4_MARKER_FAILED','R4_LONG_CONTEXT_VALIDATION_FAILED'):break
        raise RuntimeError('R4_MODEL_NOT_READY '+alias+' '+str(errors))

TOOLS=[{'type':'function','function':{'name':'lookup_case_token','description':'Read the verification token for a synthetic local test case. Do not guess the token.','parameters':{'type':'object','properties':{'key':{'type':'string','enum':['probe']}},'required':['key'],'additionalProperties':False}}}]

def gateway_call(body,key):
    for i in range(3):
        try:return fabric.call(fabric.GATEWAY+'/v1/chat/completions',body,key,1800)
        except HTTPError as exc:
            if exc.code==429 and i<2:time.sleep(.3);continue
            msg=exc.read(4096).decode('utf8','replace')
            raise RuntimeError('GATEWAY_HTTP_'+str(exc.code)+' '+msg[:500]) from exc

def tool_roundtrip(alias,key):
    first=[{'role':'user','content':'Call lookup_case_token with key probe. After receiving its result, output exactly its verification_token. Do not guess the token.'}]
    body={'model':alias,'messages':first,'tools':TOOLS,'tool_choice':'auto','temperature':0,'max_tokens':256,'stream':False}
    r=gateway_call(body,key)
    m=r['choices'][0]['message'];calls=m.get('tool_calls') or []
    need(len(calls)==1,'TOOL_CALL_MISSING_OR_MULTIPLE')
    c=calls[0];fn=c.get('function',{})
    arg=fn.get('arguments')
    arg=json.loads(arg) if isinstance(arg,str) else arg
    need(fn.get('name')=='lookup_case_token' and arg=={'key':'probe'} and isinstance(c.get('id'),str) and c['id'],'TOOL_CALL_WRONG_ARGUMENTS')
    # The nonce is generated only AFTER a genuine tool call.
    nonce='FABRIC_TOOL_'+secrets.token_hex(5).upper()
    assistant={'role':'assistant','content':m.get('content') or '', 'tool_calls':calls}
    if m.get('reasoning_content'):assistant['reasoning_content']=m['reasoning_content']
    body.update(messages=first+[assistant,{'role':'tool','tool_call_id':c['id'],'name':'lookup_case_token','content':json.dumps({'verification_token':nonce})}],tool_choice='none')
    r=gateway_call(body,key)
    answer=r['choices'][0]['message'].get('content') or ''
    need(answer.strip()==nonce,'TOOL_RESULT_NOT_CONSUMED')
    return {'status':'PASS','tool':'lookup_case_token','result_match':True}

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,default=ROOT);ap.add_argument('--verify',action='store_true');args=ap.parse_args()
    root=args.root.resolve();need(root.is_dir(),'FABRIC_ROOT_MISSING')
    need(sha(Path(fabric.__file__))=='6767fdeb0263917392078bc75f75e449607e124b0deb12e447b95783e0530d36','R31_FOUNDATION_HASH_MISMATCH')
    exe=fabric.runtime(root);runtime_sha=sha(exe)
    h=fabric.helper([str(exe),'--help'],timeout=30);txt=h.stdout+h.stderr
    need(all(x in txt for x in ('--moe-cache-host-mib','--moe-cache-fit','--jinja','--chat-template-kwargs')),'R4_RUNTIME_FLAGS_MISSING')
    (root/'controller').mkdir(exist_ok=True)
    reportfile=root/'controller'/'r4_tool_report.json'
    expected={'version':VERSION,'runtime_sha':runtime_sha,'model_shas':{a:model_sha(a) for a in ALIASES},'context':CONTEXT}
    old=read_or(reportfile,{})
    verify=args.verify or any(old.get(k)!=v for k,v in expected.items()) or old.get('models',{}).get('fabric-qwen35',{}).get('status')!='PASS'
    with fabric.instance_lock(root):
        need(fabric.port_free(11435) and fabric.port_free(11436),'CLOSE_PREVIOUS_FABRIC_FIRST')
        dispatch=R4Dispatcher(root,runtime_sha)
        key=fabric.gateway_token(root)
        test_key=secrets.token_hex(24) if verify else key
        httpd=fabric.GatewayHTTP(('127.0.0.1',11436),dispatch,test_key)
        worker=threading.Thread(target=httpd.serve_forever,kwargs={'poll_interval':.5},daemon=True)
        worker.start()
        try:
            if verify:
                report={**expected,'models':{}}
                for alias in ALIASES:
                    print('R4_TOOL_TEST='+alias,flush=True)
                    try:
                        result=tool_roundtrip(alias,test_key)
                        if dispatch.server:
                            result.update(profile=dispatch.server.profile.name,min_ram_mib=dispatch.server.min_ram,max_commit_pct=dispatch.server.max_commit,cache=fabric.cache_log(dispatch.server.log_dir/'server.log'))
                        report['models'][alias]=result
                    except Exception as exc:report['models'][alias]={'status':'FAIL','reason':str(exc)}
                    print('R4_TOOL_RESULT '+alias+' '+json.dumps(report['models'][alias]),flush=True)
                    fabric.atomic_json(reportfile,report)
                    dispatch.close()
                need(report['models']['fabric-qwen35']['status']=='PASS','R4_PRIMARY_TOOL_TEST_FAILED')
                print('R4_TOOL_REPORT='+str(reportfile),flush=True)
            active_report=report if verify else old
            original=fabric.request_body
            def qualified_request(body):
                clean=original(body)
                if clean.get('tools') and active_report.get('models',{}).get(clean['model'],{}).get('status')!='PASS':
                    raise fabric.FabricError('TOOL_MODE_NOT_QUALIFIED_FOR_MODEL')
                return clean
            fabric.request_body=qualified_request
            httpd.api_key=key
            print('FABRIC_R4_GATEWAY_READY='+fabric.GATEWAY+'/v1',flush=True)
            print('API_KEY_FILE='+str(root/'controller'/'gateway_key.txt'),flush=True)
            print('MODELS='+','.join(ALIASES),flush=True)
            print('PRIMARY=fabric-qwen35; Ctrl+C to stop. Local only.',flush=True)
            while worker.is_alive():worker.join(timeout=.5)
        except KeyboardInterrupt:pass
        finally:
            httpd.shutdown();httpd.server_close();dispatch.close();worker.join(timeout=5)
    print('FABRIC_R4_GATEWAY_STOPPED',flush=True)

if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:print('R4_CANCELLED',flush=True);sys.exit(130)
    except Exception as exc:print('R4_STOPPED='+str(exc),flush=True);sys.exit(1)
