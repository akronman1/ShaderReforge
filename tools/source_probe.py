#!/usr/bin/env python3
"""Read-only source-version qualification and corpus inventory (no Unity launch)."""
import argparse
import collections
import hashlib
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path

CORE=Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'
sys.path.insert(0,str(CORE))
from unity_reader import sniff, input_files, SerializedFile, SchemaRegistry, native_objects, unitypy_objects, MAX_BLOCK
from shader_decompiler import file_sha, sha, as_json, modern_parameter_records
from gpu_programs import program_blobs, unpack_program, classify, D3D11_COMPILER_PLATFORM
from dxbc import dxbc_view, STAGES
from modern_bindings import keyword_data
from reconstruct import keyword_names

DB_SQL='''
PRAGMA foreign_keys=ON;
CREATE TABLE files(id INTEGER PRIMARY KEY,path TEXT NOT NULL UNIQUE,sha256 TEXT,bytes INTEGER,format TEXT,status TEXT,error TEXT);
CREATE TABLE nodes(file_id INTEGER NOT NULL REFERENCES files(id),name TEXT,flags INTEGER,bytes INTEGER);
CREATE TABLE objects(id INTEGER PRIMARY KEY,file_id INTEGER NOT NULL REFERENCES files(id),serialized_file TEXT,path_id TEXT,class_id INTEGER,name TEXT,unity TEXT,platform TEXT,status TEXT,error TEXT,metadata_json TEXT,UNIQUE(file_id,serialized_file,path_id,class_id));
CREATE TABLE payloads(sha256 TEXT PRIMARY KEY,bytes INTEGER,profile TEXT);
CREATE TABLE entries(id INTEGER PRIMARY KEY,object_id INTEGER NOT NULL REFERENCES objects(id),slot INTEGER,blob_index INTEGER,segment INTEGER,format TEXT,entry_sha256 TEXT,entry_bytes INTEGER,dxbc_sha256 TEXT REFERENCES payloads(sha256),payload_offset INTEGER,header_json TEXT,field_path TEXT,error TEXT);
CREATE TABLE variant_refs(id INTEGER PRIMARY KEY,object_id INTEGER NOT NULL REFERENCES objects(id),subshader INTEGER,pass_index INTEGER,stage TEXT,group_index INTEGER,variant_index INTEGER,blob_index INTEGER,parameter_index INTEGER,dxbc_sha256 TEXT REFERENCES payloads(sha256),status TEXT,metadata_json TEXT);
CREATE TABLE diagnostics(file_id INTEGER REFERENCES files(id),object_id INTEGER REFERENCES objects(id),phase TEXT,message TEXT);
CREATE INDEX entries_object ON entries(object_id);
CREATE INDEX entries_payload ON entries(dxbc_sha256);
CREATE INDEX objects_file ON objects(file_id);
CREATE INDEX refs_object ON variant_refs(object_id);
'''

def encode(obj):return json.dumps(as_json(obj),ensure_ascii=False,allow_nan=False,separators=(',',':'))
def save_json(path,obj):Path(path).write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2)+'\n',encoding='utf-8')
def require(ok,message):
    if not ok:raise ValueError(message)

def paths(root,listing=None,additional=()):
    if additional:
        require(not listing,'--input-list and --additional-root are mutually exclusive')
        seen=set()
        for r in (root,*additional):
            for path in paths(r):
                path=path.resolve()
                if path not in seen:seen.add(path);yield path
        return
    root=Path(root).resolve()
    require(root.is_dir() or root.is_file(),'input does not exist: '+str(root))
    def linked(p):
        import stat
        return p.is_symlink() or bool(getattr(p.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0))
    if listing:
        require(root.is_dir(),'--input-list requires a directory root')
        seen=set()
        for line in Path(listing).read_text(encoding='utf-8-sig').splitlines():
            if not line.strip():continue
            original=root/line.strip();p=original.resolve()
            require(p.is_relative_to(root) and p.is_file() and not linked(original),'input-list invalid or outside root: '+line)
            if p not in seen:seen.add(p);yield p
    elif root.is_file():yield root
    else:
        def fail(ex):raise ex
        for folder,dirs,files in os.walk(root,followlinks=False,onerror=fail):
            base=Path(folder);dirs[:]=sorted(d for d in dirs if not linked(base/d))
            for name in sorted(files):
                p=base/name
                if p.is_file() and not linked(p):yield p

