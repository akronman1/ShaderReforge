"""Regression cases for public.7 without proprietary or user-supplied assets."""
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import unity_reader
from project_export import BUILTIN, emit_variant_blocks, grouped_declarations, supported_bool_layout
from variant_export import LIGHTING_PROFILES, VariantError, expanded_domain, paired_domain, qualified_lighting_domain


class ReaderTests(unittest.TestCase):
    def test_prefilter_skips_decode_and_retains_identity(self):
        node=Mock(data=bytes(16),endian='<',unity='2019.4.31f1',platform=19)
        node.objects={1280:(0,16,48,('Shader','Base',-1,0,[]))}
        node.read.side_effect=AssertionError('excluded shader must not decode')
        with patch.object(unity_reader,'input_files',return_value=nullcontext(({},[('CAB-fixture',4,bytes(16))]))), \
             patch.object(unity_reader,'SerializedFile',return_value=node), \
             patch.object(unity_reader,'object_name',return_value='Standard'):
            row,=unity_reader.native_objects('fixture',shader_filter=lambda name:'builtin' if name=='Standard' else None)
        self.assertEqual(row[:3],('CAB-fixture',1280,48))
        self.assertEqual((row[5].name,row[5].reason),('Standard','builtin'))
        self.assertIsNone(row[6])
        node.read.assert_not_called()

    def test_inconclusive_peek_uses_bounded_normal_decode(self):
        node=Mock(data=bytes(16),endian='<',unity='2019.4.31f1',platform=19)
        node.objects={7:(0,16,48,('Shader','Base',-1,0,[]))}
        node.read.return_value={'m_Name':'Custom'}
        with patch.object(unity_reader,'input_files',return_value=nullcontext(({},[('CAB-fixture',4,bytes(16))]))), \
             patch.object(unity_reader,'SerializedFile',return_value=node), \
             patch.object(unity_reader,'object_name',return_value=''):
            row,=unity_reader.native_objects('fixture',shader_filter=lambda _: 'builtin')
        self.assertEqual(row[5],{'m_Name':'Custom'})
        node.read.assert_called_once_with(7)


class LayoutTests(unittest.TestCase):
    def test_meta_bool_four_lanes_requires_exact_layout(self):
        member=dict(resolved_name='unity_MetaFragmentControl',m_Index=16,m_Dim=4,m_ArraySize=0)
        buffer=dict(resolved_name='UnityMetaPass',m_Size=48)
        self.assertTrue(supported_bool_layout(buffer,member))
        for bad in (dict(member,m_Index=12),dict(member,m_Dim=3),dict(member,m_ArraySize=1)):
            self.assertFalse(supported_bool_layout(buffer,bad))
        self.assertFalse(supported_bool_layout(dict(buffer,m_Size=44),member))
        self.assertEqual(grouped_declarations({}, {}, {member['resolved_name']})[0],'#include "UnityMetaPass.cginc"')
        self.assertEqual(BUILTIN['unity_Lightmap_HDR'],'float4')
        self.assertEqual(BUILTIN['unity_ShadowColor'],'float4')


class DomainTests(unittest.TestCase):
    def test_measured_shortcut_requires_all_stage_combinations(self):
        mode,_,_,_,profile=LIGHTING_PROFILES[0]
        self.assertEqual(len(profile),13)
        p={'m_State':{'m_Tags':{'tags':{'LightMode':mode}}}}
        exact={ks|extra for ks in profile for extra in (frozenset(),frozenset({'USER_LOCAL'}))}
        fixed,groups=qualified_lighting_domain(p,exact,{'USER_LOCAL':'local'})
        self.assertEqual(expanded_domain(fixed,groups),exact)
        hole=frozenset({'DIRECTIONAL','USER_LOCAL'})
        with self.assertRaises(VariantError):
            qualified_lighting_domain(p,exact-{hole},{'USER_LOCAL':'local'})
        fixed,groups=qualified_lighting_domain(p,exact-{hole},{'USER_LOCAL':'local'},True)
        self.assertEqual(expanded_domain(fixed,groups)-(exact-{hole}),{hole})
        with self.assertRaises(VariantError):
            qualified_lighting_domain(p,exact,{'POINT':'local'})

    def test_independent_stage_axes_are_unpaired(self):
        def row(stage,key):
            return {'stage':stage,'keywords_from_pass':key,'binding_status':'MATCHED',
                    'candidates':[{'sha256':'a'}],'bindings':{}}
        with self.assertRaisesRegex(VariantError,'unpaired'):
            paired_domain([row('progVertex',[]),row('progVertex',['A']),
                           row('progFragment',[]),row('progFragment',['B'])])

    def test_compaction_falls_back_with_line_observable_code(self):
        large=('float a; ' * 128,)
        keys=[frozenset(),frozenset({'KW'})]
        rows=[((f'int marker{i};',),large,(),('vertex;',),('fragment;',)) for i in range(2)]
        blocks=[(key,list(sum(parts,()))) for key,parts in zip(keys,rows)]
        compact=emit_variant_blocks(blocks,{'KW'},{},rows)
        self.assertEqual(compact.count(large[0]),1)
        self.assertIn('#error FACS unexpected keyword combination',compact)
        unsafe=[(head,decls,pre,vert,('int line = __LINE__;',)) for head,decls,pre,vert,_ in rows]
        unsafe_blocks=[(key,list(sum(parts,()))) for key,parts in zip(keys,unsafe)]
        self.assertEqual(emit_variant_blocks(unsafe_blocks,{'KW'},{},unsafe),
                         emit_variant_blocks(unsafe_blocks,{'KW'},{}))


if __name__=='__main__':
    unittest.main()
