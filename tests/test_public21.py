"""Synthetic D3D11 buffer SRV records for Unity 2022.3.22f1."""
import unittest
from test_modern_bindings import blob,ints,text,tex
from modern_bindings import decode,merge,declaration_inventory,verify_declarations,QUALIFICATION
from project_export import stage_source,grouped_declarations

def resource(name='Items',slot=2,count=1):
    return text(name)+ints(2,slot,count)

def decl(slot=2,stride=144):
    return dict(opcode=162,tokens=['040000a2','00107000',f'{slot:08x}',f'{stride:08x}'])

def inventory(*rows):
    return declaration_inventory(dict(profile='vs_5_0',instructions=rows))

def bindings(*rows):
    return merge(decode(blob([],rows)),{})

class BufferTests(unittest.TestCase):
    def test_buffer_with_texture(self):
        b=bindings(resource(),tex('_MainTex',1,-1,2))
        t=dict(opcode=88,tokens=['04001858','00107000','00000001','00005555'])
        verify_declarations(b,inventory(t,decl()),'progVertex')
        self.assertEqual(b['m_BufferParams'],[dict(resolved_name='Items',m_Index=2,m_ArraySize=1)])

    def test_slot_must_match(self):
        for inv in (inventory(),inventory(decl(1))):
            self.assertRaises(ValueError,verify_declarations,bindings(resource()),inv,'progVertex')
        self.assertRaises(ValueError,verify_declarations,{},inventory(decl()),'progVertex')

    def test_invalid_records(self):
        for item in (resource(''),resource(slot=128),resource(count=0),resource(count=2)):
            self.assertRaises(ValueError,bindings,item)
        for other in (resource('Other'),resource(slot=3),tex('_T',2,-1,2)):
            self.assertRaises(ValueError,bindings,resource(),other)

    def test_bad_declarations(self):
        for item in (decl(128),decl(stride=0),decl(stride=6),decl(stride=2052),
                     dict(opcode=162,tokens=['040000a2','00107000','2']),
                     dict(opcode=161,tokens=[]),dict(opcode=156,tokens=[])):
            self.assertRaises(ValueError,inventory,item)
        self.assertRaises(ValueError,inventory,decl(),decl())
        self.assertRaises(ValueError,inventory,decl(),dict(opcode=88,tokens=['04001858','00107000','2','5555']))

    def test_particle_stride(self):
        b=bindings(resource('unity_ParticleInstanceData'))
        verify_declarations(b,inventory(decl(stride=56)),'progVertex')
        self.assertRaises(ValueError,verify_declarations,b,inventory(decl()),'progVertex')

    def test_named_hlsl(self):
        b=bindings(resource())
        v=dict(bindings=b,keywords_from_pass=[],modern_qualification=QUALIFICATION)
        src='StructuredBuffer<facs_struct144> facs_t2 : register(t2);\nuint x = facs_t2[0].w35;\n'
        d={};layouts={}
        body=stage_source(src,v,'Fixture',d,layouts,set())
        code='\n'.join(grouped_declarations(d,layouts))
        self.assertIn('StructuredBuffer<facs_struct144> Items;',code)
        self.assertIn('uint w35;',code)
        self.assertIn('Items[0].w35',body)


    def test_dual_matrix_lod_addresses(self):
        from test_public20 import row,member,matrix,lift
        from project_export import Blocked
        v=row('UnityInstancing_PerDraw0',288,[member('unity_LODFadeArray',128,2)],144,'unity_Builtins0Array',
              [matrix('unity_ObjectToWorldArray'),dict(matrix('unity_WorldToObjectArray'),m_Index=64)])
        src,guards=lift(v,'uint4 a = facs_b1[0];\nuint4 b = facs_b1[7];\nuint4 c = facs_b1[17];\nuint4 d = facs_b1[(1u + (r0).x)];')
        self.assertIn('unity_Builtins0Array[0u].unity_ObjectToWorldArray',src)
        self.assertIn('unity_Builtins0Array[0u].unity_WorldToObjectArray)[3]',src)
        self.assertIn('unity_Builtins0Array[1u].unity_LODFadeArray',src)
        self.assertIn('index / 9u',src)
        self.assertIn('field == 8u',src)
        self.assertIn('field >= 4u',src)
        self.assertIn('UNITY_WORLDTOOBJECTARRAY_CB != 0',guards)
        self.assertRaises(Blocked,lift,v,'uint4 x = facs_b1[18];')
        v['bindings']['m_ConstantBuffers'][0]['m_StructParams'][0]['m_VectorMembers'][0]['m_Index']=64
        self.assertRaises(Blocked,lift,v)

