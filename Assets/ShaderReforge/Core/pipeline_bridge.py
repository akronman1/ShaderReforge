"""Synchronous adapters for the modules used by the Rust pipeline."""
from functools import lru_cache
import ctypes as c
import json
import math
import os
from pathlib import Path
import struct
import subprocess
from unity_reader import _NATIVE

_reply = c.CFUNCTYPE(None, c.c_void_p, c.c_char_p, c.c_size_t)
_host = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_size_t, c.c_void_p, _reply)
_send = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_size_t)
_pipeline = getattr(_NATIVE, 'sr_pipeline_v1', None)
if _pipeline:
    _pipeline.argtypes = [c.c_uint32, c.c_char_p, c.c_size_t, _host, _send]
    _pipeline.restype = c.c_int


def enabled():
    return bool(_pipeline) and os.getenv('SHADERREFORGE_PARALLEL','auto').lower() in ('rust','auto')


def plain(x):
    if isinstance(x, (bytes, bytearray, memoryview)):
        return {'encoding':'hex', 'data':bytes(x).hex()}
    if isinstance(x, dict):
        return {str(k):plain(v) for k,v in x.items()}
    if isinstance(x, (tuple,list)):
        return [plain(v) for v in x]
    if isinstance(x,float) and not math.isfinite(x):
        return {'nonfinite':str(x)}
    return x


