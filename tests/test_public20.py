import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import project_export as pe
from modern_bindings import QUALIFICATION

def member(name,off,dim=4,typ=0,count=0):
    return dict(resolved_name=name,m_Index=off,m_Dim=dim,m_Type=typ,m_ArraySize=count)

def matrix(name):
    return dict(resolved_name=name,m_Index=0,m_RowCount=4,m_Type=0,m_ArraySize=0)

def row(name,size,fields=(),stride=0,arr='',matrices=()):
    cb=dict(resolved_name=name,m_Size=size,m_StructParams=[],m_VectorParams=[],m_MatrixParams=[])
    if stride:
        cb['m_StructParams']=[dict(resolved_name=arr,m_Index=0,m_StructSize=stride,m_ArraySize=2,
                                   m_VectorMembers=fields,m_MatrixMembers=matrices)]
    else:cb['m_VectorParams']=fields
    return dict(modern_qualification=QUALIFICATION,keywords_from_pass=['INSTANCING_ON','LOD_FADE_PERCENTAGE'],
                bindings=dict(m_ConstantBuffers=[cb],m_ConstantBufferBindings=[dict(resolved_name=name,m_Index=1)]))

def lift(v,src='uint4 x = facs_b1[2];'):
    used=set()
    code=pe.stage_source(src,v,'Test',{}, {},used,allow_uniform=True,custom_layouts=pe.paired_custom_layouts([v]),custom_instancing={})
    return code,'\n'.join(pe.grouped_declarations({}, {},used))

class Public20(unittest.TestCase):
    def test_patch_signature(self):
        v=row('UnityInstancing_Terrain',32,[member('_TerrainPatchInstanceData',0)],16,'TerrainArray')
        self.assertEqual(pe.paired_custom_layouts([v]),{'Terrain':pe.TERRAIN_PATCH})
        self.assertIn('TerrainArray[1u]._TerrainPatchInstanceData',lift(v,'uint4 x = facs_b1[1];')[0])
        v['bindings']['m_ConstantBuffers'][0]['m_StructParams'][0]['m_VectorMembers'][0]['m_Dim']=3
        self.assertEqual(pe.paired_custom_layouts([v]),{})

    def test_patch_matrix(self):
        v=row('UnityInstancing_Terrain',32,[member('_TerrainPatchInstanceData',0)],16,'TerrainArray')
        b=v['bindings']
        b['m_ConstantBuffers'].append(dict(resolved_name='UnityPerDraw',m_Size=176,m_MatrixParams=[matrix('unity_ObjectToWorld')]))
        b['m_ConstantBufferBindings'].append(dict(resolved_name='UnityPerDraw',m_Index=2))
        names={'unity_ObjectToWorld'}
        self.assertEqual(pe.raw_instancing_remaps(v,names),names)
        b['m_ConstantBuffers'][1]['m_Size']=160
        self.assertFalse(pe.raw_instancing_remaps(v,names))

    def test_lod(self):
        v=row('UnityInstancing_PerDraw0',160,[member('unity_LODFadeArray',64,2)],80,'unity_Builtins0Array',[matrix('unity_ObjectToWorldArray')])
        src,decl=lift(v,'uint4 a = facs_b1[9];\nuint4 b = facs_b1[(1u + (r0).x)];')
        self.assertIn('unity_Builtins0Array[1u].unity_LODFadeArray',src)
        self.assertIn('index / 5u',src)
        self.assertIn('UNITY_USE_LODFADE_ARRAY',decl)
        self.assertRaises(pe.Blocked,lift,v,'uint4 x = facs_b1[10];')
        v['keywords_from_pass'].pop()
        self.assertRaises(pe.Blocked,lift,v)

    def test_inverse(self):
        v=row('UnityInstancing_PerDraw1',128,[],64,'unity_Builtins1Array',[matrix('unity_WorldToObjectArray')])
        self.assertIn('unity_Builtins1Array[1u].unity_WorldToObjectArray',lift(v,'uint4 a = facs_b1[4];')[0])
        v['bindings']['m_ConstantBuffers'][0]['m_StructParams'][0]['m_StructSize']=80
        self.assertRaises(pe.Blocked,lift,v)

    def test_vertex_lights(self):
        for size in (64,80):
            v=row('$Globals',size,[member('unity_VertexLightParams',32,4,1)])
            self.assertIn('int4 unity_VertexLightParams;',lift(v)[1])
            v['bindings']['m_ConstantBuffers'][0]['m_VectorParams'][0]['m_Type']=0
            self.assertRaises(pe.Blocked,lift,v)

    def test_billboard(self):
        v=row('UnityBillboardPerBatch',288,[member('unity_BillboardImageTexCoords',32,4,0,16)])
        src,decl=lift(v)
        self.assertIn('CBUFFER_START(UnityBillboardPerBatch)',decl)
        self.assertIn('unity_BillboardInfo',decl)
        self.assertIn('unity_BillboardImageTexCoords[16]',decl)
        v['bindings']['m_ConstantBuffers'][0]['m_Size']=256
        self.assertRaises(pe.Blocked,lift,v)

    def test_dynamic_lightmap(self):
        name='unity_DynamicLightmapST'
        v=row('UnityLightmaps',32,[member(name,16)])
        self.assertEqual(pe.raw_instancing_remaps(v,{name}),{name})
        v['bindings']['m_ConstantBuffers'][0]['m_VectorParams'][0]['m_Index']=0
        self.assertFalse(pe.raw_instancing_remaps(v,{name}))

