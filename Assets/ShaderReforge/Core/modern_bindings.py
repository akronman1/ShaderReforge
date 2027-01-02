"""Experimental 2022.3.22f1 Windows D3D11 parameter-blob mapping.

Independently inferred from serialized records and checked against DXBC
program type, wrapper keywords and declaration registers. Not a runtime proof.
Unsupported layouts fail closed. No code from third-party readers is included.
"""
import collections, hashlib, json, re, struct
import native_bridge
from unity_reader import Reader
from dxbc import analyze, shader_stream

VERSION = 202012090
QUALIFICATION = 'UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH'
PROBE_QUALIFICATION = 'UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED'

def source_qualification(unity, *, probe_source=False):
    if unity == '2022.3.22f1':
        return QUALIFICATION
    # A patch family is only a hypothesis for testing the known binary schema.
    # The complete structural and DXBC checks below remain mandatory.
    if probe_source and isinstance(unity, str) and re.fullmatch(r'2022\.3\.[0-9]+f[0-9]+', unity):
        return PROBE_QUALIFICATION
    raise ValueError('unqualified modern source version: '+str(unity))

def declaration_matched(row):
    return row.get('modern_qualification') in (QUALIFICATION, PROBE_QUALIFICATION)

GROUPS = ('m_VectorParams','m_MatrixParams','m_TextureParams','m_BufferParams',
          'm_ConstantBuffers','m_ConstantBufferBindings','m_UAVParams','m_Samplers')
STAGES = {'progVertex':'vs','progFragment':'ps','progGeometry':'gs','progHull':'hs','progDomain':'ds'}
DIMS = {2:3,3:5,4:6,5:8} # Unity dimension -> D3D token declaration dimension

def require(ok, message):
    if not ok: raise ValueError(message)

def unique(rows, key, label):
    result = {}
    for row in rows:
        k = key(row)
        require(k not in result, 'duplicate '+label)
        result[k] = row
    return result

