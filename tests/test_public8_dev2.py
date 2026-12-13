"""Synthetic checks for research-only modern keyword scopes and stage pairing."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from variant_export import scopes_from_pass,projected_desktop_domain,paired_domain,plan,VariantError
from modern_bindings import QUALIFICATION
from project_export import check_projected_link,stage_source,grouped_declarations,export_report
from dependency_graph import DependencyGraph,DependencyError

def row(stage,keywords,flags=None):
    return {'stage':stage,'variant':0,'modern_group':3,'modern_qualification':QUALIFICATION,'keywords_from_pass':list(keywords),'modern_keyword_flags':flags if flags is not None else {k:0 for k in keywords},'binding_status':'MATCHED','candidates':[{'sha256':stage+','.join(keywords)}],'bindings':{}}

def projection_rows():
    return [row('progVertex',k) for k in [('SHARED',),('SHARED','V')]]+[row('progFragment',k) for k in [('SHARED',),('SHARED','F')]]

class ResearchTests(unittest.TestCase):
    def test_flag_map_guard(self):
        v=row('progVertex',['G','L'],{'G':0,'L':1})
        self.assertEqual(scopes_from_pass({},[v],experimental_local_flags=True),{'G':'global','L':'local'})
        with self.assertRaises(VariantError):scopes_from_pass({},[v])
        for flags in ({'G':0,'L':2},{'G':0},{'G':False,'L':1},{'G':0,'L':-1}):
            with self.assertRaises(VariantError):scopes_from_pass({},[dict(v,modern_keyword_flags=flags)],experimental_local_flags=True)
        with self.assertRaises(VariantError):scopes_from_pass({},[v,row('progFragment',['L'])],experimental_local_flags=True)
    def test_inferred_join_exact_projections(self):
        v=projection_rows();d=projected_desktop_domain(v)
        self.assertEqual(set(d),{frozenset(k) for k in [('SHARED',),('SHARED','V'),('SHARED','F'),('SHARED','V','F')]})
        with self.assertRaises(VariantError):paired_domain(v)
        with self.assertRaises(VariantError):plan({},v,True,True)
        records=[];out,_,_=plan({},v,True,True,projection_records=records)
        self.assertEqual(out,d);self.assertEqual(records[0]['combinedCount'],4)
        with self.assertRaises(VariantError):plan({},v,False,True,projection_records=[])
    def test_join_rejects_missing_projection_and_wrong_qualification(self):
        v=projection_rows();v.append(row('progVertex',['OTHER','V']))
        v.append(row('progFragment',['SHARED','OTHER','F']))
        with self.assertRaises(VariantError):projected_desktop_domain(v)
        v=projection_rows();v[0]['modern_qualification']='unverified'
        with self.assertRaises(VariantError):projected_desktop_domain(v)
    def test_join_rejects_conflicting_variant(self):
        v=projection_rows();v.append(dict(v[0],bindings={'conflict':True}))
        with self.assertRaises(VariantError):projected_desktop_domain(v)
    def test_projection_signature_types_and_masks(self):
        def signature(mask,ctype=3):return {'semantic':'TEXCOORD','index':0,'component_type':ctype,'mask':mask}
        v={'profile':'vs_4_0','signatures':{'OSGN':[signature(7)]}}
        p={'profile':'ps_4_0','signatures':{'ISGN':[signature(3)]}}
        check_projected_link(v,p)
        for bad in (signature(8),signature(3,1)):
            with self.assertRaises(ValueError):check_projected_link(v,dict(p,signatures={'ISGN':[bad]}))
        with self.assertRaises(ValueError):check_projected_link(v,dict(p,profile='vs_4_0'))
    def test_matrix_generalization(self):
        member={'resolved_name':'_Matrices','m_Index':32,'m_Type':0,'m_RowCount':4,'m_ArraySize':3}
        cb={'resolved_name':'CustomBuffer','m_Size':224,'m_MatrixParams':[member]}
        v={'modern_qualification':QUALIFICATION,'keywords_from_pass':[],'bindings':{'m_ConstantBuffers':[cb],'m_ConstantBufferBindings':[{'resolved_name':'CustomBuffer','m_Index':1}]}}
        d={};l={};src=stage_source('uint4 test = facs_b1[2];\n',v,'Fixture',d,l)
        self.assertIn('transpose(_Matrices[0])[0]',src);self.assertEqual(d['_Matrices'],'float4x4[3]');self.assertEqual(l['_Matrices'],('CustomBuffer',32))
        self.assertIn('    float4x4 _Matrices[3] : packoffset(c2);',grouped_declarations(d,l))
        for bad in (dict(member,m_Index=4),dict(member,m_ArraySize=4),dict(member,m_Type=1)):
            b=dict(cb,m_MatrixParams=[bad]);w=dict(v,bindings=dict(v['bindings'],m_ConstantBuffers=[b]))
            with self.assertRaises(ValueError):stage_source('',w,'Fixture',{}, {})
        with self.assertRaises(ValueError):stage_source('',dict(v,modern_qualification='unknown'),'Fixture',{}, {})
    def test_matrix_buffer_identity_survives_variant_member_stripping(self):
        cb={'resolved_name':'CustomBuffer','m_Size':224,'m_VectorParams':[{'resolved_name':'_X','m_Index':0,'m_Dim':4,'m_Type':0,'m_ArraySize':0}]}
        v={'modern_qualification':QUALIFICATION,'keywords_from_pass':[],'bindings':{'m_ConstantBuffers':[cb],'m_ConstantBufferBindings':[{'resolved_name':'CustomBuffer','m_Index':1}]}}
        d={};l={};stage_source('uint4 test = facs_b1[0];\n',v,'Fixture',d,l,modern_matrix_layouts={('CustomBuffer',224)})
        self.assertEqual(l['_X'],('CustomBuffer',0))
        self.assertIn('    float4 _X : packoffset(c0);',grouped_declarations(d,l))
    def test_grouped_matrix_rejects_overlap(self):
        with self.assertRaises(ValueError):grouped_declarations({'M':'float4x4[2]','X':'float4'},{'M':('UserBuffer',0),'X':('UserBuffer',64)})
        with self.assertRaises(ValueError):grouped_declarations({'M':'float4x4[2]'},{'M':('UserBuffer',4)})
    def test_research_dependency_is_opt_in_and_only_usepass(self):
        shader={'name':'Target','folder':'t'};g=DependencyGraph('R',[shader],lambda s:{'m_SubShaders':[{'m_Passes':[{'m_State':{'m_Name':'SHADOW'}}]}]})
        with self.assertRaises(DependencyError):g.resolve('owner','Target/SHADOW','UsePass',lambda _:False)
        with self.assertRaises(DependencyError):g.resolve('owner','Target','Fallback',lambda _:False,research_pass=lambda *_:True)
        with self.assertRaises(DependencyError):g.resolve('owner','Target/OTHER','UsePass',lambda _:False,research_pass=lambda *_:True)
        self.assertEqual(g.resolve('owner','Target/SHADOW','UsePass',lambda _:False,research_pass=lambda s,p:p=='SHADOW'),'R/Target/SHADOW')
        self.assertEqual(g.edges['owner'][0]['source'],'research_exact_pass_of_inferred_target')

if __name__=='__main__':unittest.main()
