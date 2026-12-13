"""Synthetic format and guard tests; no third-party GPU programs."""
import struct,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from modern_bindings import decode,merge,resolve_common,verify_declarations,keyword_data,VERSION,QUALIFICATION
from project_export import export_report, stage_source, grouped_declarations
from reconstruct import repair_variant_keywords
from variant_export import scopes_from_pass

def ints(*values):return struct.pack('<'+'i'*len(values),*values)
def text(name):
    b=name.encode('ascii');return ints(len(b))+b+b'\0'*((-len(b))%4)
def member(name,typ,rows,cols,matrix,count,off):return text(name)+ints(typ,rows,cols,matrix,count,off)
def buffer(name,size,fields=(),structs=()):return text(name)+ints(size,len(fields))+b''.join(fields)+ints(len(structs))+b''.join(structs)
def blob(cbs=(),bindings=()):return ints(VERSION,len(cbs))+b''.join(cbs)+ints(len(bindings))+b''.join(bindings)
def cbslot(name,slot):return text(name)+ints(1,slot,0)
def tex(name,slot,sampler,dim):return text(name)+ints(0,slot,sampler,dim*2)

class ModernParameterTests(unittest.TestCase):
    def fixture(self):
        return blob([buffer('',0),buffer('Fixture',96,[member('_M',0,4,4,1,0,0)])],[cbslot('Fixture',2),tex('_T',1,3,2)])
    def test_decode_and_merge(self):
        d=decode(self.fixture());common=resolve_common({'m_ConstantBuffers':[{'m_NameIndex':0,'m_Size':80,'m_VectorParams':[{'m_NameIndex':1,'m_Index':64,'m_ArraySize':0,'m_Type':0,'m_Dim':4}]}]}, {0:'Fixture',1:'_V'})
        b=merge(d,common);self.assertEqual(b['m_ConstantBuffers'][0]['m_Size'],96)
        self.assertEqual(b['m_ConstantBuffers'][0]['m_VectorParams'][0]['resolved_name'],'_V')
        verify_declarations(b,('vs_5_0',{2:5},{1:3},{3}),'progVertex')
    def test_struct(self):
        st=text('Items')+ints(0,2,64,1)+member('Transform',0,4,4,1,0,0)
        b=decode(blob([buffer('Fixture',128,structs=[st])],[cbslot('Fixture',0)]))
        st=b['m_ConstantBuffers'][0]['m_StructParams'][0];self.assertEqual((st['m_ArraySize'],st['m_StructSize']),(2,64));merge(b,{})
    def test_empty_parameters(self):self.assertEqual(merge(decode(blob([buffer('',0)])),{}),{})
    def test_bad_version_and_truncation(self):
        good=self.fixture()
        for bad in (ints(VERSION-1)+good[4:],good[:-4],good+ints(0),good[:4]+ints(-1)+good[8:]):
            with self.assertRaises(ValueError):decode(bad)
    def test_duplicate_cb_slot(self):
        with self.assertRaises(ValueError):decode(blob([buffer('Fixture',16)],[cbslot('Fixture',0),cbslot('Fixture',0)]))
    def test_unknown_resource_type(self):
        with self.assertRaises(ValueError):decode(blob([], [text('X')+ints(7,0,0)]))
    def test_overlap_or_out_of_range(self):
        for off in (0,96):
            d=decode(self.fixture());common={'m_ConstantBuffers':[{'resolved_name':'Fixture','m_VectorParams':[{'resolved_name':'_X','m_Index':off,'m_Type':0,'m_Dim':4,'m_ArraySize':0}]}]}
            with self.assertRaises(ValueError):merge(d,common)
    def test_conflicting_common_texture(self):
        d=decode(self.fixture());c={'m_TextureParams':[dict(d['m_TextureParams'][0],resolved_name='_Other')]}
        with self.assertRaises(ValueError):merge(d,c)
    def test_dx_declaration_rejection(self):
        b=merge(decode(self.fixture()),{})
        for inv in [('ps_5_0',{2:5},{1:3},{3}),('vs_5_0',{3:5},{1:3},{3}),('vs_5_0',{2:7},{1:3},{3}),('vs_5_0',{2:5},{1:6},{3}),('vs_5_0',{2:5},{1:3},{2})]:
            with self.assertRaises(ValueError):verify_declarations(b,inv,'progVertex')
    def test_keyword_indices_and_flags(self):
        p={'m_KeywordNames':['A','B'],'m_KeywordFlags':{'encoding':'hex','data':'0001'}}
        self.assertEqual(keyword_data(p,{'m_KeywordIndices':[1]}),(['B'],{'B':1}))
        for ix in ([-1],[2],[0,0]):
            with self.assertRaises(ValueError):keyword_data(p,{'m_KeywordIndices':ix})
    def test_modern_keyword_scope_guard(self):
        v={'variant':0,'modern_group':3,'keywords_from_pass':['A'],'modern_keyword_flags':{'A':1}}
        with self.assertRaisesRegex(ValueError,'scope flags'):scopes_from_pass({},[v])
        self.assertEqual(scopes_from_pass({},[dict(v,modern_keyword_flags={'A':0})]),{'A':'global'})
    def test_cached_parameter_reference(self):
        sp={'m_BlobIndex':2,'m_GpuProgramType':15,'m_KeywordIndices':[0]}
        p={'m_KeywordNames':['A'],'m_KeywordFlags':[0],'m_SubShaders':[{'m_Passes':[{'progVertex':{'m_PlayerSubPrograms':[[],[],[],[sp]],'m_ParameterBlobIndices':[[],[],[],[1]]}}]}]}
        v={'subshader':0,'pass':0,'stage':'progVertex','variant':0,'blob_index':2,'gpu_program_type':15,'modern_group':3,'parameter_blob_index':1,'keywords_from_pass':['A'],'modern_keyword_flags':{'A':0}}
        self.assertEqual(repair_variant_keywords(p,[v]),[v]);
        with self.assertRaises(ValueError):repair_variant_keywords(p,[dict(v,parameter_blob_index=9)])
    def test_stage_only_guard(self):
        with self.assertRaisesRegex(ValueError,'stage-export'):export_report('missing','missing',experimental_modern=True,compatibility=False)
        with self.assertRaisesRegex(ValueError,'stage-export'):export_report('missing','missing',experimental_modern=True,output_parent='staged',compatibility=True)
    def test_named_matrix_array_packing(self):
        lines=grouped_declarations({'_UdonLightVolumeInvWorldMatrix':'float4x4[32]','_After':'float4'},{'_UdonLightVolumeInvWorldMatrix':('LightVolumeUniforms',128),'_After':('LightVolumeUniforms',2176)})
        self.assertIn('    float4x4 _UdonLightVolumeInvWorldMatrix[32] : packoffset(c8);',lines)
        self.assertIn('    float4 _After : packoffset(c136);',lines)
        with self.assertRaises(ValueError):grouped_declarations({'_X':'float4x4[32]','_Y':'float4'},{'_X':('LightVolumeUniforms',128),'_Y':('LightVolumeUniforms',144)})

if __name__=='__main__':unittest.main()
