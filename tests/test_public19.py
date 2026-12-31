import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from reconstruct import prop
from dependency_graph import DependencyGraph,DependencyError,local_targets


class Public19(unittest.TestCase):
    def test_texture_any_is_modern_only(self):
        p={'m_Name':'_MainTex','m_Type':4,'m_DefTexture':{'m_DefaultName':'black','m_TexDim':1}}
        self.assertIn('any) = "black" {}',prop(p,modern=True))
        self.assertTrue(prop(p).startswith('//'))
        p['m_DefTexture']['m_TexDim']=9
        self.assertTrue(prop(p,modern=True).startswith('//'))

    def test_vertex_aliases_require_modern(self):
        g=DependencyGraph('R',[],None)
        for ref in ('Transparent/VertexLit','Transparent/Cutout/VertexLit'):
            self.assertRaises(DependencyError,g.resolve,'owner',ref,'Fallback',None)
            self.assertEqual('Legacy Shaders/'+ref,g.resolve('owner',ref,'Fallback',None,modern=True))
        self.assertRaises(DependencyError,g.resolve,'owner','Transparent/Other','Fallback',None,modern=True)

    def test_local_pointer(self):
        items=[dict(name='TMP',serialized_file=f,path_id=i,folder=f+i) for f,i in [('a','1'),('b','1'),('a','2')]]
        g=DependencyGraph('R',items,None)
        def resolve(*refs):
            return g.resolve('owner','TMP','Fallback',lambda s:True,
                local=lambda choices:local_targets({'serialized_file':'a'},refs,choices))
        one={'m_FileID':0,'m_PathID':1}
        self.assertEqual(g.recovered_names['a1'],resolve(one))
        self.assertRaises(DependencyError,resolve,dict(one,m_FileID=1))
        self.assertRaises(DependencyError,resolve,one,dict(one,m_PathID=2))
        self.assertRaises(DependencyError,resolve)

    def test_dependency_cycle_and_priority(self):
        name='Hidden/TerrainEngine/Splatmap/Diffuse-Base'
        g=DependencyGraph('R',[dict(name=name,folder='a')],None)
        self.assertEqual('R/'+name,g.resolve('owner',name,'Dependency',lambda _:True,engine=True))
        self.assertRaises(DependencyError,g.resolve,'owner',name,'Dependency',lambda _:False)
        self.assertEqual(name,g.resolve('owner',name,'Dependency',lambda _:False,engine=True))
        self.assertEqual('research_engine_reference',g.edges['owner'][-1]['source'])
        g.active.add('a')
        self.assertRaises(DependencyError,g.resolve,'owner',name,'Dependency',lambda _:True,engine=True)
        self.assertRaises(DependencyError,g.resolve,'owner','Hidden/Fake','Dependency',None,engine=True)


    def test_dependency_slot_validation(self):
        from project_export import validate_dependencies,Blocked
        good={'from':'BaseMapShader','to':'Hidden/TerrainEngine/Splatmap/Standard-Base'}
        validate_dependencies([good,dict(good,**{'from':'Details0'})])
        for bad in ([good,good],[good,dict(good,**{'from':'basemapshader'})],
                    [dict(good,to=' ')],[dict(good,to='bad\nname')],[{'from':'?!','to':'X'}],[{}],['X'],{}):
            with self.assertRaises(Blocked):
                validate_dependencies(bad)

    def test_shaderlab_links(self):
        import json,tempfile
        from project_export import assemble
        from modern_bindings import QUALIFICATION
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            pa=dict(m_Type=1,m_UseName='L/P',program={'m_PlayerSubPrograms':[[{}]]})
            form=dict(m_SubShaders=[dict(m_Tags={},m_LOD=0,m_Passes=[pa])],
                      m_Dependencies=[{'from':'Tree0','to':'Trees'}],
                      m_FallbackName='Base',m_PropInfo=dict(m_Props=[]))
            (root/'metadata.json').write_text(json.dumps(dict(m_ParsedForm=form)),encoding='utf8')
            row=dict(subshader=1,bindings={},modern_qualification=QUALIFICATION)
            _,src=assemble(root,dict(folder='.',errors=[],name='Test'),{},'R',
                           lambda name,kind:'R/'+name,modern_variants=[row],native_records=[])
            self.assertIn('UsePass "R/L/P"',src)
            self.assertIn('Dependency "Tree0" = "R/Trees"',src)
            self.assertIn('Fallback "R/Base"',src)
            self.assertLess(src.index('Dependency'),src.index('Fallback'))

