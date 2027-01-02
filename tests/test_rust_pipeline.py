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

    def test_indexed_constants(self):
        from test_public8_dev3 import fixture
        plain, instanced = fixture()
        layouts = export.paired_custom_layouts([plain, instanced])
        def custom():
            return export.stage_source('uint4 a = facs_b1[2]; uint4 b = facs_b1[(1u + (r0).x)];',
                instanced,'Fixture',{}, {},set(),custom_layouts=layouts,custom_instancing={})
        with patch.object(nb,'_transform',None):
            reference = custom()
        original = nb.transform
        calls = []
        def checked(op, data):
            value = original(op,data)
            if op==21:
                self.assertIsNotNone(value)
                calls.append(op)
            return value
        with patch.object(nb,'transform',checked):
            self.assertEqual(custom(),reference)
        self.assertEqual(calls,[21])
        def read(base):
            src = f'facs_b1[(0u + (r0).x)] + facs_b0[({base}u + (r1).x)] + facs_b1[7]'
            return nb.constant_reads(src,{0:{},1:{}},(),(),(),(),
                indexed=('VS',{0:[(2,5,'Colors',4)]},{0},{1:9},{}))
        helper, source = read(2)
        self.assertLess(helper.index('VSReadCB1'),helper.index('VSReadCB0'))
        self.assertIn('min(index - 2u, 4u)',helper)
        self.assertIn('VSReadCB0(2u + (r1).x)',source)
        self.assertIn('unity_WorldToObjectArray)[3]',source)
        self.assertIsNone(read(7))

    def test_keyword_partitions(self):
        names = ('A','B','C')
        states = [frozenset(k for i,k in enumerate(names) if row & (1<<i))
                  for row in range(8)]
        for mask in range(1,256):
            domain = {row for i,row in enumerate(states) if mask & (1<<i)}
            fixed = set.intersection(*(set(row) for row in domain))
            keys = set.union(*(set(row) for row in domain)) - fixed
            for scopes in ({}, {'B':'local'}):
                with patch.object(nb,'_transform',None):
                    try:
                        exact = variants.factor_domain(domain, scopes)[1]
                    except variants.VariantError:
                        exact = None
                    sparse = variants.sparse_groups(domain, scopes, research_default=True)
                self.assertEqual(variants._native_groups(domain,keys,scopes,False),exact)
                self.assertIsNotNone(variants._native_groups(domain,keys,scopes,True))
                self.assertEqual(variants.sparse_groups(domain,scopes,research_default=True),sparse)

    def test_native_records(self):
        from test_modern_bindings import blob, buffer, member, ints, text
        from test_public16 import fill
        import gpu_extract as gpu
        import modern_bindings as modern
        field = member('M',0,4,4,1,1,0)
        nested = text('Data')+ints(0,2,64,1)+field
        raw = blob([buffer('CB',128,structs=[nested])],[text('CB')+ints(1,0,0)])
        with patch.object(nb,'_transform',None):
            expected = modern.decode(raw)
        import json
        self.assertEqual(json.loads(nb.transform(17,raw)),expected)
        decls = ints(0x10050,13,0x040000a2,0x107000,2,144,
                     0x04000059,0,0,8,0x0300005a,0,3)
        data = b'DXBC'+bytes(16)+ints(1,44+len(decls),1,36)+b'SHDR'+ints(len(decls))+decls
        with patch.object(modern,'analyze',side_effect=AssertionError('unexpected fallback')):
            self.assertEqual(modern.binary_inventory(data),('vs_5_0',{0:8},{},{3},{2:144}))
        rows = fill()
        words = [int(x,16) for row in rows['instructions'] for x in row['tokens']]
        stream = ints(0x50050,len(words)+2,*words)
        meta = dict(threadGroupSize=[8,1,1], outBuffers=[dict(name='Result',bindPoint=0)])
        with patch.object(nb,'_transform',None):
            expected = gpu.compute_source(rows,'Fill',meta)
        self.assertEqual(gpu._native_compute({'instructions':[]},'Fill',meta,stream),expected)

    def test_native_compute(self):
        from compute_tokens import SCALE, WRITEIMAGE, REVERSE, BLEND
        from test_public16 import fill
        from test_public17 import recover
        import gpu_extract as gpu
        def scalar():
            return gpu.compute_source(fill(), 'Fill', dict(
                threadGroupSize=[8,1,1], outBuffers=[dict(name='Result',bindPoint=0)]))
        original = gpu._native_compute
        def checked(*args):
            source = original(*args)
            self.assertIsNotNone(source)
            return source
        for case in [scalar, *(lambda t=t: recover(t,t==WRITEIMAGE)
                               for t in (SCALE,WRITEIMAGE,REVERSE,BLEND))]:
            with patch.object(nb,'_transform',None):
                expected=case()
            with patch.object(gpu,'_native_compute',checked):
                self.assertEqual(case(),expected)

    def test_gpu_programs(self):
        import gpu_programs as gpu
        from test_source_probe import dxbc
        def key(s):
            return struct.pack('<I',len(s))+s+bytes(-len(s)%4)
        code=b'prefix'+dxbc()
        wrapper=(struct.pack('<6i',201900000,-1,0,0,0,0)+struct.pack('<I',1)+key(b'foo')+
                 struct.pack('<I',1)+key(b'bar')+key(code)+b'tail')
        program=struct.pack('<4I',1,0,len(wrapper),1)
        shader=dict(platforms=[4],compressedBlob=b'ab',offsets=[[0,1]],
                    compressedLengths=[[1,1]],decompressedLengths=[[16,len(wrapper)]])
        def extract():
            with patch.object(gpu,'decompress',side_effect=[program,wrapper]):
                rows=list(gpu.program_blobs(shader,'2022.3.22f1'))
            return rows,gpu.unpack_program(rows[0][3])
        def checked(op,data):
            result=transform(op,data)
            self.assertIsNotNone(result)
            return result
        transform=nb.transform
        with patch.object(nb,'_transform',None):
            expected=extract()
        with patch.object(nb,'transform',checked):
            self.assertEqual(extract(),expected)
            for data in [code,code[:-2],b'MTLB'+bytes(12)+struct.pack('<Q',88)+bytes(64),
                         b'#version 300 es\n\0',b'#version 450\n',b'LOMS'+struct.pack('<5I',65536,0,1,0,24)+b'x',
                         *(struct.pack(e+'6I',0x07230203,65536,0,1,0,65536) for e in '<>')]:
                with patch.object(nb,'_transform',None):
                    expected=gpu.classify(data)
                self.assertEqual(gpu.classify(data),expected)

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
