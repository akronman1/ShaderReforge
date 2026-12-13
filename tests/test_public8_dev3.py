"""Conservative paired custom GPU-instancing layout checks."""
import copy,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from project_export import custom_instance_layout,paired_custom_layouts,stage_source,grouped_declarations,custom_vector_fields
from modern_bindings import QUALIFICATION

def fixture():
    fields=[{'resolved_name':'_Axis','m_Index':0,'m_Type':0,'m_Dim':4,'m_ArraySize':0},{'resolved_name':'_Speed','m_Index':16,'m_Type':0,'m_Dim':1,'m_ArraySize':0}]
    plain={'resolved_name':'Props','m_Size':32,'m_VectorParams':fields,'m_MatrixParams':[],'m_StructParams':[]}
    inst={'resolved_name':'UnityInstancing_Props','m_Size':64,'m_VectorParams':[],'m_MatrixParams':[],'m_StructParams':[{'resolved_name':'PropsArray','m_Index':0,'m_StructSize':32,'m_ArraySize':2,'m_VectorMembers':copy.deepcopy(fields),'m_MatrixMembers':[]}]}
    def row(cb,keys):return {'modern_qualification':QUALIFICATION,'keywords_from_pass':keys,'bindings':{'m_ConstantBuffers':[cb],'m_ConstantBufferBindings':[{'resolved_name':cb['resolved_name'],'m_Index':1}]}}
    return row(plain,[]),row(inst,['INSTANCING_ON'])
class CustomInstancingTests(unittest.TestCase):
    def test_pair_requires_matching_normal_layout(self):
        a,b=fixture();layouts=paired_custom_layouts([a,b]);self.assertEqual(layouts,{'Props':(32,((0,'_Axis','float4'),(16,'_Speed','float')))})
        self.assertEqual(paired_custom_layouts([b]),{})
        a['bindings']['m_ConstantBuffers'][0]['m_VectorParams'][1]['m_Index']=20
        self.assertEqual(paired_custom_layouts([a,b]),{})
    def test_raw_register_and_dynamic_index(self):
        a,b=fixture();l=paired_custom_layouts([a,b]);d={};ll={};u=set();c={}
        src=stage_source('uint4 a = facs_b1[2];\nuint4 b = facs_b1[(1u + (r0).x)];\n',b,'Fixture',d,ll,u,custom_layouts=l,custom_instancing=c)
        self.assertIn('PropsArray[1u]._Axis.x',src)
        self.assertIn('uint instanceIndex = index / 2u;',src)
        self.assertIn('PropsArray[instanceIndex]._Speed',src)
        self.assertIn('FixtureReadCB1(1u + (r0).x)',src)
        self.assertNotIn('min(instanceIndex',src)
        self.assertIn('FACSCustomInstancing',u)
        lines=grouped_declarations(d,ll,u,c);self.assertIn('UNITY_INSTANCING_BUFFER_START(Props)',lines);self.assertIn('    UNITY_DEFINE_INSTANCED_PROP(float, _Speed)',lines)
        self.assertIn('#if !defined(UNITY_INSTANCING_ENABLED) || UNITY_INSTANCED_ARRAY_SIZE != 2',lines)
    def test_plain_preserves_buffer_name(self):
        a,b=fixture();d={};ll={};stage_source('uint4 a = facs_b1[1];',a,'Fixture',d,ll,custom_layouts=paired_custom_layouts([a,b]))
        self.assertEqual(ll['_Speed'],('Props',16));self.assertIn('    float _Speed : packoffset(c1);',grouped_declarations(d,ll))
    def test_reject_malformed_struct(self):
        a,b=fixture();cb=b['bindings']['m_ConstantBuffers'][0];st=cb['m_StructParams'][0]
        for k,v in [('m_ArraySize',3),('m_Index',16),('m_StructSize',48),('resolved_name','WrongArray'),('m_MatrixMembers',[{}])]:
            c=copy.deepcopy(cb);c['m_StructParams'][0][k]=v
            with self.assertRaises(ValueError):custom_instance_layout(c)
        for k,v in [('m_Type',2),('m_Dim',5),('m_ArraySize',1),('resolved_name','unity_Bad'),('m_Index',20)]:
            c=copy.deepcopy(cb);c['m_StructParams'][0]['m_VectorMembers'][1][k]=v
            with self.assertRaises(ValueError):custom_instance_layout(c)
    def test_reject_conflict_or_unqualified(self):
        a,b=fixture();c=copy.deepcopy(b);c['bindings']['m_ConstantBuffers'][0]['m_StructParams'][0]['m_VectorMembers'][1]['resolved_name']='_Other'
        self.assertEqual(paired_custom_layouts([a,b,c]),{})
        self.assertEqual(paired_custom_layouts([a,dict(b,modern_qualification='unknown')]),{})
        for src in ('uint4 a = facs_b1[4];','uint4 a = facs_b1[(4u + (r0).x)];'):
            with self.assertRaises(ValueError):stage_source(src,b,'Fixture',{}, {},custom_layouts=paired_custom_layouts([a,b]),custom_instancing={})
        with self.assertRaises(ValueError):stage_source('',b,'Fixture',{}, {},custom_layouts={},custom_instancing={})
        with self.assertRaises(ValueError):grouped_declarations({'_Axis':'float4'},{},(),{'Props':((0,'_Axis','float4'),)})

class SamplerProbeTests(unittest.TestCase):
    def test_synthetic_generation(self):
        import tempfile,importlib.util
        spec=importlib.util.spec_from_file_location('sampler_probe',Path(__file__).resolve().parents[1]/'tools/sampler_probe.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'probe';self.assertEqual(m.generate(p),60);files=list((p/'Assets/SamplerProbe').glob('*.shader'));self.assertEqual(len(files),60)
            self.assertEqual(len({f.read_text() for f in files}),60)
            self.assertTrue(all('SamplerState sampler_'+f.stem in f.read_text() and '.Sample(sampler_'+f.stem+',' in f.read_text() for f in files))
            with self.assertRaises(FileExistsError):m.generate(p)
    def test_no_evidence_remains_blocked(self):
        import tempfile,importlib.util,json
        spec=importlib.util.spec_from_file_location('sampler_probe',Path(__file__).resolve().parents[1]/'tools/sampler_probe.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);(p/'report.json').write_text(json.dumps({'target':'Windows/D3D11','shaders':[]}));r=m.inspect(p);self.assertEqual(r['measured'],0);self.assertEqual(len(r['errors']),60);self.assertEqual(r['decision'],'BLOCKED_AMBIGUOUS_OR_INCOMPLETE')

if __name__=='__main__':unittest.main()
