#!/usr/bin/env python3
"""ShaderReforge. From bytecode to source."""
import argparse, collections, hashlib, json, re, subprocess, sys, tempfile
from pathlib import Path
from queue import SimpleQueue
from concurrent.futures.process import BrokenProcessPool
from parallel_jobs import add_workers, worker_pool
from unity_reader import NameFilteredShader, native_objects, unitypy_objects, SchemaRegistry
from dxbc import analyze
from modern_bindings import qualified_slots
from gpu_extract import extract_compute, save_payload, EXT
from gpu_programs import D3D11_COMPILER_PLATFORM, SegmentBudget, classify, program_blobs, unpack_program
from reconstruct import skeleton, keyword_names
from lift import Unsupported
from lift2 import lift, binary_stage, program_packet, program_result
from native_bridge import _transform
from selection import selection_reason
from shader_selection import selection_closure

VERSION=json.loads((Path(__file__).resolve().parents[1] / 'package.json').read_bytes())['version']
TARGET='Windows/D3D11'
WINDOWS_BUILD_TARGETS={'5','19','StandaloneWindows','StandaloneWindows64'}
def is_windows_target(platform):
    return str(platform).rsplit('.',1)[-1] in WINDOWS_BUILD_TARGETS
def sha(data):return hashlib.sha256(data).hexdigest()
def file_sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()
def as_json(x):
    if isinstance(x,(bytes,bytearray,memoryview)):return {'encoding':'hex','data':bytes(x).hex()}
    if isinstance(x,dict):return {str(k):as_json(v) for k,v in x.items()}
    if isinstance(x,(tuple,list)):return [as_json(v) for v in x]
    if isinstance(x,float) and not __import__('math').isfinite(x):return {'nonfinite':str(x)}
    return x

def write_json(path,x,pretty=True):path.write_text(json.dumps(as_json(x),ensure_ascii=False,indent=2 if pretty else None,allow_nan=False),encoding='utf-8')
def safe(s):return re.sub(r'[^a-zA-Z0-9._-]+','_',str(s)).strip('._')[:70] or 'unnamed'
def shader_folder(file,pid,name):return sha(file.encode())[:8]+'_'+str(pid)+'_'+safe(name)
def modern_parameter_records(shader,raw_entries):
    """Proven parameter references in D3D11 groups; not decoded constant-buffer layouts."""
    raw={i:r for _,i,_,r in raw_entries};code={};refs=set();programs=set()
    for i,r in raw.items():
        try:
            h,b=unpack_program(r);fmt,_,_=classify(b)
            if fmt=='DXBC':code[i]=h['gpu_program_type']
        except Exception:pass
    for sub in shader.get('m_ParsedForm',{}).get('m_SubShaders',[]):
        for pa in sub.get('m_Passes',[]):
            for prog in pa.values():
                if not isinstance(prog,dict):continue
                groups=prog.get('m_PlayerSubPrograms',[]);params=prog.get('m_ParameterBlobIndices',[])
                if not groups or len(groups)!=len(params):continue
                for g,p in zip(groups,params):
                    if not g or len(g)!=len(p):continue
                    if shader.get('platforms')==[4,15,18]:
                        pairs=[(v,i) for v,i in zip(g,p) if v.get('m_GpuProgramType') not in (6,25)]
                        if not pairs:continue
                        g,p=zip(*pairs)
                    if all(isinstance(v,dict) and v.get('m_BlobIndex') in code and code[v['m_BlobIndex']]==v.get('m_GpuProgramType') for v in g):
                        programs.update(v['m_BlobIndex'] for v in g)
                        refs.update(i for i in p if isinstance(i,int) and i in raw)
    return refs-set(code)-programs

