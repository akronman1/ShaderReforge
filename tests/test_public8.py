"""Regression cases for modern bindings, observed states and ShaderLab values."""
import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from modern_bindings import keyword_data, verify_declarations, build
from project_export import candidate_source
from reconstruct import prop
from sampler_research import MODERN_MODES, inline_bindings
from unity_reader import value, Reader
from variant_export import (plan, projected_desktop_domain, paired_domain, VariantError,
                            directives, expanded_domain, coupled_keywords)
from test_public8_dev2 import row

class ModernTests(unittest.TestCase):
    def inline(self,code,modern=True,slot=1,texture=-1):
        with tempfile.TemporaryDirectory() as d,patch('sampler_research.dxbc_container',return_value=(None,[])):
            f=Path(d)/'dummy'
            f.write_bytes(b'fixture')
            return inline_bindings(f,hashlib.sha256(f.read_bytes()).hexdigest(),
                                   [dict(bindPoint=slot,sampler=code)],
                                   dict(m_TextureParams=[dict(m_SamplerIndex=texture)]),modern=modern)

    def test_measured_modes(self):
        self.assertEqual(len(MODERN_MODES),60)
        self.assertEqual(len(set(MODERN_MODES.values())),60)
        self.assertEqual(self.inline(1622),{1:'sampler_1_Trilinear_Clamp_Aniso8'})
        self.assertEqual(self.inline(1622,False),{})
        self.assertEqual(MODERN_MODES[86],'Trilinear_Clamp')
        self.assertEqual(MODERN_MODES[1110],'Trilinear_Clamp_Aniso4')
        self.assertEqual(MODERN_MODES[2134],'Trilinear_Clamp_Aniso16')

    def test_sampler_register(self):
        from project_export import grouped_declarations
        name=self.inline(1622)[1]
        lines=grouped_declarations({name:'SamplerState'},{},inline_slots={name:1})
        self.assertIn('SamplerState '+name+' : register(s1);',lines)
        with self.assertRaises(ValueError):
            grouped_declarations({name:'SamplerState'},{},inline_slots={name:16})

    def test_dynamic_global_subscript(self):
        from project_export import stage_source
        from modern_bindings import QUALIFICATION
        field=dict(resolved_name='_Data',m_Index=32,m_Type=0,m_ArraySize=5,m_Dim=4)
        cb=dict(resolved_name='$Globals',m_Size=112,m_VectorParams=[field])
        b=dict(m_ConstantBuffers=[cb],m_ConstantBufferBindings=[dict(resolved_name='$Globals',m_Index=0)])
        text=stage_source('uint4 a = facs_b0[(2u + (r0).x)];',dict(bindings=b,modern_qualification=QUALIFICATION),'Frag',{}, {})
        self.assertIn('if (index >= 2u && index < 7u)',text)
        self.assertIn('uint j = min(index - 2u, 4u);',text)
        self.assertIn('FragReadCB0(2u + (r0).x)',text)

    def test_unknown_bits_and_slots(self):
        for code in (-1,3,1622|256,1622|4096,False,1622.0):
            with self.assertRaises(ValueError):self.inline(code)
        for args in (dict(slot=16),dict(slot=True),dict(texture=1)):
            with self.assertRaises(ValueError):self.inline(1622,**args)

    def test_untrusted_hlsl_cache(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/'unsafe.hlsl'
            f.write_text('void main(){}')
            with self.assertRaises(ValueError):
                candidate_source(Path(d),{'hlsl_file':f.name},'0'*64,verify_dxbc=True)

    def test_serialized_mask_overrides_absence(self):
        vs=[dict(row('progVertex',k),modern_stage_mask=['A','B']) for k in [(),('A',)]]
        ps=[dict(row('progFragment',k),modern_stage_mask=['A','B']) for k in [(),('A',),('A','B')]]
        with self.assertRaises(VariantError):paired_domain(vs+ps)
        with self.assertRaises(VariantError):projected_desktop_domain(vs+ps)

    def test_unshared_controlled_stage_domains(self):
        vs=[dict(row('progVertex',k),modern_stage_mask=['V']) for k in [(),('V',)]]
        ps=[dict(row('progFragment',k,{n:1 for n in k}),modern_stage_mask=['F']) for k in [(),('F',)]]
        records=[]
        domain,fixed,groups=plan({},vs+ps,True,True,experimental_local_flags=True,projection_records=records)
        self.assertEqual(records[0]['combinedCount'],4)
        self.assertEqual(expanded_domain(fixed,groups),set(domain))
        self.assertEqual(set(directives(fixed,groups)),{'#pragma multi_compile_local_fragment _ F','#pragma multi_compile_vertex _ V'})

    def test_mandatory_fragment_enum(self):
        vs=[dict(row('progVertex',()),modern_stage_mask=[])]
        ps=[dict(row('progFragment',[k],{k:1}),modern_stage_mask=['A','B']) for k in 'AB']
        _,f,g=plan({},vs+ps,True,True,experimental_local_flags=True,projection_records=[])
        self.assertIn('#pragma multi_compile_local_fragment A B',directives(f,g))
        self.assertIn('#if defined(SHADER_STAGE_VERTEX) && !defined(A) && !defined(B)',directives(f,g))

    def test_observed_only_pair(self):
        keys=[(),('A','B'),('C',),('A','B','C')]
        vv=[row(s,k,{n:1 for n in k}) for k in keys for s in ('progVertex','progFragment')]
        with self.assertRaises(VariantError):plan({},vv,False,True,experimental_local_flags=True,projection_records=[])
        d,f,g=plan({},vv,True,True,experimental_local_flags=True,projection_records=[])
        self.assertEqual(coupled_keywords(d),[['A','B']])
        self.assertEqual(len(expanded_domain(f,g)-set(d)),4)
        self.assertNotIn(frozenset(['B']),d)

    def test_bad_common_sampler(self):
        for slot in [-2,16]:
            with self.assertRaises(ValueError):
                verify_declarations({'m_TextureParams':[dict(m_Index=1,m_Dim=2,m_MultiSampled=0,m_SamplerIndex=slot)]},
                                    ('ps_5_0',{}, {1:3},set() if slot<0 else {slot}),'progFragment')

    def test_orphan_indices(self):
        p={'m_NameIndices':[],'progVertex':{'m_PlayerSubPrograms':[[],[],[],[]],'m_ParameterBlobIndices':[[],[],[],[1]]}}
        with self.assertRaisesRegex(ValueError,'orphan'):
            build({'platforms':[4],'m_ParsedForm':{'m_SubShaders':[{'m_Passes':[p]}]}},[],Path('.'),'2022.3.22f1',19)

    def test_keyword_flags(self):
        for flags,ix in (([2],[]),([False],[0]),([0],[False])):
            with self.assertRaises(ValueError):keyword_data({'m_KeywordNames':['X'],'m_KeywordFlags':flags},{'m_KeywordIndices':ix})

    def test_property_flags(self):
        p=dict(m_Name='_T',m_Type=4,m_DefTexture={'m_TexDim':2},m_Flags=132)
        self.assertTrue(prop(p,modern=True).startswith('[NoScaleOffset] [MainTexture] _T'))
        self.assertTrue(prop(p).startswith('_T'))
        self.assertTrue(prop(dict(p,m_Flags=512),modern=True).startswith('// unsupported'))

    def test_integer_bit_pattern(self):
        fields=[('int','m_Type',4,0,[]),('float','m_DefValue[0]',4,0,[]),('int','m_DefTexture',4,0,[])]
        for n in (17,-1,0x7f800001,-2147483648):
            p=value(Reader(struct.pack('<iii',5,n,0),'<'),('SerializedProperty','',12,0,fields))
            self.assertEqual(p['integer_default_bits'],n)
            self.assertEqual(prop(dict(p,m_Name='_I'),modern=True),f'_I ("_I", Integer) = {n}')

if __name__=='__main__':unittest.main()