def encode(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


def invoke(op, options, adapter):
    # A callback cannot raise across the C ABI. Preserve interruptions for
    # delivery on the caller thread after all Rayon jobs have joined.
    interrupts, result = [], []

    @_host
    def dispatch(ptr,n,context,reply):
        try:
            if interrupts:
                return 0
            name, args = json.loads(c.string_at(ptr,n))
            if name == 'progress':
                print(args,flush=True)
                payload = b'null'
            else:
                value = adapter(name,args)
                payload = value if isinstance(value,bytes) else encode(value)
            reply(context,payload,len(payload))
            return 1
        except BaseException as ex:
            if not isinstance(ex,Exception):
                interrupts.append(ex)
            error = str(ex).encode('utf-8','replace')
            reply(context,error,len(error))
            return 0

    @_send
    def accept(ptr,n):
        try:
            result.append(c.string_at(ptr,n))
            return 1
        except BaseException as ex:
            interrupts.append(ex)
            return 0

    data = encode(options)
    status = _pipeline(op,data,len(data),dispatch,accept)
    if interrupts:
        raise interrupts[0]
    if not result:
        raise RuntimeError('No reply from Rust pipeline')
    answer = json.loads(result[0])
    if status != 1:
        raise ValueError(answer)
    return answer


class Analysis:
    def __init__(self,args):
        self.args = args
        self.src = Path(args.bundle).resolve()
        self.out = Path(args.output).resolve()
        self.objects = None

    def __call__(self,op,a):
        from unity_reader import SchemaRegistry, native_objects, unitypy_objects, NameFilteredShader
        from selection import selection_reason
        from gpu_programs import program_blobs, unpack_program, classify, SegmentBudget
        from dxbc import analyze
        if op == 'open':
            self.schemas = SchemaRegistry.load(a) if a else None
            return len(self.schemas.rows) if self.schemas else 0
        if op == 'reader':
            if self.objects:
                self.objects.close()
            if self.args.reader == 'native':
                self.objects = native_objects(self.src, schemas=self.schemas,
                    include_compute=a['compute'], shader_filter=(
                     lambda n:selection_reason(n,self.args.include_known,self.args.include_postprocessing)
                     ) if a['filter'] else None)
            else:
                self.objects = unitypy_objects(self.src,include_compute=a['compute'])
            return None
        if op == 'next':
            self.obj = None
            row = next(self.objects,None)
            if row is None:
                return None
            file,pid,cl,unity,platform,obj,error = row
            self.obj = obj
            loc = dict(serialized_file=file,path_id=str(pid),unity_version=unity,build_target=platform)
            if error:
                return [loc,cl,error,None,None]
            if isinstance(obj,NameFilteredShader):
                return [loc,cl,None,obj.name,obj.reason]
            name = obj.get('m_ParsedForm',{}).get('m_Name') or obj.get('m_Name','')
            return [loc,cl,None,name,None]
        if op == 'metadata':
            if a == 'compute':
                for group in self.obj.get('variants',[]):
                    for kernel in group.get('kernels',[]):
                        for item in kernel.get('uniqueVariants',[]):
                            item.pop('code',None)
            return plain({k:v for k,v in self.obj.items() if k!='compressedBlob'})
        if op == 'selection':
            return selection_reason(a,self.args.include_known,self.args.include_postprocessing,self.args.shader_name)
        if op == 'compute':
            from gpu_extract import extract_compute
            return extract_compute(self.obj,self.out/a[0],self.out,a[1])
        if op == 'segments':
            self.budget = SegmentBudget()
            return None
        if op == 'slot':
            self.records = iter(program_blobs(self.obj,a[0],(a[1],),budget=self.budget))
            return None
        if op == 'record':
            item = next(self.records,None)
            if item is None:
                return b''
            slot,index,seg,raw = item
            self.last_record = raw
            return struct.pack('<III',slot,index,seg)+raw
        if op == 'fallback_record':
            raw = self.last_record if a is None else bytes.fromhex(a)
            header,code = unpack_program(raw)
            fmt,data,prefix = classify(code,header['gpu_program_type'])
            return [header,fmt,prefix,len(data)]
        if op == 'modern':
            from modern_bindings import build
            return plain(build(self.obj,a['entries'],self.out,a['unity'],a['platform'],probe_source=a['probe']))
        if op == 'skeleton':
            from reconstruct import skeleton
            return skeleton(self.obj,a).encode()
        if op == 'ir':
            from lift2 import lift
            from lift import Unsupported
            ir = analyze(Path(a).read_bytes())
            try:
                source = lift(ir)
                return [ir,source,None]
            except Unsupported as ex:
                return [ir,None,str(ex)]
        if op == 'inspect':
            return analyze(Path(a).read_bytes())
        if op == 'external':
            # Only the two explicitly supplied tools can be invoked.
            exe = self.args.fxc if a['fxc'] else self.args.decompiler
            proc = subprocess.run([str(Path(exe).resolve()),*a['args']],cwd=a['cwd'],
                timeout=self.args.timeout,capture_output=True,check=False)
            Path(a['log']).write_bytes(proc.stdout+b'\n'+proc.stderr)
            return [proc.returncode,b'X8000' in proc.stdout+proc.stderr]
        raise ValueError('Unknown analysis operation '+op)


def analyze_bundle(args,version):
    from dxbc import OPCODES
    from gpu_extract import EXT
    reader = Analysis(args)
    options = {k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()}
    options.update(bundle=str(reader.src),output=str(reader.out),version=version,
                   opcodes=OPCODES,extensions=EXT,progress=bool(os.getenv('SR_PROGRESS')))
    if options.get('schema_cache'):
        options['schema_cache'] = str(Path(args.schema_cache).resolve())
    try:
        return invoke(1,options,reader)
    finally:
        if reader.objects:
            reader.objects.close()



def _verified_ir(path,sha):
    from dxbc import analyze
    import hashlib
    blob=Path(path).read_bytes()
    if hashlib.sha256(blob).hexdigest()!=sha:
        raise ValueError('empty stage DXBC hash mismatch')
    return analyze(blob)


class Export:
    def __init__(self,options):
        self.root=Path(options['root'])
        self.project=Path(options['project'])
        self.sparse=options['sparse']
        self.ir=lru_cache(maxsize=128)(_verified_ir)
        self.probe=options['probe']
        self.compatibility=options['compatibility']
        self.contexts={}
        self.pending={}

    def __call__(self,op,a):
        from export_store import plain_path,published_shaders,shader_declarations,check_shader_names
        from dependency_graph import recovered_names,DependencyGraph,ENGINE_TARGETS
        from reconstruct import quote,prop,tags,state,skeleton,repair_variant_keywords
        from variant_export import inspect_domain
        from modern_bindings import build
        if op=='inventory':
            from sampler_calibration import installed_calibration,SOURCE_VERSION
            from compiler_compatibility import EXPLICIT_GS_INIT_SHA256,QUALIFIED_FP64_SHA256
            self.calibration=installed_calibration() if any(s.get('unity_version')==SOURCE_VERSION for s in a['shaders']) else None
            target=Path(a['target'])
            plain_path(target.parent)
            plain_path(target)
            existing=published_shaders(target,a['input_sha256']) if not a['stage'] else {}
            folders={}
            ids=set()
            for s in a['shaders']:
                k=s['folder']
                path=(self.root/k).resolve()
                if path==self.root or not path.is_relative_to(self.root):
                    raise ValueError('shader folder escapes the saved analysis')
                identity=path.relative_to(self.root).as_posix().casefold()
                if identity in ids:
                    raise ValueError('duplicate shader identifier: '+k)
                ids.add(identity)
                folder=Path(k).name.rstrip(' .').casefold()
                if not folder or folder in folders:
                    raise ValueError('duplicate shader export folder: '+k)
                folders[folder]=k
            names=recovered_names(a['namespace'],a['catalog'])
            return dict(engines=sorted(ENGINE_TARGETS),names=names,existing={folders[k]:[row,str(file)] for k,(row,file) in existing.items() if k in folders},
                explicit=sorted(EXPLICIT_GS_INIT_SHA256),fp64=QUALIFIED_FP64_SHA256)
        if op=='check_names':
            check_shader_names(self.project/'Assets',[quote(n)[1:-1] for n in a])
            return None
        if op=='existing':
            name,passes=shader_declarations(Path(a),passes=True)
            return [name,sorted(passes)]
        if op=='builtin':
            ref,kind,qualified=a
            graph=DependencyGraph('',[],None,names={})
            graph.resolve('',ref,kind,None,modern=qualified,engine=qualified and self.sparse)
            return graph.edges[''][-1]
        if op=='modern':
            folder,unity,target=a
            base=self.root/folder
            md=json.loads((base/'metadata.json').read_bytes())
            return build(md,json.loads((base/'program_index.json').read_bytes()),self.root,unity,target,probe_source=self.probe)
        if op=='repair':
            return repair_variant_keywords(a[0],a[1])
        if op=='metadata':
            md,rows,domains=a
            return [skeleton(md,rows),inspect_domain(md['m_ParsedForm'],rows) if domains else None]
        if op=='inspect':
            from dxbc import analyze
            return analyze(Path(a).read_bytes())
        if op=='property':
            return prop(a[0],modern=a[1])
        if op=='tags':
            return tags(a)
        if op=='state':
            return [x for x in state(a) if not x.startswith('//')]
        return self.stage(op,a)

    def stage(self,op,a):
        import variant_export as ve
        if op=='release':
            self.contexts.pop(a,None)
            self.pending.pop(a,None)
            return
        if op=='prepare':
            key,parsed,vv,modern=a
            self.contexts[key]=(parsed,vv)
            return
        if op=='factor':
            import native_bridge
            return native_bridge.factor_sections(*a)
        if op=='lift':
            from lift2 import lift
            from dxbc import analyze
            return lift(analyze(Path(a[0]).read_bytes()),explicit_gs_init=a[1],research_fp64=a[2])
        if op=='lower':
            from switch_lowering import lower_terminal_switches
            return lower_terminal_switches(a)
        if op=='inline':
            from sampler_research import inline_bindings
            from sampler_calibration import SOURCE_VERSION
            path,key,states,bindings,version,modern=a
            calibration=self.calibration if version==SOURCE_VERSION else None
            slots=inline_bindings(Path(path),key,states,bindings,calibration=calibration,modern=modern)
            return dict(slots=slots,calibration=self.calibration and self.calibration['inputSha256'])
        if op=='operands':
            from dxbc import analyze
            from lift2 import operand,swizzle
            def decode(o):
                return dict(type=o['type'],modifier=int(o['modifier']),imm=o.get('imm'),swizzle=swizzle(o) if o['type']==8 else '',
                    indices=[[i[0],decode(i[1])] if isinstance(i,tuple) else i for i in o['indices']])
            rows=[]
            for ins in analyze(Path(a).read_bytes())['instructions']:
                name=ins['name']
                if name.startswith('dcl_') or name in ('customdata','op_143','op_161','op_162','op_206'):
                    continue
                w=[int(x,16) for x in ins['tokens']]
                token,pos=w[0],1
                while token>>31:
                    token=w[pos]
                    pos+=1
                ops=[]
                while pos<len(w):
                    o,pos=operand(w,pos)
                    ops.append(decode(o))
                rows.append([name,ops])
            return rows
        if op=='interface':
            from dxbc import full_precision_signature
            ir=self.ir(*a)
            sig=ir['signatures']
            inputs=full_precision_signature(sig,'ISGN','ISG1')
            outputs=full_precision_signature(sig,'OSGN','OSG1','OSG5' if ir['profile'].startswith('gs_') else None)
            instructions=ir['instructions']
            ret=inputs==[] and outputs==[] and [i['name'] for i in instructions if i['name']!='dcl_global_flags']==['ret'] and all(i['name']!='dcl_global_flags' or i['tokens'] in (['0100086a'],['0100006a']) for i in instructions)
            return dict(path=a[0],profile=ir['profile'],input=inputs,output=outputs,ret=ret,
                        empty=all(i['name'].startswith('dcl_') or i['name']=='ret' for i in instructions))
        if op=='tess':
            from tess_research import hull_program,domain_program,signature_key,patch_signature
            hs,ds=self.ir(*a[:2]),self.ir(*a[2:])
            return [[signature_key(x) for x in patch_signature(hs,True)],
                    [signature_key(x) for x in patch_signature(ds,True)],hull_program(hs),domain_program(ds)]
        if op=='geometry':
            from lift2 import lift
            return lift(self.ir(*a[:2]),**{'system_only_gs' if a[2] else 'no_emit_gs':True})
        key,si,pi,is_modern,source_probe=a[:5]
        parsed,vv=self.contexts[key]
        pa=parsed['m_SubShaders'][si]['m_Passes'][pi]
        if op in ('pairs','domain'):
            if len(a)==5:
                variants=[v for v in vv if v['subshader']==si and v['pass']==pi]
                projection=[]
                domain,fixed,groups=ve.plan(pa,variants,self.sparse,True,qualified_shortcuts=not self.compatibility,
                    experimental_local_flags=is_modern,projection_records=projection if is_modern else None)
                reused={}
                if op=='pairs':
                    if projection and not source_probe and self.sparse and not self.compatibility:
                        reused=ve.orl_vertexlight_pairs(parsed,pa,variants,domain,projection[0])
                    self.pending[key]=(domain,fixed,groups,projection,reused)
                    def hashes(stages):
                        return [v['candidates'][0]['sha256'] for v in stages]
                    return dict(required=[hashes(stages) for stages in domain.values()],
                                optional=[[sorted(k),hashes(stages)] for k,stages in reused.items()])
            else:
                domain,fixed,groups,projection,possible=self.pending.pop(key)
                reused={frozenset(k):possible[frozenset(k)] for k in a[5]}
                domain.update(reused)
            dynamic=set().union(*domain)-fixed
            missing=ve.expanded_domain(fixed,groups)-set(domain) if self.sparse else set()
            fog,aliases=ve.fog_snapshot(pa['m_State'],dynamic)
            index={id(v):i for i,v in enumerate(vv)}
            def idx(v):
                return index[id(v)] if id(v) in index else vv.index(v)
            rows=[[sorted(k),[idx(v) for v in vs],k in reused,ve.condition(k,dynamic,aliases) if len(domain)>1 else ''] for k,vs in sorted(domain.items(),key=lambda x:sorted(x[0]))]
            return dict(rows=rows,groups=[[scope,[sorted(x) for x in choices]] for scope,choices in groups],
                dynamic=sorted(dynamic),missing=sorted(sorted(x) for x in missing),projection=projection,
                linked=ve.coupled_keywords(domain) if is_modern else [],fog=fog,pragmas=ve.directives(fixed,groups))
        raise ValueError('unknown export adapter '+op)

def export_project(root,project,sparse,output_parent,compatibility,modern,probe,workers):
    import uuid
    from dxbc import OPCODES
    options=dict(opcodes=OPCODES,root=str(Path(root).resolve()),project=str(project),sparse=sparse,
        parent=str(Path(output_parent).resolve()) if output_parent is not None else None,
        compatibility=compatibility,modern=modern,probe=probe,workers=workers,
        progress=bool(os.getenv('SR_PROGRESS')),batch='Batch-'+uuid.uuid4().hex,
        version=json.loads((Path(__file__).resolve().parents[1]/'package.json').read_bytes())['version'])
    return invoke(2,options,Export(options))