def variants(shader,entries):
    out=[];unresolved=[]
    by_program=collections.defaultdict(list)
    for entry in entries:
        by_program[entry['blob_index'],entry.get('gpu_program_type')].append(entry)
    for si,sub in enumerate(shader.get('m_ParsedForm',{}).get('m_SubShaders',[])):
        for pi,pas in enumerate(sub.get('m_Passes',[])):
            names=pas.get('m_NameIndices',[])
            if isinstance(names,dict):names=list(names.items())
            by_index={int(v['second'] if isinstance(v,dict) else v[1]):str(v['first'] if isinstance(v,dict) else v[0]) for v in names}
            for key,prog in pas.items():
                if not isinstance(prog,dict) or 'm_SubPrograms' not in prog:continue
                if prog.get('m_PlayerSubPrograms'):
                    out.append(dict(subshader=si,stage=key,variant=-1,blob_index=None,gpu_program_type=None,keywords_from_pass=[],hardware_tier=None,candidates=[],binding_status='UNRESOLVED',bindings={},reason='PlayerSubPrograms parameter-blob mapping not implemented',**{'pass':pi}))
                for vi,sp in enumerate(prog['m_SubPrograms']):
                    bi=sp.get('m_BlobIndex');typ=sp.get('m_GpuProgramType');candidates=by_program.get((bi,typ),[])
                    kw=keyword_names(pas,sp)
                    item={'subshader':si,'pass':pi,'stage':key,'variant':vi,'blob_index':bi,'gpu_program_type':typ,'keywords_from_pass':kw,'hardware_tier':sp.get('m_ShaderHardwareTier'),'candidates':[{'platform':e['platform'],'sha256':e.get('sha256'),'format':e['format']} for e in candidates], 'binding_status':'MATCHED' if len(candidates)==1 else 'AMBIGUOUS' if candidates else 'UNRESOLVED'}
                    item['bindings']={}
                    for group in ('m_TextureParams','m_ConstantBufferBindings','m_ConstantBuffers','m_VectorParams','m_MatrixParams','m_BufferParams','m_UAVParams','m_Samplers'):
                        if sp.get(group):
                            def named(x):
                                if isinstance(x,dict):
                                    d={k:named(v) for k,v in x.items()}
                                    if 'm_NameIndex' in x:d['resolved_name']=by_index.get(x['m_NameIndex'])
                                    return d
                                if isinstance(x,list):return [named(v) for v in x]
                                return x
                            item['bindings'][group]=named(sp[group])
                    # No heuristic substitution between shaders or across graphics APIs.
                    out.append(item)
    return out

def decompile_external(executable,source,out,timeout):
    # 3Dmigoto-compatible cmd_Decompiler.exe -D writes a sibling .hlsl file.
    with tempfile.TemporaryDirectory(prefix='facs-dxbc-') as td:
        target=Path(td)/'program.bin';target.write_bytes(source.read_bytes())
        proc=subprocess.run([str(executable),'-D',str(target)],cwd=td,capture_output=True,timeout=timeout,check=False)
        candidates=list(Path(td).glob('*.hlsl'))
        log=out.with_suffix('.log');log.write_bytes(proc.stdout+b'\n'+proc.stderr)
        if proc.returncode!=0 or len(candidates)!=1 or not candidates[0].stat().st_size:raise ValueError(f'backend exit={proc.returncode}; HLSL files={len(candidates)}')
        out.write_bytes(candidates[0].read_bytes())