def decode(raw):
    require(len(raw)<=4*1024**2 and len(raw)%4==0,'parameter blob extent')
    if native_bridge._transform:
        packet = native_bridge.transform(17, bytes(raw))
        if packet is not None:
            return json.loads(packet)
    r=Reader(raw,'<');require(r.i32()==VERSION,'unsupported parameter version')
    def name(empty=False):
        n=r.count(4096);v=r.take(n).decode('ascii');r.align()
        require((empty and not v) or bool(re.fullmatch(r'[A-Za-z_$][A-Za-z0-9_$.\[\]]*',v)), 'invalid parameter name')
        return v
    def member():
        n=name();typ,rows,cols,matrix,array,off=[r.i32() for _ in range(6)]
        require(typ in (0,1,2) and matrix in (0,1) and 1<=cols<=4 and 0<=array<=4096 and 0<=off<=65536 and off%4==0,'unsupported parameter member')
        p=dict(resolved_name=n,m_Index=off,m_Type=typ,m_ArraySize=array)
        if matrix:
            require(rows==cols==4 and typ==0,'unsupported matrix shape')
            p['m_RowCount']=rows
        else:
            require(rows==1,'unsupported vector row count');p['m_Dim']=cols
        return matrix,p
    def members():
        vec=[];mat=[]
        for _ in range(r.count(4096)):
            matrix,p=member();(mat if matrix else vec).append(p)
        return vec,mat
    buffers=[];textures=[];bindings=[];samplers=[];resources=[]
    for _ in range(r.count(4096)):
        n=name(True);size=r.i32();require(0<=size<=65536 and size%4==0,'constant buffer extent')
        vec,mat=members();structs=[]
        for _ in range(r.count(4096)):
            sn=name();off,array,stride=[r.i32() for _ in range(3)]
            require(0<=off<=65536 and 1<=array<=4096 and 0<stride<=65536 and off+array*stride<=size,'struct extent')
            sv,sm=members();structs.append(dict(resolved_name=sn,m_Index=off,m_ArraySize=array,m_StructSize=stride,m_VectorMembers=sv,m_MatrixMembers=sm))
        if not n:
            require(size==0 and not (vec or mat or structs),'nonempty unnamed constant buffer');continue
        buffers.append(dict(resolved_name=n,m_Size=size,m_VectorParams=vec,m_MatrixParams=mat,m_StructParams=structs))
    for _ in range(r.count(4096)):
        n=name(True);kind,index,value=[r.i32() for _ in range(3)]
        require(0<=index<=127,'resource register extent')
        if kind==0:
            dim=r.i32();require(n and dim in (4,6,8,10) and -1<=value<=15,'unsupported texture layout')
            textures.append(dict(resolved_name=n,m_Index=index,m_SamplerIndex=value,m_Dim=dim//2,m_MultiSampled=0))
        elif kind==1:
            require(n and value==0 and index<14,'unsupported CB binding')
            bindings.append(dict(resolved_name=n,m_Index=index,m_ArraySize=1))
        elif kind==2:
            # Buffer SRV. Its element stride comes from dcl_resource_structured.
            require(n and value==1,'unsupported buffer binding')
            resources.append(dict(resolved_name=n,m_Index=index,m_ArraySize=1))
        elif kind==4:
            require(not n and index<16 and 0<=value<=65535,'unsupported inline sampler layout')
            samplers.append(dict(bindPoint=index,sampler=value))
        else:raise ValueError('unsupported parameter binding type '+str(kind))
    require(r.pos==len(raw),'trailing parameter bytes')
    unique(buffers,lambda x:x['resolved_name'],'constant buffer');unique(bindings,lambda x:x['m_Index'],'CB slot');unique(textures,lambda x:x['m_Index'],'texture slot');unique(samplers,lambda x:x['bindPoint'],'sampler slot')
    unique(resources+textures,lambda x:x['m_Index'],'SRV slot')
    unique(resources,lambda x:x['resolved_name'],'buffer name')
    result=dict(m_ConstantBuffers=buffers,m_ConstantBufferBindings=bindings,m_TextureParams=textures,m_Samplers=samplers)
    if resources:result['m_BufferParams']=resources
    return result

def resolve_common(common, names):
    def walk(v):
        if isinstance(v,list):return [walk(x) for x in v]
        if not isinstance(v,dict):return v
        d={k:walk(x) for k,x in v.items() if k!='m_NameIndex'}
        if 'm_NameIndex' in v:
            require(v['m_NameIndex'] in names,'unresolved common name');d['resolved_name']=names[v['m_NameIndex']]
        return d
    require(not any(common.get(g) for g in ('m_VectorParams','m_MatrixParams','m_BufferParams','m_UAVParams')),'unsupported common parameter group')
    require(not any(v for k,v in common.items() if k not in GROUPS),'unknown common parameter group')
    return walk(common)

def member_extent(p, matrix):
    off=p['m_Index'];array=p['m_ArraySize'];n=64 if matrix else 4*p['m_Dim']
    require(0<=off and off%4==0 and 0<=array<=4096 and (matrix or 1<=p['m_Dim']<=4) and p['m_Type'] in (0,1,2),'invalid member extent')
    if matrix:require(p['m_RowCount']==4 and p['m_Type']==0 and off%16==0,'unsupported common matrix')
    else:require(off%16+n<=16 and (not array or off%16==0),'vector crosses register')
    return off, off+(array*(64 if matrix else 16) if array else n)

def merge(decoded, common):
    def combine(a,b,key):
        out=unique(a,key,'parameter');other=unique(b,key,'common parameter')
        for k,v in other.items():
            require(k not in out or out[k]==v,'conflicting common parameter');out[k]=v
        return list(out.values())
    buffers=unique(decoded['m_ConstantBuffers'],lambda p:p['resolved_name'],'CB');common_cbs=unique(common.get('m_ConstantBuffers',[]),lambda p:p['resolved_name'],'common CB')
    require(set(common_cbs)<=set(buffers),'common CB not in parameter blob')
    result=[]
    for n,raw in buffers.items():
        cb=dict(raw);c=common_cbs.get(n,{})
        # Per-variant blob size is authoritative (common partial CB may have
        # a different serialized size). All merged fields must fit that blob.
        for g in ('m_VectorParams','m_MatrixParams','m_StructParams'):
            cb[g]=combine(raw.get(g,[]),c.get(g,[]),lambda p:p['resolved_name'])
        extents=[]
        for g in ('m_VectorParams','m_MatrixParams'):
            for p in cb[g]: extents.append(member_extent(p,g=='m_MatrixParams'))
        for st in cb['m_StructParams']:
            start=st['m_Index'];stride=st['m_StructSize'];count=st['m_ArraySize'];require(start>=0 and count>0 and stride>0,'invalid common struct extent')
            extents.append((start,start+stride*count));nested=[]
            for g in ('m_VectorMembers','m_MatrixMembers'):
                for p in st[g]:nested.append(member_extent(p,g=='m_MatrixMembers'))
            check_extents(nested,stride)
        check_extents(extents,cb['m_Size']);result.append(cb)
    merged={g:combine(decoded.get(g,[]),common.get(g,[]),lambda p:p['bindPoint'] if g=='m_Samplers' else p['m_Index']) for g in ('m_TextureParams','m_ConstantBufferBindings','m_Samplers','m_BufferParams')}
    merged['m_ConstantBuffers']=result
    return {k:v for k,v in merged.items() if v}

def check_extents(extents,size):
    extents.sort();require(all(0<=a<b<=size for a,b in extents) and all(a[1]<=b[0] for a,b in zip(extents,extents[1:])), 'overlapping/out-of-range members')

def declaration_inventory(ir):
    cb={};tex={};sam=set();structured={}
    for row in ir['instructions']:
        op=row['opcode'];t=[int(x,16) for x in row['tokens']]
        if op==89:
            require(len(t)==4 and t[2] not in cb,'unsupported CB declaration');cb[t[2]]=t[3]
        elif op==88:
            require(len(t)==4 and t[2] not in tex,'unsupported texture declaration');tex[t[2]]=(t[0]>>11)&31
        elif op==90:
            require(len(t)==3 and t[2] not in sam,'unsupported sampler declaration');sam.add(t[2])
        elif op==162:
            require(len(t)==4 and t[:2]==[0x040000a2,0x00107000] and 0<=t[2]<128
                    and t[2] not in structured and 4<=t[3]<=2048 and t[3]%4==0,'unsupported structured buffer declaration')
            structured[t[2]]=t[3]
        elif op in (156,157,158,159,160,161):raise ValueError('unsupported UAV/buffer declaration')
    require(not structured.keys() & tex.keys(),'overlapping SRV declarations')
    return (ir.get('profile'),cb,tex,sam,structured)

def binary_inventory(data):
    if native_bridge._transform:
        header, stream = shader_stream(data)
        if stream is not None:
            packet = native_bridge.transform(18, bytes(stream))
            if packet is not None:
                cb, tex, sam, structured = {}, {}, set(), {}
                groups = {89:cb, 88:tex, 162:structured}
                for op, slot, value in struct.iter_unpack('<III', packet):
                    if op == 90:
                        sam.add(slot)
                    else:
                        groups[op][slot] = value
                return header['profile'], cb, tex, sam, structured
    return declaration_inventory(analyze(data))


def verify_declarations(bindings, inventory, stage):
    profile,cb,tex,sam=inventory[:4]
    require(stage in STAGES and profile in (STAGES[stage]+'_4_0',STAGES[stage]+'_4_1',STAGES[stage]+'_5_0'),'DXBC stage/profile mismatch')
    structured=inventory[4] if len(inventory)>4 else {}
    resources=unique(bindings.get('m_BufferParams',[]),lambda x:x['m_Index'],'buffer slot')
    require(resources.keys()==structured.keys() and not resources.keys() & tex.keys(),'structured buffer declaration slots mismatch')
    for slot,b in resources.items():
        require(profile.endswith('_5_0') and b['m_ArraySize']==1,'unsupported structured buffer profile or array')
        if b['resolved_name']=='unity_ParticleInstanceData':
            require(structured[slot]==56,'unsupported Unity particle stride')
    buffers={x['resolved_name']:x for x in bindings.get('m_ConstantBuffers',[])}
    slots=unique(bindings.get('m_ConstantBufferBindings',[]),lambda x:x['m_Index'],'CB slot')
    textures=unique(bindings.get('m_TextureParams',[]),lambda x:x['m_Index'],'texture slot')
    require(all(type(i) is int and 0<=i<14 for i in slots),'invalid CB register')
    require(all(type(i) is int and 0<=i<128 for i in textures),'invalid texture register')
    require(all(type(x['m_SamplerIndex']) is int and -1<=x['m_SamplerIndex']<16 for x in textures.values()),'invalid texture sampler')
    require(all(type(i) is int and 0<=i<16 for i in sam),'invalid sampler register')
    require(set(slots)==set(cb),'CB declaration slots mismatch')
    require(set(textures)==set(tex),'texture declaration slots mismatch')
    for i,regs in cb.items():
        name=slots[i]['resolved_name'];require(name in buffers and 0<regs*16<=buffers[name]['m_Size'],'CB declaration extent mismatch')
    for i,d in tex.items(): require(DIMS.get(textures[i]['m_Dim'])==d and textures[i]['m_MultiSampled']==0,'texture dimension mismatch')
    ts={x['m_SamplerIndex'] for x in textures.values() if x['m_SamplerIndex']>=0};inline={x['bindPoint'] for x in bindings.get('m_Samplers',[])}
    require(not ts&inline and ts|inline==sam,'sampler declaration slots mismatch')

def keyword_data(parsed,sp):
    names=parsed['m_KeywordNames'];flags=parsed['m_KeywordFlags']
    if isinstance(flags,dict):require(flags.get('encoding')=='hex','unknown keyword flags encoding');flags=bytes.fromhex(flags['data'])
    require(len(names)==len(flags) and len(set(names))==len(names),'invalid modern keyword table')
    require(all(type(f) is int and f in (0,1) for f in flags),'unsupported keyword scope flags')
    ix=sp['m_KeywordIndices'];require(len(set(ix))==len(ix) and all(type(i) is int and 0<=i<len(names) for i in ix),'invalid keyword index')
    kw=[names[i] for i in ix];require(all(re.fullmatch('[A-Za-z_][A-Za-z0-9_]*',k) for k in kw),'invalid keyword name')
    return kw,{names[i]:int(flags[i]) for i in ix}

def qualified_slots(slots, unity):
    # Verified Win64 D3D11 + GLCore + Vulkan layout. Other layouts stay unqualified.
    return slots==[4] or (unity=='2022.3.22f1' and slots==[4,15,18])


def build(shader,entries,root,unity,platform,*,probe_source=False):
    """Return one evidence row per actual serialized program reference."""
    qualification=source_qualification(unity,probe_source=probe_source)
    require(str(platform).rsplit('.',1)[-1] in ('5','19','StandaloneWindows','StandaloneWindows64') and qualified_slots(shader['platforms'],unity),'unqualified modern source platform/slot layout')
    require(all(type(e['blob_index']) is int and e['blob_index']>=0 for e in entries),'invalid blob index')
    parsed=shader['m_ParsedForm'];by_index=unique(entries,lambda x:x['blob_index'],'blob index');cache={};param_cache={};out=[]
    def verified_bytes(entry,digest):
        path=(root/entry['file']).resolve();require(path.is_relative_to(root.resolve()) and path.is_file(),'record file unavailable')
        b=path.read_bytes();require(hashlib.sha256(b).hexdigest()==digest,'record hash mismatch');return b
    for si,sub in enumerate(parsed['m_SubShaders']):
        for pi,pa in enumerate(sub['m_Passes']):
            names={v['second']:v['first'] for v in pa['m_NameIndices']};require(len(names)==len(pa['m_NameIndices']),'duplicate common name index')
            for stage,prog in pa.items():
                if not isinstance(prog,dict):continue
                require(not prog.get('m_SubPrograms'),'mixed legacy and modern program tables')
                if not any(prog.get('m_PlayerSubPrograms',[])):
                    require(not any(prog.get('m_ParameterBlobIndices',[])),'orphan parameter indices')
                    continue
                require(stage in STAGES,'unknown modern stage')
                mask,_=keyword_data(parsed,{'m_KeywordIndices':prog['m_SerializedKeywordStateMask']})
                groups=prog['m_PlayerSubPrograms'];indices=prog['m_ParameterBlobIndices'];require(len(groups)==len(indices)==4,'unqualified modern group layout')
                active=[i for i,g in enumerate(groups) if g];require(active==[3] and all(len(g)==len(p) for g,p in zip(groups,indices)),'ambiguous modern program group')
                group=active[0]
                common=resolve_common(prog['m_CommonParameters'],names)
                mixed=shader['platforms']!=[4]
                if mixed:
                    require(any(s['m_GpuProgramType'] in range(15,23) for s in groups[group]),'no D3D11 program in stage')
                for vi,(sp,param) in enumerate(zip(groups[group],indices[group])):
                    if mixed and sp['m_GpuProgramType'] in (6,25):continue
                    bi=sp['m_BlobIndex'];typ=sp['m_GpuProgramType'];v=dict(subshader=si,stage=stage,variant=vi,blob_index=bi,gpu_program_type=typ,hardware_tier=None,candidates=[],bindings={},keywords_from_pass=[],binding_status='UNRESOLVED',modern_group=group,parameter_blob_index=param,**{'pass':pi})
                    try:
                        require(all(type(i) is int and i>=0 for i in (bi,param,typ)),'invalid program or parameter index')
                        kw,flags=keyword_data(parsed,sp)
                        require(set(kw)<=set(mask),'keyword outside serialized stage mask')
                        v.update(keywords_from_pass=kw,modern_keyword_flags=flags,modern_stage_mask=mask)
                        e=by_index[bi];p=by_index[param];require(e['platform']==p['platform']==4 and e['format']=='DXBC' and e['gpu_program_type']==typ and e['header_version']==VERSION,'program reference mismatch')
                        require(set(e['keywords'])==set(kw) and len(e['keywords'])==len(kw),'wrapper keyword mismatch')
                        require(p['format'] in ('PARAMETERS_UNDECODED','PARAMETERS_DECODED'),'parameter reference mismatch')
                        sha=e['sha256'];v['candidates']=[dict(platform=4,sha256=sha,format='DXBC')]
                        if param not in param_cache:param_cache[param]=decode(verified_bytes(p,p['entry_sha256']))
                        bindings=merge(param_cache[param],common)
                        if (sha,e['file']) not in cache:cache[sha,e['file']]=binary_inventory(verified_bytes(e,sha))
                        verify_declarations(bindings,cache[sha,e['file']],stage)
                        require({15:'vs_4_0',16:'vs_5_0',17:'ps_4_0',18:'ps_5_0',19:'gs_4_0',20:'gs_5_0',21:'hs_5_0',22:'ds_5_0'}.get(typ)==cache[sha,e['file']][0],'GPU type/profile mismatch')
                        v.update(bindings=bindings,binding_status='MATCHED',modern_qualification=qualification,parameter_sha256=p['entry_sha256'])
                        if qualification==PROBE_QUALIFICATION:v.update(source_unity_version=unity,source_semantics='UNVALIDATED')
                    except (ValueError,TypeError,KeyError,IndexError,OSError) as exc:v['reason']=str(exc)
                    out.append(v)
    return out
