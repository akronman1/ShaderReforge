"""Differential checks for the optional Rust backend."""
import io
import lzma
import os
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import dxbc
import native_bridge as nb
import project_export as export
import variant_export as variants


@unittest.skipUnless(os.environ.get('SHADERREFORGE_NATIVE'),'requires the Rust DLL')
class RustPipeline(unittest.TestCase):
    def test_loaded(self):
        self.assertTrue(nb._lzma)
        self.assertTrue(nb._transform)

    def test_stream(self):
        raw=bytes(range(256))*10000
        blob=lzma.compress(raw,format=lzma.FORMAT_RAW,filters=[
            dict(id=lzma.FILTER_LZMA1,dict_size=4096,lc=3,lp=0,pb=2)])
        def run(src,size,file=None):
            return nb.expand(src,0,len(src),size,93,4096,file)
        self.assertEqual(run(blob,len(raw)),raw)
        out=io.BytesIO()
        self.assertTrue(run(blob,len(raw),out))
        self.assertEqual(out.getvalue(),raw)
        for src,size in [(blob+b'x',len(raw)),(blob,len(raw)-1),
                         (blob,len(raw)+1),(blob[:len(blob)//2],len(raw))]:
            out=io.BytesIO()
            self.assertIsNone(run(src,size,out))
            self.assertEqual(out.getvalue(),b'')

    def test_tokens(self):
        def decode(*tokens):
            return nb.instructions(struct.pack('<II'+'I'*len(tokens),80,len(tokens)+2,*tokens),dxbc.OPCODES)
        rows=decode(53,3,0xffffffff,(1<<24)|2047)
        self.assertEqual(rows[0]['tokens'],['00000035','00000003','ffffffff'])
        self.assertEqual(rows[1],dict(opcode=2047,name='op_2047',offset_dword=5,tokens=['010007ff']))
        for words in [(53,),(53,0),(53,5),(0,),(2<<24,)]:
            self.assertIsNone(decode(*words))

    def test_pairing(self):
        def row(stage,kw):
            return dict(stage=stage,keywords_from_pass=kw,binding_status='MATCHED',
                        candidates=[1],bindings={})
        for stages in [2,3,5]:
            rows=[]
            for stage in ['progVertex','progFragment','progGeometry','progHull','progDomain'][:stages]:
                for key in ([[]]+[[f'KEY{i}'] for i in range(64)] if stage=='progFragment' else [[]]):
                    rows.append(row(stage,key))
            with patch.object(nb,'_transform',None):
                expected=variants.paired_domain(rows,True)
            original=nb.match
            with patch.object(nb,'match',wraps=original) as matching:
                self.assertEqual(variants.paired_domain(rows,True),expected)
                self.assertEqual(original(*matching.call_args.args),expected)

    def test_projection(self):
        a,b=({frozenset():0,frozenset(k):1} for k in ('A','B'))
        self.assertIsNone(nb.match([a,b],[set('A'),set('B')]))
        actual=nb.match([a,b],[set('A'),set('B')],True)
        self.assertEqual(list(actual.values()),[(0,0),(0,1),(1,0),(1,1)])
        self.assertEqual(actual[frozenset('AB')],(1,1))
        self.assertIsNone(nb.match([a,b],[set('AB'),set('B')],True))
        self.assertIsNone(nb.match([a,b],[set(range(70)),set('B')],True))

    def test_stage(self):
        text='Output main(Input v) { facs_t0.Sample(facs_s2,v); main2; asfloat(asuint(transpose(_M)[2]).xyzw); }'
        self.assertEqual(nb.hlsl_stage(text,'VS',{0:'_Tex'},{2:'sampler_Tex'}),
            'VSOutput VS(VSInput v) { _Tex.Sample(sampler_Tex,v); main2; transpose(_M)[2]; }')
        self.assertIsNone(nb.hlsl_stage('facs_t7','PS',{},{}))
        self.assertIsNone(nb.hlsl_stage('facs_s1','PS',{}, {1:'Input'}))

    def test_selectors(self):
        blocks=[(frozenset(),['one']),(frozenset(['FOG_EXP']),['two'])]*16
        aliases={'FOG_EXP':'FACS_OBSERVED_FOG_EXP'}
        for dynamic in [set(),{'FOG_EXP','B'}]:
            with patch.object(nb,'_transform',None):
                expected=export.emit_variant_blocks(blocks,dynamic,aliases)
            self.assertIsNotNone(nb.selectors(blocks,dynamic,aliases))
            self.assertEqual(export.emit_variant_blocks(blocks,dynamic,aliases),expected)