def compile_candidate(fxc, path, profile, timeout):
    """Standalone stage compile and signature comparison, not visual equivalence."""
    with tempfile.TemporaryDirectory(prefix='facs-fxc-') as td:
        obj=Path(td)/'compiled.dxbc'
        proc=subprocess.run([str(fxc),'/nologo','/T',profile,'/E','main','/Fo',str(obj),str(path)],capture_output=True,timeout=timeout,check=False)
        path.with_suffix('.fxc.log').write_bytes(proc.stdout+b'\n'+proc.stderr)
        retry=False
        if (proc.returncode or not obj.is_file()) and b'X8000' in (proc.stdout+proc.stderr).upper():
            retry=True
            obj.unlink(missing_ok=True)
            proc=subprocess.run([str(fxc),'/nologo','/Od','/T',profile,'/E','main','/Fo',str(obj),str(path)],capture_output=True,timeout=timeout,check=False)
            path.with_suffix('.fxc-retry.log').write_bytes(proc.stdout+b'\n'+proc.stderr)
        if proc.returncode or not obj.is_file():return {'status':'COMPILE_FAILED','exit_code':proc.returncode,'retry_without_optimization':retry}
        binary=obj.read_bytes();ir=analyze(binary);orig=analyze(path.with_name(path.name.split('.')[0]+'.dxbc').read_bytes())
        def signature_map(ir):
            return {('OSGN' if k=='OSG5' else k):sorted((s['semantic'].upper(),s['index'],s['component_type'],s['mask'],s.get('stream',0)) for s in v) for k,v in ir['signatures'].items()}
        compiled_path=path.with_suffix('.recompiled.dxbc');compiled_path.write_bytes(binary)
        return {'status':'COMPILED','retry_without_optimization':retry,'profile':ir.get('profile'),'signature_match':signature_map(ir)==signature_map(orig),'byte_identical':sha(binary)==sha(path.with_name(path.name.split('.')[0]+'.dxbc').read_bytes()),'compiled_file':compiled_path.name}

def _decode_program(path,data,save_ir,packet=None):
    # The coordinator reserves each digest once before any other task can use it.
    path.write_bytes(data)
    info={}
    try:
        if packet is not None:
            ir = program_result(packet)
        else:
            ir = analyze(data, binary_stage=binary_stage) if _transform and not save_ir else analyze(data)
        info.update(profile=ir.get('profile'),instruction_count=ir['instruction_count'],
                    opcode_histogram=ir['opcode_histogram'],ir_status='PARSED')
        if save_ir:write_json(path.with_suffix('.ir.json'),ir,pretty=False)
        try:
            candidate = ir["hlsl"] if "hlsl" in ir else lift(ir)
            hlsl=path.with_suffix('.native.hlsl')
            hlsl.write_text(candidate,encoding='utf-8')
            info.update(hlsl_status='NATIVE_CANDIDATE_UNVALIDATED',hlsl_file='programs/'+hlsl.name)
        except Unsupported as ex:
            info.update(hlsl_status='NATIVE_UNSUPPORTED',native_reason=str(ex))
    except Exception as ex:
        info.update(ir_status='ERROR',ir_error=str(ex))
    return info


def run(args):
    import pipeline_bridge
    if pipeline_bridge.enabled():
        return pipeline_bridge.analyze_bundle(args, VERSION)
    # External backends use an ordered attempt limit and their own subprocesses.
    workers=1 if args.decompiler or args.fxc else getattr(args,'workers',1)
    with worker_pool(workers) as pool:
        return _run(args,pool,workers)


class _ProgramFailure(RuntimeError):
    """A reserved digest has no result. Do not publish a partial entry."""


