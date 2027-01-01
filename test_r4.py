import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock
import r4,direct,fabric

class Tests(unittest.TestCase):
    def test_exact_source_ignores_other_blobs(self):
        m=direct.MODELS['fabric-qwen35-direct']
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/('sha256-'+m['sha']);p.write_bytes(b'GGUFx')
            q=Path(d)/('sha256-'+'0'*64);q.write_bytes(b'GGUFy')
            show={'model_info':{'general.architecture':m['arch']},'details':{'quantization_level':m['quant']},'modelfile':f'FROM "{p}"\nFROM "{q}"\n'}
            self.assertEqual(direct.source_path(show,m),p.resolve())
    def test_profile_caps_and_adapts(self):
        self.assertEqual([p.name for p in r4.candidates(Path('.'),'fabric-qwen35',21000)],['10G-direct','8G-direct','6G-direct','4G-direct'])
        self.assertEqual([p.name for p in r4.candidates(Path('.'),'fabric-qwen35',14126)],['4G-direct'])
        self.assertFalse(r4.candidates(Path('.'),'fabric-qwen35',10000))
    def test_iq4_uses_verified_only(self):
        prof=fabric.Profile('4G-direct',4096,'1',16384)
        valid={'profile':{'name':prof.name,'host_mib':4096,'direct':'1','context':16384},'status':'PASS','tok_s':5,'min_ram_mib':3000}
        with patch.object(fabric,'calibrated_profiles',return_value=[valid]):
            self.assertEqual(r4.candidates(Path('.'),fabric.FABRIC,25000),[prof])
    def test_long_accept_and_fail(self):
        ok={'text':' '.join(r4.LONG_MARKERS),'prompt_tokens':13574,'min_ram_mib':5000}
        self.assertTrue(r4.long_valid(ok))
        self.assertFalse(r4.long_valid(dict(ok,text=' '.join(reversed(r4.LONG_MARKERS)))))
        self.assertFalse(r4.long_valid(dict(ok,prompt_tokens=200)))
        self.assertFalse(r4.long_valid(dict(ok,min_ram_mib=1000)))
    def test_tool_actual_roundtrip(self):
        contents=[]
        def call(body,key):
            contents.append(json.loads(json.dumps(body)))
            if len(contents)==1:return {'choices':[{'message':{'content':'','tool_calls':[{'id':'call_1','type':'function','function':{'name':'lookup_case_token','arguments':'{"key":"probe"}'}}]}}]}
            msg=contents[-1]['messages'][-1]
            self.assertEqual(msg['tool_call_id'],'call_1')
            return {'choices':[{'message':{'content':json.loads(msg['content'])['verification_token']}}]}
        with patch.object(r4,'gateway_call',call):
            self.assertEqual(r4.tool_roundtrip('fabric-qwen35','test')['status'],'PASS')
        self.assertNotIn('verification_token": "FABRIC_TOOL',json.dumps(contents[0]))
    def test_tool_reject_wrong_args(self):
        with patch.object(r4,'gateway_call',return_value={'choices':[{'message':{'tool_calls':[{'id':'1','function':{'name':'lookup_case_token','arguments':'{"key":"wrong"}'}}]}}]}):
            with self.assertRaisesRegex(RuntimeError,'TOOL_CALL_WRONG_ARGUMENTS'):r4.tool_roundtrip('fabric-qwen35','test')
    def test_switch_stops_only_owned(self):
        with tempfile.TemporaryDirectory() as d:
            dis=r4.R4Dispatcher(Path(d),'hash')
            s=Mock();dis.server=s;dis.alias='fabric-qwen35'
            dis.close()
            s.stop.assert_called_once()
            self.assertIsNone(dis.server)
            self.assertIsNone(dis.alias)
    def test_existing_model_returned(self):
        dis=r4.R4Dispatcher(Path('.'),'hash');s=Mock();s.token='x';dis.server=s;dis.alias='fabric-qwen35'
        self.assertEqual(dis.prepare('fabric-qwen35'),(fabric.BACKEND,'fabric-qwen35','x'))
        s.check.assert_called_once()
if __name__=='__main__':unittest.main(verbosity=2)