def new_output(root,out,additional=()):
    root=Path(root).resolve();out=Path(out).resolve()
    for source in (root,*(Path(x).resolve() for x in additional)):
        require(out!=source and (not source.is_dir() or not out.is_relative_to(source)),'output must be outside input tree')
    require(not out.exists() or (out.is_dir() and not any(out.iterdir())),'choose a new or empty output directory')
    out.mkdir(parents=True,exist_ok=True);return out

def profile_of(data):
    _,chunks=dxbc_view(data)
    code=[c for t,c in chunks if t in ('SHDR','SHEX')]
    require(len(code)==1 and len(code[0])>=8 and len(code[0])%4==0,'DXBC token stream missing or ambiguous')
    v,n=struct.unpack_from('<II',code[0]);require(n==len(code[0])//4,'DXBC token extent mismatch')
    return f'{STAGES.get(v>>16,"type"+str(v>>16))}_{(v>>4)&15}_{v&15}'

def payload(db,data,original,offset,store):
    require(type(offset) is int and 0<=offset<=len(original)-len(data) and original[offset:offset+len(data)]==data,'DXBC differs from original byte slice')
    digest=sha(data);profile=profile_of(data)
    db.execute('INSERT OR IGNORE INTO payloads VALUES(?,?,?)',(digest,len(data),profile))
    if store is not None:
        folder=store/digest[:2];folder.mkdir(parents=True,exist_ok=True);path=folder/(digest+'.dxbc')
        if path.exists():require(path.stat().st_size==len(data) and file_sha(path)==digest,'CAS hash mismatch')
        else:
            with path.open('xb') as f:f.write(data)
    return digest,profile

def diagnostic(db,fid,oid,phase,message):
    db.execute('INSERT INTO diagnostics VALUES(?,?,?,?)',(fid,oid,phase,str(message)))

def insert_entry(db,oid,slot,index,segment,fmt,raw,digest=None,offset=None,header=None,field=None,error=None):
    db.execute('''INSERT INTO entries(object_id,slot,blob_index,segment,format,entry_sha256,entry_bytes,dxbc_sha256,payload_offset,header_json,field_path,error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
               (oid,slot,index,segment,fmt,sha(raw),len(raw),digest,offset,encode(header) if header is not None else None,field,error))

def reference_rows(obj,entries,parameters):
    parsed=obj.get('m_ParsedForm',{})
    for si,sub in enumerate(parsed.get('m_SubShaders',[])):
        for pi,pa in enumerate(sub.get('m_Passes',[])):
            for stage,prog in pa.items():
                if not isinstance(prog,dict):continue
                if 'm_PlayerSubPrograms' in prog:
                    groups=prog.get('m_PlayerSubPrograms',[]);params=prog.get('m_ParameterBlobIndices',[])
                    for gi,group in enumerate(groups):
                        p=params[gi] if gi<len(params) else []
                        for vi,sp in enumerate(group):
                            parameter=p[vi] if vi<len(p) else None
                            bi=sp.get('m_BlobIndex');typ=sp.get('m_GpuProgramType');found=entries.get(bi)
                            meta={'gpu_type':typ,'keyword_indices':sp.get('m_KeywordIndices',[]),'stage_mask':prog.get('m_SerializedKeywordStateMask')}
                            try:
                                kw,flags=keyword_data(parsed,sp);meta.update(keywords=kw,keyword_flags=flags)
                                status='REFERENCED' if found and found[1]==typ and parameter in parameters and len(p)==len(group) else 'UNRESOLVED'
                            except (ValueError,TypeError,KeyError,IndexError) as ex:meta['error']=str(ex);status='UNRESOLVED'
                            yield si,pi,stage,gi,vi,bi,parameter,found[0] if found and found[1]==typ else None,status,encode(meta)
                    if len(groups)!=len(params) or any(len(p)!=len(g) for g,p in zip(groups,params)):
                        yield si,pi,stage,-1,-1,None,None,None,'UNRESOLVED',encode({'error':'modern program/parameter group cardinality mismatch'})
                for vi,sp in enumerate(prog.get('m_SubPrograms',[])):
                    bi=sp.get('m_BlobIndex');typ=sp.get('m_GpuProgramType');found=entries.get(bi)
                    kw=keyword_names(pa,sp)
                    meta={'gpu_type':typ,'keywords':kw,'hardware_tier':sp.get('m_ShaderHardwareTier')}
                    status='REFERENCED' if found and found[1]==typ and not any(k.startswith('#index:') for k in kw) else 'UNRESOLVED'
                    yield si,pi,stage,-1,vi,bi,None,found[0] if found and found[1]==typ else None,status,encode(meta)

def shader_inventory(db,fid,oid,obj,unity,store):
    require(isinstance(obj,dict),'shader object not a mapping')
    slots=obj.get('platforms',[])
    if not slots and not obj.get('compressedBlob'):
        # UsePass/Fallback shells legitimately have no direct binaries.
        refs=list(reference_rows(obj,{},set()))
        if not refs:return 'NO_DIRECT_PROGRAMS'
    if D3D11_COMPILER_PLATFORM not in slots:
        diagnostic(db,fid,oid,'compiler_slot','D3D11 slot 4 absent; observed slots '+str(slots));return 'NO_D3D11_SLOT'
    require(slots.count(4)==1,'duplicate D3D11 compiler slot')
    raw=list(program_blobs(obj,unity,(4,)))
    params=modern_parameter_records(obj,raw)
    records={};errors=0
    for slot,index,seg,record in raw:
        if index in params:
            insert_entry(db,oid,slot,index,seg,'PARAMETER_REFERENCE',record);continue
        try:
            header,code=unpack_program(record);fmt,data,offset=classify(code,header['gpu_program_type'])
            if fmt!='DXBC':raise ValueError('unsupported D3D11 payload '+fmt)
            digest,profile=payload(db,data,code,offset,store)
            records[index]=(digest,header['gpu_program_type'])
            # offset is relative to unpacked code, whose exact byte range is retained by the wrapper hash.
            insert_entry(db,oid,slot,index,seg,fmt,record,digest,offset,dict(header,profile=profile))
        except (ValueError,TypeError,KeyError,IndexError,struct.error,OSError) as ex:
            errors+=1;insert_entry(db,oid,slot,index,seg,'ERROR',record,error=str(ex));diagnostic(db,fid,oid,'program',f'blob {index}: {ex}')
    for row in reference_rows(obj,records,params):
        db.execute('''INSERT INTO variant_refs(object_id,subshader,pass_index,stage,group_index,variant_index,blob_index,parameter_index,dxbc_sha256,status,metadata_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',(oid,*row))
        if row[-2]=='UNRESOLVED':errors+=1;diagnostic(db,fid,oid,'reference',f'subshader {row[0]}, pass {row[1]}, {row[2]}, group {row[3]}, variant {row[4]}: unresolved reference')
    return 'PARTIAL' if errors else 'DXBC_INVENTORIED' if records else 'NO_DIRECT_PROGRAMS'

def compute_code_fields(obj):
    """Only inspect explicit code fields, never carve arbitrary asset bytes."""
    def visit(value,path,depth):
        require(depth<=96,'compute metadata nesting limit')
        if isinstance(value,dict):
            for k,v in value.items():
                q=path+[str(k)]
                if k in ('code','m_Code') and isinstance(v,(bytes,bytearray,memoryview,list)):
                    if isinstance(v,list):
                        if not all(type(x) is int and 0<=x<256 for x in v):
                            yield '/'.join(q),None;continue
                    yield '/'.join(q),bytes(v)
                elif isinstance(v,(dict,list)):yield from visit(v,q,depth+1)
        elif isinstance(value,list):
            for i,v in enumerate(value):
                if isinstance(v,(dict,list)):yield from visit(v,path+[str(i)],depth+1)
    yield from visit(obj,[],0)

def compute_context(obj,field):
    # Provenance only: preserve the serialized variant mapping verbatim.
    m=re.fullmatch(r'(variants|m_Variants)/(\d+)/kernels/(\d+)/(?:uniqueVariants/(\d+)/)?(?:code|m_Code)',field)
    if not m:return {}
    try:
        platform=obj[m[1]][int(m[2])];kernel=platform['kernels'][int(m[3])];vi=int(m[4]) if m[4] is not None else None
        variant=kernel['uniqueVariants'][vi] if vi is not None else kernel
        return dict(targetRenderer=platform.get('targetRenderer'),targetLevel=platform.get('targetLevel'),kernel=kernel.get('name'),
                    uniqueVariantIndex=vi,threadGroupSize=variant.get('threadGroupSize'),requirements=variant.get('requirements'),
                    variantIndices=kernel.get('variantIndices'),globalKeywords=kernel.get('globalKeywords'),localKeywords=kernel.get('localKeywords'),dynamicKeywords=kernel.get('dynamicKeywords'))
    except (ValueError,TypeError,KeyError,IndexError):return {}

def compute_inventory(db,fid,oid,obj,store):
    found=0;bad=0;total=0
    for field,code in compute_code_fields(obj):
        total+=1
        if not code:
            bad+=1;diagnostic(db,fid,oid,'compute_code',field+': empty or unrecognized serialized code field');continue
        try:
            require(len(code)<=MAX_BLOCK,'compute code field exceeds limit')
            fmt,data,offset=classify(code)
            require(fmt=='DXBC','compute code is not recognized D3D11 DXBC: '+fmt)
            require(profile_of(data).startswith('cs_'),'compute code does not have a CS profile')
            digest,profile=payload(db,data,code,offset,store)
            insert_entry(db,oid,-1,total-1,0,'COMPUTE_DXBC',code,digest,offset,dict(profile=profile,platform_binding='UNQUALIFIED',**compute_context(obj,field)),field)
            found+=1
        except (ValueError,TypeError,KeyError,IndexError,struct.error,OSError) as ex:
            bad+=1;insert_entry(db,oid,-1,total-1,0,'COMPUTE_UNQUALIFIED',code,field=field,error=str(ex));diagnostic(db,fid,oid,'compute_code',field+': '+str(ex))
    diagnostic(db,fid,oid,'compute_qualification',f'{found}/{total} explicit code fields contain CS DXBC; kernel/platform/keyword mapping and compute HLSL not qualified')
    return 'COMPUTE_DXBC_PARTIAL' if found and bad else 'COMPUTE_DXBC_UNQUALIFIED' if found else 'COMPUTE_LAYOUT_UNQUALIFIED'

def oracle_objects(path):
    # Independent UnityPy type-tree decoding; the DXBC record parser is shared.
    import UnityPy
    env=UnityPy.load(str(path))
    for obj in env.objects:
        cl=int(obj.type.value)
        if cl not in (48,72):continue
        asset=obj.assets_file
        try:yield asset.name,obj.path_id,cl,str(asset.unity_version),str(asset.target_platform),obj.read_typetree(),None
        except Exception as ex:yield asset.name,obj.path_id,cl,str(asset.unity_version),str(asset.target_platform),None,str(ex)

def corpus_cover(db):
    # Greedy set cover over *observed* hashes, not names. Deterministic tie break.
    # SQL keeps the full inverted index on disk, no per-corpus Python blob cache.
    db.executescript('DROP TABLE IF EXISTS temp.cover_edges; DROP TABLE IF EXISTS temp.remaining; CREATE TEMP TABLE cover_edges AS SELECT DISTINCT o.file_id AS file_id,e.dxbc_sha256 AS sha FROM entries e JOIN objects o ON o.id=e.object_id WHERE e.dxbc_sha256 IS NOT NULL; CREATE INDEX temp.cover_sha ON cover_edges(sha,file_id); CREATE INDEX temp.cover_file ON cover_edges(file_id,sha); CREATE TEMP TABLE remaining(sha TEXT PRIMARY KEY); INSERT INTO remaining SELECT sha256 FROM payloads;')
    total=db.execute('SELECT COUNT(*) FROM remaining').fetchone()[0];selected=[]
    while True:
        best=db.execute('SELECT file_id,COUNT(*) n FROM cover_edges JOIN remaining USING(sha) GROUP BY file_id ORDER BY n DESC,file_id LIMIT 1').fetchone()
        if not best:break
        fid,n=best
        row=db.execute('SELECT path,sha256,status FROM files WHERE id=?',(fid,)).fetchone()
        db.execute('DELETE FROM remaining WHERE sha IN (SELECT sha FROM cover_edges WHERE file_id=?)',(fid,))
        selected.append(dict(path=row[0],sha256=row[1],status=row[2],new_hashes=n))
    left=db.execute('SELECT COUNT(*) FROM remaining').fetchone()[0]
    require(sum(s['new_hashes'] for s in selected)+left==total,'set cover count mismatch')
    return dict(algorithm='deterministic greedy; not proof of mathematical minimum',observed_unique_dxbc=total,covered=total-left,uncovered=left,selected_inputs=selected)

def inventory(root,out,reader='native',schema_cache=None,listing=None,store_dxbc=False,additional=()):
    out=new_output(root,out,additional);schemas=SchemaRegistry.load(schema_cache) if schema_cache else None
    if reader=='oracle':import UnityPy  # fail before scanning if absent
    db=sqlite3.connect(out/'inventory.sqlite3');db.executescript(DB_SQL)
    store=out/'dxbc' if store_dxbc else None
    try:
        for index,path in enumerate(paths(root,listing,additional),1):
            try:st=path.stat();kind=sniff(path)
            except OSError as ex:
                db.execute('INSERT INTO files(path,status,error) VALUES(?,?,?)',(str(path),'INPUT_ERROR',str(ex)));db.commit();continue
            if not kind:
                status='RESOURCE_SIDECAR_UNOPENED' if path.suffix.lower() in ('.ress','.resource') else 'SKIPPED_FORMAT'
                db.execute('INSERT INTO files(path,bytes,format,status) VALUES(?,?,?,?)',(str(path),st.st_size,None,status));db.commit();continue
            try:digest=file_sha(path)
            except OSError as ex:
                db.execute('INSERT INTO files(path,bytes,format,status,error) VALUES(?,?,?,?,?)',(str(path),st.st_size,kind,'INPUT_ERROR',str(ex)));db.commit();continue
            fid=db.execute('INSERT INTO files(path,sha256,bytes,format,status) VALUES(?,?,?,?,?)',(str(path),digest,st.st_size,kind,'IN_PROGRESS')).lastrowid
            counts=collections.Counter();fatal=None
            def on_node(name,flags,size):db.execute('INSERT INTO nodes VALUES(?,?,?,?)',(fid,name,flags,size))
            try:
                rows=(native_objects(path,include_compute=True,include_materials=False,schemas=schemas,on_node=on_node) if reader=='native' else
                      unitypy_objects(path,include_compute=True,include_materials=False,on_node=on_node) if reader=='unitypy' else oracle_objects(path))
                for name,pid,cl,unity,platform,obj,error in rows:
                    if cl not in (48,72):
                        diagnostic(db,fid,None,'serialized_file',name+': '+str(error));counts['ERROR']+=1;continue
                    label=None if obj is None else obj.get('m_ParsedForm',{}).get('m_Name') or obj.get('m_Name')
                    # Class 72 is never added to the Shader count.
                    metadata=None if obj is None else encode(obj) if cl==72 else encode({'platforms':obj.get('platforms',[]),'keyword_names':obj.get('m_ParsedForm',{}).get('m_KeywordNames',[]),'fallback':obj.get('m_ParsedForm',{}).get('m_FallbackName'),'dependencies':obj.get('m_Dependencies',[])})
                    oid=db.execute('''INSERT INTO objects(file_id,serialized_file,path_id,class_id,name,unity,platform,status,error,metadata_json) VALUES(?,?,?,?,?,?,?,?,?,?)''',(fid,name,str(pid),cl,label,unity,str(platform),'IN_PROGRESS',error,metadata)).lastrowid
                    if error or obj is None:
                        status='OBJECT_READ_ERROR';diagnostic(db,fid,oid,'object',error or 'empty object')
                    else:
                        try:status=shader_inventory(db,fid,oid,obj,unity,store) if cl==48 else compute_inventory(db,fid,oid,obj,store)
                        except Exception as ex:status='OBJECT_PROGRAM_ERROR';error=str(ex);diagnostic(db,fid,oid,'program_table',error)
                        if not label:diagnostic(db,fid,oid,'name','object name unavailable');counts['ERROR']+=1
                    db.execute('UPDATE objects SET status=?,error=? WHERE id=?',(status,error,oid));counts[status]+=1
                after=path.stat();require((st.st_size,st.st_mtime_ns)==(after.st_size,after.st_mtime_ns),'input changed during read')
            except Exception as ex:fatal=str(ex);diagnostic(db,fid,None,'container',fatal)
            bad=any(k not in ('DXBC_INVENTORIED','NO_DIRECT_PROGRAMS') for k in counts)
            status='PARTIAL' if fatal or bad else 'INVENTORIED' if counts else 'NO_SHADER_OBJECTS'
            db.execute('UPDATE files SET status=?,error=? WHERE id=?',(status,fatal,fid));db.commit()
            if index<=20 or index%100==0:print(f'[{index}] {path.name}: {status}; {dict(counts)}',flush=True)
        cover=corpus_cover(db)
        counts=lambda q:dict(db.execute(q).fetchall())
        summary=dict(reader=reader,source_root=str(Path(root).resolve()),
                     additional_roots=[str(Path(x).resolve()) for x in additional],
                     file_status=counts('SELECT status,COUNT(*) FROM files GROUP BY status'),
                     object_status=counts('SELECT status,COUNT(*) FROM objects GROUP BY status'),
                     shader_objects=db.execute('SELECT COUNT(*) FROM objects WHERE class_id=48').fetchone()[0],
                     compute_objects=db.execute('SELECT COUNT(*) FROM objects WHERE class_id=72').fetchone()[0],
                     shader_names=[r[0] for r in db.execute('SELECT DISTINCT name FROM objects WHERE class_id=48 AND name IS NOT NULL ORDER BY name')],
                     unique_dxbc=db.execute('SELECT COUNT(*) FROM payloads').fetchone()[0],
                     graphics_unique_dxbc=db.execute('SELECT COUNT(DISTINCT dxbc_sha256) FROM entries JOIN objects ON objects.id=entries.object_id WHERE class_id=48').fetchone()[0],
                     compute_unique_dxbc=db.execute('SELECT COUNT(DISTINCT dxbc_sha256) FROM entries JOIN objects ON objects.id=entries.object_id WHERE class_id=72').fetchone()[0],
                     entry_formats=counts('SELECT format,COUNT(*) FROM entries GROUP BY format'),
                     reference_status=counts('SELECT status,COUNT(*) FROM variant_refs GROUP BY status'),
                     versions=counts('SELECT unity,COUNT(*) FROM objects GROUP BY unity'),
                     diagnostics=counts('SELECT phase,COUNT(*) FROM diagnostics GROUP BY phase'),
                     cover={k:v for k,v in cover.items() if k!='selected_inputs'},
                     schema_cache_sha256=file_sha(Path(schema_cache)) if schema_cache else None,
                     scope='observed D3D11 payloads only; unresolved objects and compute semantics are not covered by a binary cover claim')
        summary['complete_for_observed_graphics']=bool(summary['graphics_unique_dxbc']) and not summary['file_status'].get('INPUT_ERROR',0) and not any(summary['object_status'].get(k,0) for k in ('OBJECT_READ_ERROR','OBJECT_PROGRAM_ERROR','PARTIAL','NO_D3D11_SLOT')) and not any(summary['diagnostics'].get(k,0) for k in ('serialized_file','container','name')) and not summary['reference_status'].get('UNRESOLVED',0)
        summary['complete_all_shader_and_compute']=summary['complete_for_observed_graphics'] and not summary['compute_objects']
        samples=[dict(path=x[0],serialized_file=x[1],path_id=x[2],shader=x[3],phase=x[4],message=x[5]) for x in db.execute('SELECT f.path,o.serialized_file,o.path_id,o.name,d.phase,d.message FROM diagnostics d LEFT JOIN files f ON f.id=d.file_id LEFT JOIN objects o ON o.id=d.object_id LIMIT 300')]
        save_json(out/'DiagnosticSamples.json',dict(total=sum(summary['diagnostics'].values()),sample_limit=300,samples=samples))
        save_json(out/'InventoryReport.json',summary);save_json(out/'BinaryCover.json',cover)
        (out/'BinaryCover.txt').write_text(''.join(x['path']+'\n' for x in cover['selected_inputs']),encoding='utf-8')
        db.commit();print(encode({k:v for k,v in summary.items() if k!='shader_names'}),flush=True);return summary
    finally:db.close()

def collect_schemas(root,out,listing=None,additional=()):
    out=new_output(root,out,additional);registry=SchemaRegistry();errors=[];count=0
    for path in paths(root,listing,additional):
        if sniff(path) not in ('UnityFS','SerializedFile'):continue
        count+=1
        try:
            with input_files(path) as (_,files):
                for name,flag,data in files:
                    if not flag&4:continue
                    try:
                        index=SerializedFile(data)
                        if index.embedded_schemas:
                            origin=dict(path=str(path),serialized_file=name,sha256=file_sha(path))
                            for key,node in index.embedded_schemas:registry.add(key,node,origin)
                    except Exception as ex:errors.append(dict(path=str(path),serialized_file=name,error=str(ex)))
        except Exception as ex:errors.append(dict(path=str(path),error=str(ex)))
    registry.save(out/'schemas.json');save_json(out/'SchemaReport.json',dict(inputs=count,schemas=len(registry.rows),conflicting_keys=len(registry.conflicts),errors=errors))
    print(f'{len(registry.rows)} exact embedded schemas, {len(errors)} errors',flush=True)
    return 1 if errors else 0

def compare(a,b,out):
    out=Path(out);require(not out.exists(),'comparison output already exists')
    def snapshot(root):
        db=sqlite3.connect(Path(root)/'inventory.sqlite3')
        try:
            objects=set(db.execute('SELECT f.path,o.serialized_file,o.path_id,o.class_id,o.name FROM objects o JOIN files f ON f.id=o.file_id'))
            payloads=set(db.execute('SELECT f.path,o.serialized_file,o.path_id,o.class_id,e.dxbc_sha256 FROM entries e JOIN objects o ON o.id=e.object_id JOIN files f ON f.id=o.file_id WHERE e.dxbc_sha256 IS NOT NULL'))
            return objects,payloads
        finally:db.close()
    aa,ap=snapshot(a);bb,bp=snapshot(b)
    order=lambda rows:sorted(rows,key=lambda x:tuple('' if v is None else str(v) for v in x))
    result=dict(scope='independent type-tree decode if oracle reader used; shared DXBC program record parser; exact file/object identities',objects_a=len(aa),objects_b=len(bb),object_matches=len(aa&bb),payload_links_a=len(ap),payload_links_b=len(bp),payload_link_matches=len(ap&bp),objects_only_a=order(aa-bb),objects_only_b=order(bb-aa),payload_links_only_a=order(ap-bp),payload_links_only_b=order(bp-ap))
    result['match']=aa==bb and ap==bp;save_json(out,result);return result

def test(root,out,reader,schema_cache,listing,store_dxbc,reference,expect,required_names=(),expected_names_file=None,discover_schemas=False):
    out=new_output(root,out)
    if discover_schemas:
        require(reader=='native' and not schema_cache,'--collect-schemas requires native reader without --schema-cache')
        collect_schemas(root,out/'schemas',listing);schema_cache=out/'schemas/schemas.json'
    inv=inventory(root,out/'inventory',reader,schema_cache,listing,store_dxbc)
    project=out/'scratch-project';(project/'Assets').mkdir(parents=True);(project/'ProjectSettings').mkdir();(project/'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 2022.3.22f1\n',encoding='utf-8')
    db=sqlite3.connect(out/'inventory/inventory.sqlite3');runs=[]
    try:
        files=db.execute('SELECT f.id,f.path,f.sha256 FROM files f WHERE EXISTS (SELECT 1 FROM objects o WHERE o.file_id=f.id AND o.class_id=48) OR (f.status="PARTIAL" AND f.sha256 IS NOT NULL) ORDER BY f.id').fetchall()
        for fid,path,digest in files:
            tag=f'{fid:05d}-{digest[:12]}';base=out/'runs'/tag;base.mkdir(parents=True)
            analysis=base/'analysis';staging=base/'staged'
            cmd=[sys.executable,str(CORE/'shaderreforge.py'),path,'-o',str(analysis),'--reader',reader,'--include-known','--include-postprocessing','--probe-modern-source']
            if schema_cache:cmd+=['--schema-cache',str(Path(schema_cache).resolve())]
            with (base/'analysis.log').open('wb') as log:
                rc=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT).returncode
            row=dict(path=path,sha256=digest,analysis_exit=rc,run=str(base));runs.append(row)
            report=analysis/'report.json'
            if report.is_file():
                a=json.loads(report.read_text(encoding='utf-8'));row['analysis_status']=a.get('status');row['summary']=a.get('summary');row['shader_names']=[s['name'] for s in a.get('shaders',[])]
                if a.get('status') in ('EXTRACTED','PARTIAL'):
                    cmd=[sys.executable,str(CORE/'project_export.py'),str(analysis),str(project),'--stage-export',str(staging),'--experimental-modern','--probe-modern-source','--observed-sparse']
                    with (base/'export.log').open('wb') as log:row['export_exit']=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT).returncode
                    er=staging/digest[:12]/'ExportReport.json'
                    if er.is_file():
                        er_data=json.loads(er.read_text(encoding='utf-8'));row['export_statuses']=er_data['statuses'];row['blockers']=[dict(name=x.get('original'),reason=x.get('reason')) for x in er_data.get('shaders',[]) if x.get('status')=='BLOCKED']
                row['analysis_errors']=a.get('errors',[])[:100];row['analysis_errors_total']=len(a.get('errors',[]))
                # Cross-check identity and hash links from independent inventory run.
                expected=set(db.execute('SELECT o.serialized_file,o.path_id,e.dxbc_sha256 FROM entries e JOIN objects o ON o.id=e.object_id WHERE o.file_id=? AND o.class_id=48 AND e.dxbc_sha256 IS NOT NULL',(fid,)))
                actual=set()
                for sh in a.get('shaders',[]):
                    idx=analysis/sh['folder']/'program_index.json'
                    if idx.is_file():
                        for e in json.loads(idx.read_text(encoding='utf-8')):
                            if e.get('sha256'):actual.add((sh['serialized_file'],sh['path_id'],e['sha256']))
                row['inventory_link_match']=expected==actual;row['inventory_links']=len(expected);row['analysis_links']=len(actual)
                if expected!=actual:row.update(inventory_only=sorted(expected-actual),analysis_only=sorted(actual-expected))
            save_json(out/'TestReport.json',dict(status='IN_PROGRESS',runs=runs))
            print('TEST',tag,'analysis',rc,'export',row.get('export_statuses'),flush=True)
    finally:db.close()
    result=dict(status='OFFLINE_TEST_FINISHED_NOT_RUNTIME_QUALIFIED',runs=runs,inventory=inv,expected_name_count=expect,actual_name_count=len(inv['shader_names']),
                name_count_matches=None if expect is None else expect==len(inv['shader_names']),
                runtimeQualification='NOT_RUN',scratch_project=str(project))
    observed=set(inv['shader_names']);result['missing_required_shaders']=sorted(set(required_names)-observed)
    if expected_names_file:
        text=Path(expected_names_file).read_text(encoding='utf-8-sig');values=json.loads(text) if text.lstrip().startswith('[') else text.splitlines()
        require(isinstance(values,list) and all(isinstance(v,str) for v in values),'expected names must be an array of strings or one name per line')
        expected={v.strip() for v in values if v.strip()};result['expected_names_comparison']=dict(missing=sorted(expected-observed),unexpected=sorted(observed-expected),matches=expected==observed)
    if reference:
        try:
            inventory(root,out/'oracle',reader='oracle',listing=listing,store_dxbc=False)
            result['reference']=compare(out/'inventory',out/'oracle',out/'ReferenceComparison.json')
        except Exception as ex:result['reference_error']=str(ex)
    result['blocked_shaders']=sum(r.get('export_statuses',{}).get('BLOCKED',0) for r in runs)
    result['offline_partial']=not inv['complete_all_shader_and_compute'] or bool(result['blocked_shaders']) or any(r['analysis_exit']!=0 or r.get('export_exit')!=0 or not r.get('inventory_link_match') for r in runs) or result.get('name_count_matches') is False or bool(result.get('reference_error')) or (reference and not result.get('reference',{}).get('match')) or bool(result['missing_required_shaders']) or result.get('expected_names_comparison',{}).get('matches') is False
    save_json(out/'TestReport.json',result)
    return 1 if result['offline_partial'] else 0

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='operation',required=True)
    for op in ('schemas','inventory','test'):
        a=sub.add_parser(op);a.add_argument('input');a.add_argument('output');a.add_argument('--input-list',help='UTF-8 paths, absolute or relative to input root')
        if op in ('schemas','inventory'):a.add_argument('--additional-root',action='append',default=[],help='Additional read-only input tree; repeatable')
        if op!='schemas':
            a.add_argument('--reader',choices=('native','unitypy','oracle') if op=='inventory' else ('native','unitypy'),default='native');a.add_argument('--schema-cache');a.add_argument('--store-dxbc',action='store_true')
        if op=='test':
            a.add_argument('--reference',action='store_true',help='Optional independent UnityPy object decoding');a.add_argument('--expect-shader-names',type=int)
            a.add_argument('--required-shader',action='append',default=[],help='Exact required Shader name; repeat as needed')
            a.add_argument('--required-names-file',help='UTF-8 file with one required Shader name per line')
            a.add_argument('--expected-names-file',help='Exact names, JSON array or UTF-8 one name per line')
            a.add_argument('--collect-schemas',action='store_true',help='Collect exact embedded native type trees first')
    a=sub.add_parser('compare');a.add_argument('first');a.add_argument('second');a.add_argument('output')
    a=p.parse_args(argv)
    try:
        if a.operation=='schemas':return collect_schemas(a.input,a.output,a.input_list,a.additional_root)
        if a.operation=='compare':return 0 if compare(a.first,a.second,a.output)['match'] else 1
        if a.schema_cache and a.reader!='native':p.error('--schema-cache requires native reader')
        if a.operation=='inventory':
            result=inventory(a.input,a.output,a.reader,a.schema_cache,a.input_list,a.store_dxbc,a.additional_root)
            return 0 if result['complete_all_shader_and_compute'] else 1
        required=list(a.required_shader)
        if a.required_names_file:required.extend(x.strip() for x in Path(a.required_names_file).read_text(encoding='utf-8-sig').splitlines() if x.strip())
        return test(a.input,a.output,a.reader,a.schema_cache,a.input_list,a.store_dxbc,a.reference,a.expect_shader_names,required,a.expected_names_file,a.collect_schemas)
    except Exception as ex:print('ERROR:',ex,file=sys.stderr);return 2
if __name__=='__main__':sys.exit(main())
