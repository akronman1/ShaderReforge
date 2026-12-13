import lzma, struct, tempfile, unittest, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import unity_reader as u

FILTER=dict(id=lzma.FILTER_LZMA1,dict_size=4096,lc=3,lp=0,pb=2)
def compress(data):
    return b'\x5d'+struct.pack('<I',4096)+lzma.compress(data,format=lzma.FORMAT_RAW,filters=[FILTER])
def fixture(rows,at_end=False,declared_extra=0):
    info=bytes(16)+struct.pack('>I',len(rows))
    info+=b''.join(struct.pack('>IIH',n,len(c),mode) for n,c,mode in rows)
    info+=struct.pack('>IqqI',1,0,sum(x[0] for x in rows),4)+b'fixture\0'
    flags=0x200|(0x80 if at_end else 0)
    prefix=b'UnityFS\0'+struct.pack('>I',8)+b'5.x.x\0' + b'2022.3.22f1\0'
    def header(size):
        h=prefix+struct.pack('>qIII',size,len(info),len(info),flags)
        return h+bytes((-len(h))%16)
    body=b''.join(c for n,c,mode in rows)
    if at_end: tail=body+info
    else: tail=info+bytes((-len(info))%16)+body
    return header(len(header(0))+len(tail)+declared_extra)+tail

class LargeLzmaTests(unittest.TestCase):
    def test_spool_and_cross_block_ranges(self):
        a=(b'abc123'*3000); b=b'xyz'; c=b'Q'*9000; d=b'Z'
        for at_end in (False,True):
            with self.subTest(at_end=at_end), tempfile.TemporaryDirectory() as td, patch.object(u,'MAX_BLOCK',4096),patch.object(u,'LZMA_CHUNK',101):
                path=Path(td)/'sample'; path.write_bytes(fixture([(len(a),compress(a),65),(len(b),b,0),(len(c),compress(c),1),(len(d),d,0)],at_end))
                with u.bundle_index(path) as (_,files):
                    node=files[0][2]
                    self.assertEqual(node[:],a+b+c+d)
                    self.assertEqual(node[len(a)-7:len(a)+8],(a+b+c+d)[len(a)-7:len(a)+8])
                    self.assertEqual(node[-4:],b'QQQZ')
                    self.assertEqual(node[:10],a[:10])
    def test_limits_and_cleanup(self):
        raw=b'a'*9000
        with tempfile.TemporaryDirectory() as td, patch.object(u,'MAX_BLOCK',4096):
            path=Path(td)/'sample';path.write_bytes(fixture([(len(raw),compress(raw),1)]))
            with self.assertRaisesRegex(ValueError,'expanded size limit'):
                with u.bundle_index(path,memory_limit=8999): pass
            with patch('tempfile.TemporaryFile',wraps=tempfile.TemporaryFile) as tmp:
                with u.bundle_index(path) as (_,files):
                    self.assertEqual(files[0][2][0:10],raw[:10])
                    self.assertEqual(tmp.call_count,1)
                    # DiskBlock is invalid after the bundle scope closes.
                    node=files[0][2]
                with self.assertRaises(ValueError): node[:10]
            path.write_bytes(fixture([(len(raw),raw,0)]))
            with self.assertRaisesRegex(ValueError,'invalid block extent'):
                with u.bundle_index(path):pass
    def test_malformed_streams(self):
        raw=b'abc'*3000;c=compress(raw)
        for data,n in [(c,len(raw)-1),(c,len(raw)+1),(c[:len(c)//2],len(raw)),(c+b'junk',len(raw)),(b'\xff'+c[1:],len(raw)),(c[:1]+struct.pack('<I',2**30)+c[5:],len(raw))]:
            with self.subTest(n=n,size=len(data)), tempfile.TemporaryFile() as f:
                with self.assertRaises((ValueError,lzma.LZMAError)):
                    u.spool_lzma(data,0,len(data),n,f)
                self.assertLessEqual(f.tell(),n)
    def test_truncated_bundle(self):
        raw=b'a'*9000
        with tempfile.TemporaryDirectory() as td,patch.object(u,'MAX_BLOCK',4096):
            p=Path(td)/'sample';p.write_bytes(fixture([(len(raw),compress(raw),1)],declared_extra=1))
            with self.assertRaisesRegex(ValueError,'bundle size mismatch'):
                with u.bundle_index(p):pass
if __name__=='__main__':unittest.main()
