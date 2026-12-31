"""Only the qualified ORL ForwardBase family can borrow an existing VS."""
import unittest
from test_public8_dev2 import row
from variant_export import orl_vertexlight_pairs, VariantError, plan


class VertexLight(unittest.TestCase):
    def setUp(self):
        self.parsed=dict(m_Name='orels1/Standard',m_CustomEditorName='ORL.ShaderInspector.InspectorGUI',
                         m_PropInfo=dict(m_Props=[{'m_Name':'INTERNAL_ShaderVersion','m_DefValue[0]':700}]))
        self.pa={'m_State':{'m_Tags':{'tags':{'LightMode':'ForwardBase'}}}}
        self.light='VERTEXLIGHT_ON'
        self.base={'DIRECTIONAL','LIGHTMAP_ON','DIRLIGHTMAP_COMBINED'}
        self.gap=frozenset(self.base|{self.light})
        self.rows=[]
        for stage in ['progVertex','progFragment']:
            for keys in [self.base,{'DIRECTIONAL',self.light},{'DIRECTIONAL'}]:
                self.rows.append(dict(row(stage,sorted(keys)),modern_stage_mask=sorted(self.gap)))
        self.rows.append(dict(row('progFragment',sorted(self.gap|{'P'})),modern_stage_mask=sorted(self.gap|{'P'})))
        for v in self.rows[3:]:v['modern_stage_mask']=sorted(self.gap|{'P'})
        self.rows.append(dict(row('progFragment',sorted(self.base|{'P'})),modern_stage_mask=sorted(self.gap|{'P'})))
        self.record={'missingStage':'progVertex','sharedKeywords':sorted(self.gap),'unmatchedKeywords':[sorted(self.gap|{'P'})]}
        self.domain={frozenset(self.base|{'P'}):(self.rows[0],self.rows[-1])}

    def recover(self):
        return orl_vertexlight_pairs(self.parsed,self.pa,self.rows,self.domain,self.record)

    def test_exact_fragment_and_existing_vertex(self):
        vs,ps=self.recover()[self.gap|{'P'}]
        self.assertIs(vs,self.rows[0])
        self.assertIs(ps,self.rows[-2])
        self.assertNotEqual(ps['candidates'],self.rows[-1]['candidates'])
        self.assertEqual(len(self.domain),1)
        with self.assertRaises(VariantError):plan(self.pa,self.rows)

    def test_editor_and_version(self):
        for key,value in [('m_CustomEditorName','Needle.MarkdownShaderGUI'),('m_Name','other'),('m_PropInfo',{})]:
            original=self.parsed[key]
            self.parsed[key]=value
            self.assertFalse(self.recover())
            self.parsed[key]=original

    def test_pass_and_direction(self):
        self.pa['m_State']['m_Tags']['tags']['LightMode']='ForwardAdd'
        self.assertFalse(self.recover())
        self.pa['m_State']['m_Tags']['tags']['LightMode']='ForwardBase'
        self.record['missingStage']='progFragment'
        self.assertFalse(self.recover())

    def test_local_flag_and_different_bindings(self):
        v=self.rows[-2]
        v['modern_keyword_flags'][self.light]=1
        self.assertFalse(self.recover())
        v['modern_keyword_flags'][self.light]=0
        v['bindings']={'extra':1}
        self.assertFalse(self.recover())

    def test_no_donor_or_other_gap(self):
        self.record['unmatchedKeywords']=[sorted(self.gap)]
        self.assertFalse(self.recover())
        self.record['unmatchedKeywords']=[sorted(self.gap-{'LIGHTMAP_ON'})]
        self.assertFalse(self.recover())
