import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from gpu_extract import compute_source
from compute_tokens import SCALE, WRITEIMAGE, REVERSE, BLEND


def recover(text, image=False, **changes):
    rows=[dict(opcode=int(line.split()[0],16)&2047,tokens=line.split())
          for line in text.splitlines() if line.strip()]
    meta=dict(threadGroupSize=[4,2,1] if image else [8,1,1],
              inBuffers=[] if image else [dict(name='Samples',bindPoint=0,texDimension=-1)],
              outBuffers=[dict(name='Image' if image else 'Values',bindPoint=0,texDimension=2 if image else -1)])
    meta.update(changes)
    return compute_source(dict(profile='cs_5_0',instructions=rows),'Probe',meta)


class ExtendedCompute(unittest.TestCase):
    def test_float(self):
        src=recover(SCALE)
        self.assertIn('StructuredBuffer<uint> Samples : register(t0)',src)
        self.assertIn('mad(asfloat(srValue0), 1.5f, -0.25f)',src)
        self.assertIn('mad(asfloat(srValue0), asfloat(srValue0), 2.0f)',recover(BLEND))

    def test_group_order(self):
        src=recover(REVERSE)
        self.assertIn('groupshared uint srShared[8]',src)
        self.assertLess(src.index('srShared[srLane] ='),src.index('GroupMemoryBarrierWithGroupSync'))
        self.assertLess(src.index('GroupMemoryBarrierWithGroupSync'),src.index(' = srShared['))

    def test_image(self):
        src=recover(WRITEIMAGE,True)
        self.assertIn('RWTexture2D<float4> Image',src)
        self.assertIn('Image[uint2(srThread.x, srThread.y)] = float4(',src)

    def test_reject_unsupported_modifiers_and_layouts(self):
        for text,old,new in [(REVERSE,'010018be','010008be'),
                             (REVERSE,'00000004 00000008','00000004 00002001'),
                             (WRITEIMAGE,'00005555','00004444'),
                             (SCALE,'00199983','00199982'),
                             (SCALE,'00107000 00000000 00000004','00107000 00000000 00000008'),
                             (SCALE,'09000032','09002032')]:
            with self.subTest(old=old),self.assertRaises(ValueError):
                recover(text.replace(old,new),text==WRITEIMAGE)

    def test_metadata_mismatch(self):
        for kwargs in [dict(threadGroupSize=[1,1,1]),dict(inBuffers=[]),
                       dict(inBuffers=[dict(name='Values',bindPoint=0)]),
                       dict(inBuffers=[dict(name='Samples',bindPoint=1)])]:
            with self.assertRaises(ValueError):recover(SCALE,**kwargs)

