import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import unity_reader as reader


class NativeTests(unittest.TestCase):
    def test_lz4_overlap_and_errors(self):
        for data,size in [(b'\x25ab\x02\x00\x10!',12),
                          (b'\xf0\x01'+bytes(range(16)),16),
                          (b'\x1fa\x01\x00\xff\x01\x00',276)]:
            expected=reader._python_lz4(data,size)
            if reader._NATIVE:
                import ctypes
                buf=ctypes.create_string_buffer(size)
                self.assertEqual(reader._NATIVE.sr_lz4_v1(data,len(data),buf,size),1)
                self.assertEqual(buf.raw,expected)
            self.assertEqual(reader.decompress_lz4_block(data,size),expected)
        for data in (b'',b'\x00\0\0',b'\xf0',b'\x10a\x01\x00',b'\x10a\x02\x00\x00'):
            with self.assertRaises(ValueError):
                reader.decompress_lz4_block(data,5)

    def test_schema_alignment_and_limits(self):
        elem=('pair','data',-1,0,[('UInt16','id',2,0,[]),('string','name',-1,0,[])])
        tree=('Array','items',-1,0x4000,[('int','size',4,0,[]),elem])
        data=b'\x01\0\0\0\x07\0\x01\0\0\0x\0'
        r=reader.Reader(data,'<')
        budget=[5]
        reader.skip_value(r,tree,budget)
        self.assertEqual((r.pos,budget[0]),(12,1))
        if reader._NATIVE:
            plan=reader._skip_plan(tree)
            result=reader._NATIVE.sr_skip_v1(data,len(data),plan,len(plan)//4,0,5)
            self.assertEqual(result,(1<<32)+12)
        for raw,steps in [(data,3),(data[:-1],5),(b'\xff'*4,5)]:
            with self.assertRaises(ValueError):
                reader.skip_value(reader.Reader(raw,'<'),tree,[steps])