def _run(args,pool,workers):
    pending = {}
    completed = SimpleQueue()

    def collect_one():
        # A long stage must not stall dispatch of unrelated short stages.
        # Updating the original record keeps by_hash in discovery order.
        job = completed.get()
        target = pending.pop(job)
        try:
            target.update(job.result())
        except Exception as exc:
            raise _ProgramFailure(f"Failed to write {target['file']}: {exc}") from exc

    src=Path(args.bundle).resolve();out=Path(args.output).resolve()
    if not src.is_file():raise ValueError('input file not found')
    if out.exists() and (not out.is_dir() or any(out.iterdir())):raise ValueError('choose a new or empty output directory (no overwrite)')
    out.mkdir(parents=True,exist_ok=True);programdir=out/'programs';programdir.mkdir();shdir=out/'shaders';shdir.mkdir();mats=out/'materials';mats.mkdir()
    report={'version':VERSION,'input':src.name,'input_sha256':file_sha(src),'reader':args.reader,'target':TARGET,'status':'IN_PROGRESS','shaders':[],'excluded_shaders':[],'materials':[],'errors':[],'selection':{'include_known':args.include_known,'include_postprocessing':args.include_postprocessing,'names':args.shader_name},'unique_programs':{},'decompiler_backend':str(Path(args.decompiler).name) if args.decompiler else None}
    report.update(compute_shaders=[],gpu_programs=[])
    write_json(out/'report.json',report)
    schemas=SchemaRegistry.load(args.schema_cache) if getattr(args,'schema_cache',None) else None
    reader=(lambda path:native_objects(path,schemas=schemas)) if args.reader=='native' and schemas is not None else native_objects if args.reader=='native' else unitypy_objects
    chosen={tuple(pair) for pair in getattr(args,"shader_object",[])}
    explicit=bool(chosen or args.shader_name)
    if explicit:
        report['shader_catalog'],included=selection_closure(reader(src),chosen,lambda name:name in args.shader_name,shader_folder)
    if getattr(args,'probe_modern_source',False):report['source_probe']={'build':VERSION,'policy':'2022.3 patch-family structural checks only','runtimeQualification':'NOT_RUN'}
    if schemas is not None:report['schema_cache']={'sha256':file_sha(Path(args.schema_cache)),'exact_type_hash_only':True,'schema_count':len(schemas.rows)}
    located=set()
    by_hash={};shader_count=material_count=discovered_shaders=0;decomp_attempts=0
    # Explicit selections (including dependency closure) retain full reads.
    objects=(native_objects(src,include_compute=True,shader_filter=lambda name:selection_reason(name,args.include_known,args.include_postprocessing),schemas=schemas)
             if args.reader=='native' and not explicit and not (args.include_known and args.include_postprocessing)
             else native_objects(src,schemas=schemas,include_compute=True) if args.reader=='native' else unitypy_objects(src,include_compute=True))
    for filename,pid,cl,unity,platform,obj,error in objects:
        loc={'serialized_file':filename,'path_id':str(pid),'unity_version':unity,'build_target':platform}
        if cl in (48,72) and (filename,str(pid)) in chosen:located.add((filename,str(pid)))
        if error:report['errors'].append(dict(loc,error=error,class_id=cl));continue
        if isinstance(obj,NameFilteredShader):
            discovered_shaders+=1
            report['excluded_shaders'].append(dict(loc,name=obj.name,reason=obj.reason,name_only=True))
            print('SKIP '+obj.reason+': '+obj.name,flush=True);continue
        ident=sha(filename.encode())[:8]+'_'+str(pid)
        if cl==72:
            if explicit and (filename,str(pid)) not in chosen and obj.get('m_Name') not in args.shader_name:continue
            folder=out/'compute'/ident
            folder.mkdir(parents=True)
            record=dict(loc,name=obj.get('m_Name',''),folder=folder.relative_to(out).as_posix(),programs=[])
            report['compute_shaders'].append(record)
            try:
                rows=extract_compute(obj,folder,out,unity=='2022.3.22f1' and is_windows_target(platform))
                record['programs']=rows
                if not rows or any(r['status']=='ERROR' for r in rows):
                    report['errors'].append(dict(loc,class_id=72,error='Incomplete ComputeShader payloads'))
                # Preserve variant mappings and bindings without duplicating code in JSON.
                for group in obj.get('variants',[]):
                    for kernel in group.get('kernels',[]):
                        for v in kernel.get('uniqueVariants',[]):v.pop('code',None)
                write_json(folder/'metadata.json',obj)
                write_json(folder/'program_index.json',rows)
            except (TypeError,KeyError,AttributeError,ValueError) as ex:
                report['errors'].append(dict(loc,class_id=72,error=str(ex)))
            continue
        if cl==21:
            material_count+=1;path=mats/(ident+'.json');write_json(path,obj)
            report['materials'].append(dict(loc,name=obj.get('m_Name',''),shader_ref=obj.get('m_Shader'),file=path.relative_to(out).as_posix()));continue
        discovered_shaders+=1;name=obj.get('m_ParsedForm',{}).get('m_Name') or obj.get('m_Name') or 'Unnamed'
        if explicit and (filename,str(pid)) not in included:continue
        reason=None if explicit else selection_reason(name,args.include_known,args.include_postprocessing,args.shader_name)
        if reason:
            report['excluded_shaders'].append(dict(loc,name=name,reason=reason));print('SKIP '+reason+': '+name,flush=True);continue
        shader_count+=1;folder=shdir/shader_folder(filename,pid,name);folder.mkdir()
        entries=[];errors=[]
        md={k:v for k,v in obj.items() if k!='compressedBlob'};write_json(folder/'metadata.json',md)
        slots=();modern=False
        try:
            platforms=obj.get('platforms',[])
            slots=(D3D11_COMPILER_PLATFORM,) if D3D11_COMPILER_PLATFORM in platforms else tuple(platforms)
            # Supplemental slots never participate in D3D11 blob-index matching.
            extra_budget=SegmentBudget()
            for other in dict.fromkeys(p for p in platforms if p not in slots):
                try:
                    for p,i,seg,raw in program_blobs(obj,unity,(other,),budget=extra_budget):
                        rec=dict(loc,shader=name,platform=p,blob_index=i,segment=seg)
                        report['gpu_programs'].append(rec)
                        try:
                            header,code=unpack_program(raw)
                            fmt,data,_=classify(code,header['gpu_program_type'])
                            rec.update(header)
                            rec.update(save_payload(out,data,fmt) if fmt in EXT else save_payload(out,raw,'RAW_ENTRY'))
                        except ValueError:
                            rec.update(save_payload(out,raw,'RAW_ENTRY'))
                except (ValueError,TypeError,AttributeError) as ex:
                    report['errors'].append(dict(loc,shader=name,platform=other,error=str(ex)))
            budget=SegmentBudget()
            def read_programs():
                for slot in slots:
                    try:
                        yield from program_blobs(obj,unity,(slot,),budget=budget)
                    except (ValueError,TypeError,AttributeError) as ex:
                        errors.append({'platform':slot,'error':str(ex)})
            modern=any(isinstance(prog,dict) and prog.get('m_PlayerSubPrograms') for sub in obj.get('m_ParsedForm',{}).get('m_SubShaders',[]) for pa in sub.get('m_Passes',[]) for prog in pa.values())
            raw_entries=read_programs()
            params=set()
            if modern and slots==(D3D11_COMPILER_PLATFORM,):
                raw_entries=list(raw_entries)
                params=modern_parameter_records(obj,raw_entries)
            for p,i,seg,raw in raw_entries:
                entry={'platform':p,'blob_index':i,'segment':seg,'entry_sha256':sha(raw),'entry_bytes':len(raw)}
                if i in params:
                    param_path=folder/('parameter_%d.bin'%i);param_path.write_bytes(raw)
                    entry.update(format='PARAMETERS_UNDECODED',file=param_path.relative_to(out).as_posix());entries.append(entry);continue
                try:
                    header,code=unpack_program(raw);entry.update(header);fmt,data,prefix=classify(code,header['gpu_program_type']);entry['format']=fmt;entry['payload_offset']=prefix
                    if data and fmt=='DXBC':
                        digest=sha(data);entry['sha256']=digest
                        if digest not in by_hash:
                            path=programdir/(digest+'.dxbc')
                            info={'format':fmt,'bytes':len(data),'file':path.relative_to(out).as_posix(),'hlsl_status':'NOT_REQUESTED'}
                            if pool is not None:
                                if len(pending)>=workers*2:
                                    collect_one()
                                if not args.ir and getattr(pool, 'native_programs', False):
                                    job = pool.submit(_decode_program, path, data, False,
                                                      packet=program_packet(data))
                                else:
                                    job = pool.submit(_decode_program, path, data, args.ir)
                                pending[job] = info
                                job.add_done_callback(completed.put)
                            else:
                                info.update(_decode_program(path,data,args.ir))
                            by_hash[digest]=info
                            if fmt=='DXBC' and args.decompiler and (args.external_all or info['hlsl_status']!='NATIVE_CANDIDATE_UNVALIDATED'):
                                if args.max_decompile is not None and decomp_attempts>=args.max_decompile:info['hlsl_status']='SKIPPED_LIMIT'
                                else:
                                    decomp_attempts+=1
                                    try:decompile_external(Path(args.decompiler).resolve(),path,path.with_suffix('.external.hlsl'),args.timeout);info['hlsl_status']='EXTERNAL_CANDIDATE_UNVALIDATED';info['external_file']=path.with_suffix('.external.hlsl').relative_to(out).as_posix()
                                    except Exception as ex:info['hlsl_status']='BACKEND_ERROR';info['hlsl_error']=str(ex)
                            if fmt=='DXBC' and args.fxc and info.get('profile'):
                                candidate=info.get('external_file') or info.get('hlsl_file')
                                if candidate:
                                    try:info['validation']=compile_candidate(Path(args.fxc).resolve(),out/candidate,info['profile'],args.timeout)
                                    except Exception as ex:info['validation']={'status':'ERROR','error':str(ex)}
                        entry['file']=by_hash[digest]['file']
                    elif data and fmt in EXT:
                        stored=save_payload(out,data,fmt)
                        report['gpu_programs'].append(dict(loc,shader=name,platform=p,blob_index=i,segment=seg,**stored))
                        entry.update(file=stored['file'],payload_sha256=stored['sha256'])
                    elif data:
                        entry['unsupported_payload_sha256']=sha(data)
                        errors.append({'blob_index':i,'platform':p,'error':f'Unsupported payload format {fmt} in compiler slot {p}'})
                except (BrokenProcessPool, _ProgramFailure):raise
                except Exception as ex:
                    entry['format']='ERROR';entry['error']=str(ex);errors.append({'blob_index':i,'platform':p,'error':str(ex)})
                entries.append(entry)
        except (BrokenProcessPool, _ProgramFailure):raise
        except Exception as ex:errors.append({'error':str(ex)})
        # Modern binding validation reads the DXBC files produced above.
        while pending:
            collect_one()
        vv=variants(obj,entries)
        probe_source=getattr(args,'probe_modern_source',False)
        if modern and (unity=='2022.3.22f1' or probe_source) and is_windows_target(platform) and qualified_slots(obj.get('platforms'),unity):
            from modern_bindings import build as build_modern
            try:
                vv=build_modern(obj,entries,out,unity,platform,probe_source=probe_source)
                for v in vv:
                    if v['binding_status']!='MATCHED':
                        errors.append(dict(stage=v['stage'],blob_index=v['blob_index'],parameter_blob_index=v['parameter_blob_index'],error=v.get('reason','unresolved modern reference')))
                decoded={v['parameter_blob_index'] for v in vv if v.get('modern_qualification')}
                for e in entries:
                    if e['format']=='PARAMETERS_UNDECODED' and e['blob_index'] in decoded:e['format']='PARAMETERS_DECODED'
            except (ValueError,TypeError,KeyError,IndexError,OSError) as ex:
                errors.append({'error':'modern binding qualification: '+str(ex)})
        if modern and unity!='2022.3.22f1' and not probe_source:
            errors.append({'error':'modern source version '+str(unity)+' not qualified; run offline --probe-modern-source'})
        if probe_source and modern and not (is_windows_target(platform) and obj.get('platforms')==[4]):
            errors.append({'error':'modern source probe: unsupported source platform or compiler slot layout'})
        write_json(folder/'program_index.json',entries);write_json(folder/'variants.json',vv);(folder/'reconstructed.shaderlab.txt').write_text(skeleton(obj,vv),encoding='utf-8')
        summary=dict(loc,name=name,excluded_compiler_platforms=[int(p) for p in obj.get('platforms',[]) if int(p) not in slots],folder=folder.relative_to(out).as_posix(),programs=len(entries),formats=dict(collections.Counter(e['format'] for e in entries)),variant_count=len(vv),binding_status=dict(collections.Counter(x['binding_status'] for x in vv)),errors=errors)
        hashes={e['sha256'] for e in entries if 'sha256' in e}
        summary['unique_dxbc']=len(hashes)
        summary['candidate_status']=dict(collections.Counter(by_hash[h]['hlsl_status'] for h in hashes))
        summary['all_dxbc_have_candidates']=bool(hashes) and not errors and all(e['format'] in ('DXBC','PARAMETERS_DECODED') for e in entries) and all(v['binding_status']=='MATCHED' for v in vv) and all(by_hash[h]['hlsl_status'] in ('NATIVE_CANDIDATE_UNVALIDATED','EXTERNAL_CANDIDATE_UNVALIDATED') for h in hashes)
        report['shaders'].append(summary);report['errors'].extend(dict(loc,shader=name,**err) for err in errors)
        print(f'{shader_count:3d} {name}: {len(entries)} program entries, {len(errors)} errors',flush=True)
    for filename,pid in sorted(chosen-located):
        report['errors'].append(dict(serialized_file=filename,path_id=pid,error='Selected shader object was not found'))
    report['unique_programs']=by_hash;report['summary']={'discovered_shaders':discovered_shaders,'excluded_shaders':len(report['excluded_shaders']),'shaders':shader_count,'shaders_all_dxbc_have_candidates':sum(x['all_dxbc_have_candidates'] for x in report['shaders']),'materials':material_count,'program_entries':sum(x['programs'] for x in report['shaders']),'unique_payloads':len(by_hash),'unique_formats':dict(collections.Counter(x['format'] for x in by_hash.values())),'entry_formats':dict(sum((collections.Counter(x['formats']) for x in report['shaders']),collections.Counter())),'variant_bindings':dict(sum((collections.Counter(x['binding_status']) for x in report['shaders']),collections.Counter())),'ir_status':dict(collections.Counter(x.get('ir_status','N/A') for x in by_hash.values())),'hlsl_status':dict(collections.Counter(x['hlsl_status'] for x in by_hash.values())),'errors':len(report['errors'])}
    kernels=[r for c in report['compute_shaders'] for r in c['programs']]
    report['summary'].update(compute_shaders=len(report['compute_shaders']),compute_programs=len(kernels),
        compute_candidates=sum('candidate' in r for r in kernels),
        gpu_formats=dict(collections.Counter(r['format'] for r in report['gpu_programs']+kernels if r.get('format') in EXT)))
    report['status']='PARTIAL' if report['errors'] or any(x.get('binding_status',{}).get('UNRESOLVED',0) or x.get('binding_status',{}).get('AMBIGUOUS',0) for x in report['shaders']) or any(p.get('ir_status')=='ERROR' or p['hlsl_status']=='BACKEND_ERROR' for p in by_hash.values()) else 'EXTRACTED'
    write_json(out/'report.json',report);print(json.dumps(report['summary'],ensure_ascii=False,indent=2),flush=True);return 1 if report['status']=='PARTIAL' else 0

