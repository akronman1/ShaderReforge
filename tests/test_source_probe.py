"""Synthetic source-schema probes. These are not measurements of KF3 or Unity."""
import hashlib,json,sqlite3,struct,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'Assets/ShaderReforge/Core'),str(ROOT/'tools')]
from modern_bindings import build,decode,source_qualification,QUALIFICATION,PROBE_QUALIFICATION,VERSION
from unity_reader import SerializedFile,SchemaRegistry,native_objects,sniff
from project_export import export_report
from source_probe import (DB_SQL,compute_inventory,shader_inventory,corpus_cover,inventory,collect_schemas,profile_of)
from test_large_lzma import fixture


def int4(*v):return struct.pack('<'+'i'*len(v),*v)
def dxbc(stage=1):
    tokens=struct.pack('<3I',(stage<<16)|0x50,3,0x0100003e)
    return b'DXBC'+bytes(16)+struct.pack('<4I',1,44+len(tokens),1,36)+b'SHDR'+struct.pack('<I',len(tokens))+tokens

def wrapper(code,typ):
    return int4(VERSION,typ)+bytes(16)+int4(0,len(code))+code+bytes((-len(code))%4)

def lz4_literals(b):
    n=len(b)
    if n<15:return bytes([n<<4])+b
    extra=n-15;return b'\xf0'+b'\xff'*(extra//255)+bytes([extra%255])+b

def shader_fixture():
    raw=[wrapper(dxbc(),16),int4(VERSION,0,0),wrapper(dxbc(0),18)]
    pos=4+12*len(raw);table=[]
    for r in raw:table.append(struct.pack('<III',pos,len(r),0));pos+=len(r)
    segment=int4(len(raw))+b''.join(table)+b''.join(raw);compressed=lz4_literals(segment)
    def prog(bi,typ):return {'m_SubPrograms':[],'m_PlayerSubPrograms':[[],[],[],[{'m_BlobIndex':bi,'m_GpuProgramType':typ,'m_KeywordIndices':[]}]],'m_ParameterBlobIndices':[[],[],[],[1]],'m_CommonParameters':{},'m_SerializedKeywordStateMask':[]}
    return {'platforms':[4],'offsets':[[0]],'compressedLengths':[[len(compressed)]],'decompressedLengths':[[len(segment)]],'compressedBlob':compressed,
            'm_ParsedForm':{'m_Name':'Fixture','m_KeywordNames':[],'m_KeywordFlags':[],'m_SubShaders':[{'m_Passes':[{'m_NameIndices':[],'progVertex':prog(0,16),'progFragment':prog(2,18)}]}]}},raw

def serialized(name='Example/Shader',unity='2022.3.67f2',tree=True,cl=48,digest=b'\x11'*16):
    # Minimal valid serialized-format-22 fixture, no copied Unity type trees.
    typ=b'Shader' if cl==48 else b'ComputeShader';strings=typ+b'\0Base\0string\0m_Name\0'
    row=lambda depth,t,n:struct.pack('<hBBIIiiiQ',1,depth,0,t,n,-1,depth,0,0)
    ts=struct.pack('<ii',2,len(strings))+row(0,0,len(typ)+1)+row(1,len(typ)+6,len(typ)+13)+strings
    data=int4(len(name.encode()))+name.encode();data+=bytes((-len(data))%4)
    meta=unity.encode()+b'\0'+int4(19)+bytes([int(tree)])+int4(1)+struct.pack('<iBh',cl,0,-1)+digest
    if tree:meta+=ts+int4(0)
    meta+=int4(1);meta+=bytes((-(48+len(meta)))%4);meta+=struct.pack('<qqIi',12345,0,len(data),0)
    off=48+len(meta);header=struct.pack('>4I',0,0,22,0)+bytes(4)+struct.pack('>Iqqq',len(meta),off+len(data),off,0)
    return header+meta+data

class SourceTests(unittest.TestCase):
    def test_patch_scope(self):
        self.assertEqual(source_qualification('2022.3.22f1'),QUALIFICATION)
        for v in ('2022.3.21f1','2022.3.67f2','2022.3.999f1'):
            with self.assertRaises(ValueError):source_qualification(v)
            self.assertEqual(source_qualification(v,probe_source=True),PROBE_QUALIFICATION)
        for v in ('2021.3.67f2','2022.2.67f2','2023.3.22f1','6000.0.1f1','2022.3.67f2junk'):
            with self.assertRaises(ValueError):source_qualification(v,probe_source=True)
    def test_full_structural_probe(self):
        obj,raw=shader_fixture()
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);entries=[]
            for i,data in enumerate(raw):
                f=root/str(i)
                if i==1:
                    f.write_bytes(data);entries.append(dict(blob_index=i,platform=4,file=f.name,format='PARAMETERS_UNDECODED',entry_sha256=hashlib.sha256(data).hexdigest()));continue
                payload=dxbc(1 if i==0 else 0);f.write_bytes(payload)
                entries.append(dict(blob_index=i,platform=4,file=f.name,format='DXBC',sha256=hashlib.sha256(payload).hexdigest(),gpu_program_type=16 if i==0 else 18,header_version=VERSION,keywords=[]))
            with self.assertRaisesRegex(ValueError,'source version'):build(obj,entries,root,'2022.3.67f2',19)
            vv=build(obj,entries,root,'2022.3.67f2',19,probe_source=True)
            self.assertEqual(len(vv),2);self.assertTrue(all(v['binding_status']=='MATCHED' and v['modern_qualification']==PROBE_QUALIFICATION and v['source_semantics']=='UNVALIDATED' for v in vv))
            self.assertTrue(all(v['modern_qualification']==QUALIFICATION for v in build(obj,entries,root,'2022.3.22f1',19,probe_source=True)))
            (root/'1').write_bytes(raw[1]+b'bad')
            vv=build(obj,entries,root,'2022.3.67f2',19,probe_source=True)
            self.assertTrue(all(v['binding_status']=='UNRESOLVED' and 'hash mismatch' in v['reason'] for v in vv))
    def test_stage_only_guard(self):
        for kw in ({'probe_source':True},{'probe_source':True,'modern':True,'compatibility':False},{'probe_source':True,'experimental_modern':True,'compatibility':False}):
            with self.assertRaisesRegex(ValueError,'source version probe requires'):export_report('missing','missing',**kw)
    def test_native_assets_schema_cache(self):
        raw=serialized();parsed=SerializedFile(raw);self.assertEqual(parsed.read(12345)['m_Name'],'Example/Shader')
        reg=SchemaRegistry()
        for k,t in parsed.embedded_schemas:reg.add(k,t,{'fixture':True})
        stripped=serialized('Example/Stripped',tree=False)
        with self.assertRaisesRegex(ValueError,'stripped type tree'):SerializedFile(stripped).read(12345)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'schemas.json';reg.save(p);reloaded=SchemaRegistry.load(p)
            self.assertEqual(SerializedFile(stripped,reloaded).read(12345)['m_Name'],'Example/Stripped')
            for wrong in (serialized(tree=False,unity='2022.3.21f1'),serialized(tree=False,digest=b'\x22'*16),serialized(tree=False,cl=72)):
                with self.assertRaisesRegex(ValueError,'stripped type tree'):SerializedFile(wrong,reloaded).read(12345)
            key,tr=parsed.embedded_schemas[0]
            with self.assertRaisesRegex(ValueError,'conflicting'):reloaded.add(key,('Shader','Base',-1,0,[]),{})
            self.assertIsNone(reloaded.get(key))
    def test_disguised_bundle_and_compute(self):
        raw=serialized(cl=72)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'not_an_image.png';p.write_bytes(fixture([(len(raw),raw,0)]))
            self.assertEqual(sniff(p),'UnityFS')
            self.assertEqual(list(native_objects(p,include_materials=False)),[])
            row,=native_objects(p,include_compute=True,include_materials=False)
            self.assertEqual(row[:3],('fixture',12345,72));self.assertEqual(row[3],'2022.3.67f2');self.assertEqual(row[5]['m_Name'],'Example/Shader')
    def test_corpus_binary_cover_and_compute(self):
        db=sqlite3.connect(':memory:');db.executescript(DB_SQL)
        obj,_=shader_fixture()
        for fid in (1,2):
            db.execute('INSERT INTO files(id,path,sha256,status) VALUES(?,?,?,?)',(fid,f'input{fid}','x','INVENTORIED'))
            oid=db.execute('INSERT INTO objects(file_id,serialized_file,path_id,class_id) VALUES(?,?,?,?)',(fid,'CAB','1',48)).lastrowid
            self.assertEqual(shader_inventory(db,fid,oid,obj,'2022.3.67f2',None),'DXBC_INVENTORIED')
        oid=db.execute('INSERT INTO objects(file_id,serialized_file,path_id,class_id) VALUES(?,?,?,?)',(2,'CAB','2',72)).lastrowid
        self.assertEqual(compute_inventory(db,2,oid,{'m_Variants':[{'kernels':[{'uniqueVariants':[{'code':b'\0'*16+dxbc(5)}]}]}]},None),'COMPUTE_DXBC_UNQUALIFIED')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM payloads').fetchone()[0],3)
        self.assertEqual(db.execute('SELECT COUNT(*) FROM variant_refs').fetchone()[0],4)
        cover=corpus_cover(db);self.assertEqual(cover['covered'],3);self.assertEqual(len(cover['selected_inputs']),1);self.assertEqual(cover['selected_inputs'][0]['path'],'input2')
    def test_inventory_directory_provenance(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'input';root.mkdir();(root/'one.assets').write_bytes(serialized());(root/'two.resource').write_bytes(b'unknown')
            (root/'other.png').write_bytes(b'PNG')
            result=inventory(root,Path(td)/'out')
            self.assertEqual(result['shader_names'],['Example/Shader']);self.assertEqual(result['file_status'],{'INVENTORIED':1,'RESOURCE_SIDECAR_UNOPENED':1,'SKIPPED_FORMAT':1})
            self.assertEqual(result['unique_dxbc'],0)
            self.assertEqual(result['object_status'],{'NO_DIRECT_PROGRAMS':1})
            self.assertFalse(result['complete_for_observed_graphics']) # No actual binaries cannot qualify a corpus.
    def test_oracle_not_mandatory(self):
        self.assertEqual(profile_of(dxbc(5)),'cs_5_0')
        self.assertEqual(decode(int4(VERSION,0,0)),{'m_ConstantBuffers':[],'m_ConstantBufferBindings':[],'m_TextureParams':[],'m_Samplers':[]})

if __name__=='__main__':unittest.main()