def main(argv=None):
    p=argparse.ArgumentParser(prog='shaderreforge',description=__doc__)
    add_workers(p)
    p.add_argument('--version',action='version',version=f'ShaderReforge {VERSION}')
    p.add_argument('bundle')
    p.add_argument('-o','--output',required=True)
    p.add_argument('--reader',choices=('native','unitypy'),default='native')
    p.add_argument('--schema-cache',type=Path,help='Exact native type-tree registry from original embedded schemas')
    p.add_argument('--probe-modern-source',action='store_true',help='Test 2022.3 patch-family schema offline; no source-version runtime qualification')
    p.add_argument('--ir',action='store_true',help='write complete token IR (can be large)')
    p.add_argument('--decompiler',help='absolute path to trusted 3Dmigoto-compatible cmd_Decompiler.exe')
    p.add_argument('--fxc',help='optional path to trusted Windows SDK fxc.exe for standalone stage compilation')
    p.add_argument('--external-all',action='store_true',help='run external backend also on native candidates')
    p.add_argument('--max-decompile',type=int,default=None,help='limit number of unique DXBC candidates')
    p.add_argument('--timeout',type=int,default=60)
    p.add_argument('--include-known',action='store_true',help='also process shaders with known built-in names')
    p.add_argument('--include-postprocessing',action='store_true',help='also process Hidden/PostProcessing namespace')
    p.add_argument('--shader-name',action='append',default=[],help='exact shader name; repeat to select multiple; overrides automatic filtering')
    p.add_argument('--shader-object',action='append',nargs=2,metavar=('SERIALIZED_FILE','PATH_ID'),default=[],help='select an exact serialized shader object; repeat to select multiple')
    p.add_argument('--selection-file',type=Path,help='JSON object with a shaders list of serialized file names and path IDs')
    p.add_argument('--export-project',help='Unity project root: generate desktop ShaderLab candidates in Assets after analysis')
    p.add_argument('--observed-sparse',action='store_true',help='Opt in to partial sparse-domain ShaderLab candidates')
    p.add_argument('--modern',action='store_true',help='Include 2022.3.22f1 Win64 D3D11 PlayerSubPrograms in the project export')
    p.add_argument('--legacy-export',action='store_true',help='Use Assets/FACSRecoveredShaders and FACS/Recovered shader names')
    a=p.parse_args(argv)
    if a.schema_cache and a.reader!='native':p.error('--schema-cache requires native reader')
    if a.probe_modern_source and any(x.lower() in ('assets','packages') for x in Path(a.output).resolve().parts):p.error('source probe output must be outside Unity Assets and Packages')
    if a.probe_modern_source and a.export_project:p.error('source probe must stay outside the Unity project; use project_export.py --stage-export --experimental-modern --probe-modern-source')
    if a.modern and (a.legacy_export or not a.export_project):p.error('--modern requires --export-project without --legacy-export')
    if a.max_decompile is not None and a.max_decompile<0:p.error('negative limit')
    if a.decompiler and not Path(a.decompiler).is_file():p.error('decompiler executable missing')
    if a.fxc and not Path(a.fxc).is_file():p.error('FXC executable missing')
    try:
        if a.selection_file:
            if a.selection_file.stat().st_size>8*1024**2:raise ValueError('Selection file exceeds 8 MiB')
            rows=json.loads(a.selection_file.read_text(encoding='utf-8'))['shaders']
            if not isinstance(rows,list) or not rows:raise ValueError('Selection file has no shaders')
            a.shader_object.extend((row['file'],row['id']) for row in rows
                                   if isinstance(row['file'],str) and isinstance(row['id'],str))
            if not a.shader_object:raise ValueError('Selection file has no valid shader objects')
        rc=run(a)
        if a.export_project and any((Path(a.output)/'shaders').iterdir()):
            from project_export import export_report
            export_report(a.output,a.export_project,a.observed_sparse,compatibility=a.legacy_export,modern=a.modern,workers=a.workers)
        return rc
    except Exception as ex:print('ERROR: '+str(ex),file=sys.stderr);return 2
if __name__=='__main__':sys.exit(main())
