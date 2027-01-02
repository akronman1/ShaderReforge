"""Experimental typed-register lifter for DXBC VS/PS and single-stream GS, SM4/5.
Register storage is uint4: preserve bits across float/int/uint uses. Unsupported
instructions or addressing modes fail closed. No Unity resource binding yet.
"""
import struct
from functools import lru_cache
import native_bridge
from lift import Unsupported, require, mask, swizzle, sem, sig_mask, COMP
from dxbc import full_precision_signature, OPCODES, STAGES


def _unpack_operand(data, start):
    kind,count,mode,sel,modifier,nidx,nimm=struct.unpack_from('<7B',data,start)
    start+=7
    indices=[]
    for _ in range(nidx):
        base,relative=struct.unpack_from('<IB',data,start)
        start+=5
        if relative:
            nested,start=_unpack_operand(data,start)
            indices.append((base,nested))
        else:
            indices.append(base)
    immediate=list(struct.unpack_from(f'<{nimm}I',data,start))
    return dict(type=kind,indices=indices,count=count,mode=mode,sel=sel,
                modifier=modifier,imm=immediate),start+nimm*4


def operand(w,pos,depth=0):
    """Standalone operand API for the exporters and the compute reader."""
    if native_bridge._transform and 0<=depth<8 and 0<=pos<len(w) and len(w)-pos<=1024:
        try:
            packet=struct.pack(f'<{1+len(w)-pos}I',depth,*w[pos:])
            data=native_bridge.transform(7,packet)
            if data is not None:
                consumed=struct.unpack_from('<I',data)[0]
                value,end=_unpack_operand(data,4)
                if end==len(data) and 0<consumed<=len(w)-pos:
                    return value,pos+consumed
        except (struct.error,TypeError):
            pass
    return _python_operand(w,pos,depth)


def _append_text(packet, value):
    encoded = value.encode('ascii')
    packet.extend(struct.pack('<I', len(encoded)))
    packet.extend(encoded)


def _lift_header(ir,flags):
    # All integers are little-endian u32. Strings have a byte length prefix.
    # Preserve the existing hex tokens instead of parsing each with int().
    profile=ir['profile']
    signatures=ir['signatures']
    inputs=full_precision_signature(signatures,'ISGN','ISG1')
    outputs=full_precision_signature(signatures,'OSGN','OSG1','OSG5' if profile.startswith('gs_') else None)
    if inputs is None or outputs is None:return None
    packet=bytearray(struct.pack('<I',flags))

    _append_text(packet, profile)
    for rows in (inputs,outputs):
        packet.extend(struct.pack('<I',len(rows)))
        for sig in rows:
            _append_text(packet, sig['semantic'])
            packet.extend(struct.pack('<6I',sig['index'],sig['register'],sig['component_type'],
                                      sig['mask'],sig.get('system_value',0),sig.get('stream',0)))
    return packet


@lru_cache(maxsize=1)
def _opcode_packet(opcodes):
    packet = bytearray(struct.pack('<I', len(opcodes)))
    for name in opcodes:
        _append_text(packet, name)
    return bytes(packet)


def binary_stage(ir, stream, opcodes):
    """Default lift flags, no materialized token IR. Declines retry via analyze."""
    if not native_bridge._transform:
        return None
    try:
        packet = _lift_header(ir, 1 << 4)
        if packet is None:
            return None
        packet.extend(_opcode_packet(tuple(opcodes)))
        packet.extend(stream)
    except (KeyError, ValueError, TypeError, AttributeError, struct.error):
        return None
    result = native_bridge.transform(12, bytes(packet))
    if result is None:
        return None
    return _stage_result(result, opcodes)


def _stage_result(result, opcodes):
    end = 4 + 8 * struct.unpack_from('<I', result)[0]
    histogram = {}
    for op, count in struct.iter_unpack('<II', memoryview(result)[4:end]):
        name = opcodes[op] if op < len(opcodes) else f'op_{op}'
        histogram[name] = histogram.get(name, 0) + count
    return result[end:].decode('ascii'), histogram


def program_packet(data, *, explicit_gs_init=False, research_fp64=False):
    table = _opcode_packet(tuple(OPCODES))
    flags = 16 | int(explicit_gs_init) | (int(research_fp64) << 3)
    return struct.pack('<II', flags, len(table)) + table + data


def program_result(packet):
    version = struct.unpack_from('<I', packet, len(packet)-4)[0]
    profile = f'{STAGES[version>>16]}_{(version>>4)&15}_{version&15}'
    hlsl, histogram = _stage_result(packet[:-4], OPCODES)
    return dict(profile=profile, hlsl=hlsl, opcode_histogram=histogram,
                instruction_count=sum(histogram.values()))


def _lift_packet(ir, flags):
    packet = _lift_header(ir, flags)
    if packet is None:
        return None
    packet.extend(struct.pack('<I',len(ir['instructions'])))
    for ins in ir['instructions']:
        packet.extend(struct.pack('<I',ins['offset_dword']))
        _append_text(packet, ins['name'])
        tokens=ins['tokens']
        raw=''.join(tokens)
        if len(raw)!=8*len(tokens):return None
        packet.extend(struct.pack('<I',len(tokens)))
        packet.extend(raw.encode('ascii'))
    return bytes(packet)


def lift(ir, *, explicit_gs_init=False, system_only_gs=False, no_emit_gs=False,
         research_fp64=False, semantic_fields=True):
    """Lift a complete stage in one DLL call, or use the reference lifter."""
    if native_bridge._transform:
        flags=sum(1<<i for i,enabled in enumerate((explicit_gs_init,system_only_gs,
                  no_emit_gs,research_fp64,semantic_fields)) if enabled)
        try:
            packet=_lift_packet(ir,flags)
        except (KeyError,ValueError,TypeError,AttributeError,struct.error):
            packet=None
        if packet is not None:
            result=native_bridge.transform(6,packet)
            if result is not None:
                return result.decode('ascii')
    # Older DLLs and unsupported input retain the original Unsupported reasons.
    return _python_lift(ir,explicit_gs_init=explicit_gs_init,system_only_gs=system_only_gs,
                        no_emit_gs=no_emit_gs,research_fp64=research_fp64,
                        semantic_fields=semantic_fields)


def _python_operand(w, pos, depth=0):
    require(depth<8 and pos<len(w),'truncated/deep operand')
    t=w[pos];pos+=1;count=t&3;mode=(t>>2)&3;typ=(t>>12)&255;dim=(t>>20)&3;mod=0
    if t>>31:
        require(pos<len(w),'truncated extended operand');ex=w[pos];pos+=1
        require((ex&63)==1 and (ex&~0x3fc1)==0,'unsupported extended operand');mod=(ex>>6)&255
        require(mod in (0,1,2,3),'unsupported source modifier')
    idx=[]
    for i in range(dim):
        rep=(t>>(22+3*i))&7;require(rep in (0,2,3),'unsupported index representation')
        base=0;rel=None
        if rep in (0,3):
            require(pos<len(w),'truncated index');base=w[pos];pos+=1
        if rep in (2,3):rel,pos=_python_operand(w,pos,depth+1)
        idx.append(base if rel is None else (base,rel))
    imm=[]
    if typ in (4,5):
        require(count in (1,2) and (typ==4 or count==2),'unsupported immediate size');n=1 if count==1 else 4
        require(pos+n<=len(w),'truncated immediate');imm=w[pos:pos+n];pos+=n
    return dict(type=typ,indices=idx,count=count,mode=mode,sel=(t>>4)&255,modifier=mod,imm=imm),pos


def _python_lift(ir, *, explicit_gs_init=False, system_only_gs=False, no_emit_gs=False, research_fp64=False, semantic_fields=True):
    def field(i, sig):
        return f'sr_{sem(sig).lower()}_{i}' if semantic_fields else f"f{i}"
    require(ir.get('profile') in ('vs_4_0','vs_4_1','vs_5_0','ps_4_0','ps_4_1','ps_5_0','gs_4_0','gs_4_1','gs_5_0'),'unsupported profile')
    geometry=ir['profile'].startswith('gs_')
    require(not explicit_gs_init or geometry,'explicit GS initialization requires geometry stage')
    try:
        inputs=full_precision_signature(ir['signatures'],'ISGN','ISG1')
        outputs=full_precision_signature(ir['signatures'],'OSGN','OSG1','OSG5' if geometry else None)
    except ValueError as ex:raise Unsupported(str(ex)) from ex
    if geometry:require(not outputs or all(x.get('stream',0)==0 for x in outputs),'unsupported geometry output stream')
    require(inputs is not None and (outputs or (geometry and no_emit_gs and outputs==[])),'missing legacy input/output signature')
    if no_emit_gs:
        require(geometry and outputs==[] and all(i['name'].startswith('dcl_') or i['name']=='ret' for i in ir['instructions']), 'no-emit geometry must contain declarations and ret only')
    types={1:'uint',2:'int',3:'float'}
    depth_types={'SV_DEPTH':12,'SV_DEPTHGREATEREQUAL':38,'SV_DEPTHLESSEQUAL':39}
    def is_depth(s):return s['semantic'].upper() in depth_types and s['register']==0xffffffff and s['component_type']==3 and s['mask']==1
    def is_coverage(s):return s['semantic'].upper()=='SV_COVERAGE' and s['register']==0xffffffff and s['component_type']==1 and s['mask']==1
    coverage=any(is_coverage(s) for s in outputs)
    depth_sigs=[s for s in outputs if is_depth(s)]
    require(len(depth_sigs)<=1,'duplicate depth output')
    depth=bool(depth_sigs);depth_type=depth_types[depth_sigs[0]['semantic'].upper()] if depth else None
    require(depth_type not in (38,39) or ir['profile']=='ps_5_0','conservative depth requires SM5')
    require(not (depth or coverage) or ir['profile'].startswith('ps'),'SV_Depth outside pixel stage')
    def is_primitive_id(s):return geometry and s['semantic'].upper()=='SV_PRIMITIVEID' and s['register']==0xffffffff and s['component_type']==1 and s['mask']==1
    def is_gs_instance(s):return geometry and s['semantic'].upper()=='SV_GSINSTANCEID' and s['register']==0xffffffff and s['component_type']==1 and s['mask']==1
    instance_sig=any(is_gs_instance(s) for s in inputs)
    require(sum(is_gs_instance(s) for s in inputs)<=1,'duplicate GS instance ID')
    primitive_id=any(is_primitive_id(s) for s in inputs)
    require(sum(is_primitive_id(s) for s in inputs)<=1,'duplicate primitive ID')
    inputs=[s for s in inputs if not (is_primitive_id(s) or is_gs_instance(s))]
    for s in inputs:require(s['component_type'] in types and s['register']<128 and sig_mask(s),'unsupported input signature')
    for s in outputs:require(is_depth(s) or is_coverage(s) or (s['component_type'] in types and s['register']<128 and sig_mask(s)),'unsupported output signature')
    inregs={s['register'] for s in inputs};outregs={s['register'] for s in outputs if not (is_depth(s) or is_coverage(s))};temps=0;indexable={};buffers={};icb=[];textures={};samplers={};interp={};body=[];stack=[];switches={};seen_ret=False;decl_done=False;conversions=set()
    input_ranges=[]; used_input_ranges=set()
    precise_mask=0; fp64_flags=False
    gs_primitive=None;gs_topology=None;gs_max=None;gs_stream=False;gs_instances=None;gs_vertex_counts=set();gs_id_declared=False;gs_instance_used=False;gs_instance_declared=False;resource_types={};resource_codes={};raw_buffers=set();structured_buffers={}
    def emit(s):body.append('    '*(1+len(stack))+s)
    def reg(o):
        typ=o['type'];idx=o['indices']
        if geometry and typ==1:
            require(len(idx)==2 and isinstance(idx[1],int) and idx[1] in inregs and gs_primitive is not None,'unsupported geometry input register')
            j=idx[0];n=gs_primitive[1]
            if isinstance(j,tuple):
                b,rel=j;require(rel['type'] in (0,1) and rel['modifier']==0,'unsupported relative geometry vertex');j=f'({b}u + ({source(rel)}).x)'
            else:require(j<n,'geometry input vertex index out of bounds')
            return f'v{idx[1]}[{j}]'
        if typ==1 and not geometry and len(idx)==1 and isinstance(idx[0],tuple):
            b,rel=idx[0]
            require(rel['type'] in (0,1) and not rel['modifier'] and len(rel['indices'])==1 and isinstance(rel['indices'][0],int) and len(set(swizzle(rel)))==1,'unsupported relative input index')
            # DXBC addresses the absolute register number, not an array-local offset.
            lanes=sum(1<<COMP.index(c) for c in set(swizzle(o)))
            candidates=[(lo,n,m) for lo,n,m in input_ranges if (lanes&m)==lanes and lo<=b<lo+n]
            if not candidates and b==0:
                candidates=[(lo,n,m) for lo,n,m in input_ranges if (lanes&m)==lanes]
            require(len(candidates)==1,'unsupported dynamic register range')
            lo,n,m=candidates[0]
            # Validate the indexed lanes, not unrelated packed signature components.
            for i in range(lo,lo+n):
                sigs=[s for s in inputs if s['register']==i and s['mask']&m]
                require(sigs and not any(s['system_value'] or s['semantic'].upper().startswith('SV_') for s in sigs) and (sum(s['mask']&m for s in sigs)==m) and all(sum(bool(s['mask']&(1<<k)) for s in sigs)==1 for k in range(4) if m&(1<<k)),'unsupported indexed input signature')
            require(not ir['profile'].startswith('ps') or len({interp.get(i) for i in range(lo,lo+n)})==1 and interp.get(lo) is not None,'incompatible indexed input interpolation')
            used_input_ranges.add((lo,n,m))
            return f'facs_input_range_{lo}_{m}[({b}u + ({source(rel)}).x - {lo}u)]'
        if typ in (0,1,2):
            require(len(idx)==1 and isinstance(idx[0],int),'unsupported dynamic register');i=idx[0];require(i in (range(temps) if typ==0 else inregs if typ==1 else outregs),'undeclared register');return 'rvo'[typ]+str(i)
        if typ==3:
            require(len(idx)==2 and isinstance(idx[0],int) and idx[0] in indexable,'undeclared indexable temp');j=idx[1]
            if isinstance(j,tuple):
                b,rel=j;require(rel['type'] in (0,1) and rel['modifier']==0,'unsupported relative operand');j=f'({b}u + ({source(rel,"uint")}).x)'
            else:require(j<indexable[idx[0]],'indexable temp index out of bounds')
            return f'x{idx[0]}[{j}]'
        if typ==9:
            require(len(idx)==1 and icb,'undeclared immediate constant buffer');j=idx[0]
            if isinstance(j,tuple):
                b,rel=j;require(rel['type'] in (0,1) and rel['modifier']==0,'unsupported relative operand');j=f'({b}u + ({source(rel,"uint")}).x)'
            else:require(j<len(icb),'immediate constant index out of bounds')
            return f'facs_icb[{j}]'
        if typ==8:
            require(len(idx)==2 and isinstance(idx[0],int) and idx[0] in buffers,'undeclared cbuffer');j=idx[1]
            if isinstance(j,tuple):
                b,rel=j;require(rel['type'] in (0,1) and rel['modifier']==0,'unsupported relative operand');j=f'({b}u + ({source(rel,"uint")}).x)'
            else:require(j<buffers[idx[0]],'cbuffer index out of bounds')
            return f'facs_b{idx[0]}[{j}]'
        raise Unsupported('unsupported register type '+str(typ))
    def source(o,ty='uint'):
        nonlocal gs_instance_used
        if o['type']==4:
            vals=[f'0x{x:08x}u' for x in o['imm']];e='uint4('+', '.join(vals*4 if len(vals)==1 else vals)+')'
            if o['count']==2:
                if o['mode']==0:require(o['sel']==0,'unsupported immediate selection mask')
                else:e+='.'+swizzle(o)
        elif geometry and o['type']==11:
            require(primitive_id and gs_id_declared and not o['indices'] and o['count']==1 and not o['modifier'],'unsupported primitive ID operand')
            e='uint4(facs_primitive_id,facs_primitive_id,facs_primitive_id,facs_primitive_id)'
        elif geometry and o['type']==37:
            require(ir['profile']=='gs_5_0' and gs_instances is not None and not o['indices'] and (o['count']==1 or (o['count']==2 and o['mode']==2 and o['sel']==0)) and not o['modifier'],'unsupported GS instance ID operand')
            gs_instance_used=True;e='uint4(facs_gs_instance_id,facs_gs_instance_id,facs_gs_instance_id,facs_gs_instance_id)'
        else:e=reg(o)+'.'+swizzle(o)
        if o['type'] in (0,1,2,3) and e.endswith('.xyzw'):
            e=e[:-5]
        if ty!='uint':e=f'as{ty}({e})'
        mod=o['modifier'];require(not mod or ty in ('float','int'),'modifier on untyped source')
        if mod in (2,3):e='abs('+e+')'
        if mod in (1,3):e='-('+e+')'
        return e
    def operands(w,n,pos=1):
        result=[]
        for _ in range(n):o,pos=_python_operand(w,pos);result.append(o)
        require(pos==len(w),'unrecognized trailing instruction data');return result
    def store(dst,e,ty='uint',sat=False,projected=False):
        if dst['type']==13:return
        require(dst['modifier']==0,'unsupported destination modifier')
        special=dst['type'] in (12,15,38,39)
        if special:
            require(dst['count']==1 and not dst['indices'] and ((dst['type']==depth_type and depth and ty=='float') or (dst['type']==15 and coverage and ty=='uint')),'unsupported special output write');m='x'
        else:require(dst['type'] in (0,2,3),'unsupported destination');m=mask(dst)
        if sat:require(ty=='float','saturate on non-float');e='saturate('+e+')'
        if precise_mask and ty=='float':
            # Keep each original FP operation separate, even when the value is stored as bits.
            name=f'facs_precise{ins["offset_dword"]}_{len(body)}';n=len(m) if projected else 4
            emit(f'precise float{n if n>1 else ""} {name} = {e};');e=name
        if ty!='uint':e='asuint('+e+')'
        target=('facs_depth' if dst['type']==depth_type else 'facs_coverage') if special else reg(dst)
        if m=='xyzw':
            emit(f'{target} = {e};')
        else:
            emit(f'{target}.{m} = '+(e if projected else f'({e}).{m}')+';')
    def scalar(e):return '('+e+').x'
    def cond(o,token):
        require(o['modifier']==0,'conditional source modifier');return scalar(source(o))+(' != 0u' if token&0x40000 else ' == 0u')
    def output_assignments():
        lines=[]
        for i,s in enumerate(outputs):
            e='facs_depth.x' if is_depth(s) else 'facs_coverage.x' if is_coverage(s) else f'o{s["register"]}.{sig_mask(s)}';ty=types[s['component_type']];lines.append(f'output.{field(i,s)} = '+(e if ty=='uint' else f'as{ty}({e})')+';')
        return lines
    def output_lines():
        return ['return;'] if geometry else output_assignments()+['return output;']
    floats={'add':('+',2),'mul':('*',2),'div':('/',2),'min':('min',2),'max':('max',2),'mad':('mad',3),'sqrt':('sqrt',1),'rsq':('rsqrt',1),'exp':('exp2',1),'log':('log2',1),'frc':('frac',1),'round_ne':('round',1),'round_ni':('floor',1),'round_pi':('ceil',1),'round_z':('trunc',1),'deriv_rtx':('ddx',1),'deriv_rty':('ddy',1),'op_122':('ddx_coarse',1),'op_123':('ddx_fine',1),'op_124':('ddy_coarse',1),'op_125':('ddy_fine',1),'op_129':('rcp',1)}
    cmp={'eq':('float','=='),'ne':('float','!='),'lt':('float','<'),'ge':('float','>='),'ieq':('int','=='),'ine':('int','!='),'ilt':('int','<'),'ige':('int','>='),'ult':('uint','<'),'uge':('uint','>=')}
    for ins in ir['instructions']:
        op=ins['name'];w=[int(x,16) for x in ins['tokens']];token=w[0];controls=token&0x00fff800;pos=1;precise_mask=0
        require(not seen_ret,'instructions after top-level return')
        if op=='customdata':
            require(not decl_done and not icb and token==0x1835 and len(w)>=6 and w[1]==len(w) and (len(w)-2)%4==0,'unsupported customdata')
            icb.extend(w[i:i+4] for i in range(2,len(w),4));continue
        if op.startswith('dcl_') or op in ('op_143','op_206','op_161','op_162'):
            require(not decl_done and not token>>31,'unsupported declaration placement/extension')
            if geometry and op=='dcl_gs_input_primitive':
                m={1:('point',1),2:('line',2),3:('triangle',3),6:('lineadj',4),7:('triangleadj',6)}
                require(len(w)==1 and (controls>>11) in m and gs_primitive is None,'unsupported geometry input primitive');gs_primitive=m[controls>>11]
            elif geometry and op=='dcl_gs_output_primitive_topology':
                m={1:'PointStream',3:'LineStream',5:'TriangleStream'}
                require(len(w)==1 and (controls>>11) in m and gs_topology is None,'unsupported geometry output topology');gs_topology=m[controls>>11]
            elif geometry and op=='dcl_max_output_vertex_count':
                require(len(w)==2 and not controls and gs_max is None and 0<w[1]<=1024,'invalid geometry max vertex count');gs_max=w[1]
            elif geometry and op=='op_143':
                o,p=_python_operand(w,1);require(p==len(w) and not controls and o['type']==16 and o['indices']==[0] and o['count']==0 and not gs_stream,'unsupported geometry stream declaration');gs_stream=True
            elif geometry and op=='op_206':
                require(len(w)==2 and not controls and ir['profile']=='gs_5_0' and gs_instances is None and 1<=w[1]<=32,'unsupported geometry invocation count');gs_instances=w[1]
            elif op in ('op_161','op_162'):
                o,p=_python_operand(w,1);idx=o['indices']
                require(ir['profile'].endswith('_5_0') and not controls and o['type']==7 and len(idx)==1 and isinstance(idx[0],int) and not o['modifier'] and idx[0] not in textures and idx[0] not in raw_buffers and idx[0] not in structured_buffers,'unsupported buffer declaration')
                if op=='op_161':
                    require(p==len(w),'invalid raw buffer declaration');raw_buffers.add(idx[0])
                else:
                    require(p+1==len(w) and 4<=w[p]<=2048 and w[p]%4==0,'invalid structured buffer stride');structured_buffers[idx[0]]=w[p]
            elif op=='dcl_temps':require(len(w)==2 and w[1]<4096,'invalid temp count');temps=w[1]
            elif op=='dcl_indexable_temp':
                require(len(w)==4 and w[1]<4096 and 0<w[2]<=4096 and w[3]==4 and w[1] not in indexable and sum(indexable.values())+w[2]<=4096,'unsupported indexable temp declaration');indexable[w[1]]=w[2]
            elif op=='dcl_constant_buffer':
                o,p=_python_operand(w,1);idx=o['indices'];require(p==len(w) and o['type']==8 and len(idx)==2 and all(isinstance(x,int) for x in idx) and 0<idx[1]<=4096,'unsupported constant buffer');buffers[idx[0]]=idx[1]
            elif op=='dcl_resource':
                o,p=_python_operand(w,1);dim=(token>>11)&31
                kinds={1:('Buffer',1),2:('Texture1D',1),3:('Texture2D',2),5:('Texture3D',3),6:('TextureCube',3),7:('Texture1DArray',2),8:('Texture2DArray',3)}
                require(o['type']==7 and len(o['indices'])==1 and isinstance(o['indices'][0],int) and p+1==len(w) and dim in kinds and not (controls&~0xf800),'unsupported resource declaration')
                ti=o['indices'][0];require(ti not in textures and ti not in raw_buffers and ti not in structured_buffers,'duplicate resource declaration')
                rt=w[p];kind={0x1111:'float',0x2222:'float',0x3333:'int',0x4444:'uint',0x5555:'float'}.get(rt)
                require(kind is not None,'unsupported resource return type');textures[ti]=kinds[dim];resource_types[ti]=kind;resource_codes[ti]=(dim,rt)
            elif op=='dcl_sampler':
                o,p=_python_operand(w,1);mode=(token>>11)&15;require(o['type']==6 and len(o['indices'])==1 and p==len(w) and mode in (0,1),'unsupported sampler');samplers[o['indices'][0]]=mode
            elif op=='dcl_index_range':
                # Preserve static access; record non-geometry input ranges for relative reads.
                o,p=_python_operand(w,1);idx=o['indices'];rr=inregs if o['type']==1 else outregs
                require(not controls and o['type'] in (1,2) and not o['modifier'] and p+1==len(w) and o['count']==2 and o['mode']==0 and 0<o['sel']<16 and 1<=w[p]<=128,'unsupported dcl_index_range')
                require(len(idx)==(2 if geometry and o['type']==1 else 1) and all(isinstance(z,int) for z in idx) and all(j in rr for j in range(idx[-1],idx[-1]+w[p])),'unsupported index range registers')
                require(not (geometry and o['type']==1) or gs_primitive is not None and idx[0]==gs_primitive[1],'unsupported geometry index range')
                require(not (ir['profile'].startswith('ps') and o['type']==2),'pixel output index range')
                if o['type']==1 and not geometry:
                    input_ranges.append((idx[0],w[p],o['sel']))
            elif op in ('dcl_input','dcl_input_siv','dcl_input_sgv','dcl_output','dcl_output_siv','dcl_output_sgv','dcl_input_ps','dcl_input_ps_siv','dcl_input_ps_sgv'):
                o,p=_python_operand(w,1)
                if geometry and op in ('dcl_input','dcl_input_siv','dcl_input_sgv'):
                    if o['type']==37:
                        require(ir['profile']=='gs_5_0' and op=='dcl_input' and not gs_instance_declared and not o['indices'] and o['count'] in (0,1) and not o['modifier'] and p==len(w),'invalid GS instance ID declaration');gs_instance_declared=True;continue
                    if o['type']==11:
                        require(op=='dcl_input' and primitive_id and not gs_id_declared and not o['indices'] and o['count']==0 and p==len(w),'invalid primitive ID declaration');gs_id_declared=True;continue
                    require(o['type']==1 and len(o['indices'])==2 and all(isinstance(x,int) for x in o['indices']) and o['indices'][1] in inregs and p+(1 if op.endswith(('siv','sgv')) else 0)==len(w),'unsupported geometry input declaration');gs_vertex_counts.add(o['indices'][0]);continue
                if op=='dcl_output' and o['type']==15:
                    require(coverage and o['count'] in (0,1) and not o['indices'] and p==len(w),'invalid coverage declaration');continue
                if op=='dcl_output' and o['type'] in (12,38,39):
                    require(depth and o['type']==depth_type and o['count']==1 and not o['indices'] and p==len(w),'invalid depth declaration');continue
                require(len(o['indices'])==1 and o['type'] in (1,2) and p+(1 if op.endswith(('siv','sgv')) else 0)==len(w),'unsupported input/output declaration');i=o['indices'][0];require(i in (inregs if o['type']==1 else outregs),'declaration missing signature')
                if op.startswith('dcl_input_ps'):
                    mode=(token>>11)&15;require(mode in range(8),'unknown interpolation');interp[i]=mode
            elif op=='dcl_global_flags':
                flags=(token>>11)&0x1fff
                fp64_flags=research_fp64 and ir['profile']=='ps_5_0' and flags==0x43
                require(fp64_flags or flags in ((0,1,8,9) if ir['profile'].endswith('_5_0') else (0,1)),'unsupported global flags')
            else:raise Unsupported('unsupported '+op)
            continue
        decl_done=True
        if fp64_flags:
            precise_mask=(controls&0x780000)>>19
            controls &= ~0x780000
        offsets=None;resource_extension=None;return_extension=None
        if token>>31:
            require(op in ('sample','sample_l','sample_c','sample_c_lz','sample_d','sample_b','ld','resinfo','op_165','op_167'),'unsupported opcode extension');more=True
            while more:
                require(pos<len(w),'truncated opcode extension');ex=w[pos];pos+=1;more=bool(ex>>31);kind=ex&63
                if kind==1:
                    require(op not in ('resinfo','op_165','op_167') and offsets is None and not(ex&0x7fe001c0),'unsupported sample offset extension');offsets=[((ex>>shift)&15) for shift in (9,13,17)];offsets=[n-16 if n>=8 else n for n in offsets];continue
                # SM5 resource dimension and return type metadata (already in declarations).
                if kind==2:
                    require(resource_extension is None and not (ex&0x7f800000),'unsupported resource dimension extension');resource_extension=((ex>>6)&31,(ex>>11)&0xfff)
                elif kind==3:
                    require(return_extension is None and not(ex&0x7fc00000),'unsupported resource return extension');return_extension=(ex>>6)&0xffff
                else:raise Unsupported('unsupported sample opcode extension')
        def check_resource_extension(ti):
            if ti in resource_codes:
                dim,rt=resource_codes[ti]
                require(resource_extension is None or resource_extension==(dim,0),'resource dimension extension mismatch')
                require(return_extension is None or return_extension==rt,'resource return extension mismatch')
            else:
                dim,stride=(11,0) if ti in raw_buffers else (12,structured_buffers[ti])
                require(resource_extension is None or resource_extension==(dim,stride),'buffer dimension/stride extension mismatch')
                # Raw/structured DXBC indexable loads use MIXED for all lanes.
                require(return_extension in (None,0x6666),'unsupported buffer return extension')
        # D3D11 switch cases may share empty labels, but cannot execute a
        # nonempty case and fall through to another. Accept explicit terminal
        # break/return/continue; reject unproven conditional fallthrough.
        if op in ('case','default','endswitch'):
            require(stack and stack[-1]=='switch' and not controls,'case/default outside switch')
            info=switches[len(stack)]
            if info['open']:
                require(info['terminal'] or op=='endswitch','nonempty switch fallthrough unsupported')
                if not info['terminal']:emit('    break;')
                emit('}');info['open']=False
            if op=='endswitch':
                require(len(w)==1 and info['labels'],'invalid endswitch')
                if not info['terminal']: # final empty labels also need a break
                    if info['empty']:emit('    break;')
                del switches[len(stack)];stack.pop();emit('}');continue
            if op=='case':
                a=operands(w,1,pos)[0];require(a['type']==4 and a['count']==1 and not a['modifier'],'non-immediate case')
                n=a['imm'][0];require(n not in info['labels'],'duplicate case');info['labels'].add(n);emit(f'case 0x{n:08x}u:')
            else:
                require(len(w)==1 and 'default' not in info['labels'],'invalid default');info['labels'].add('default');emit('default:')
            info.update(terminal=False,empty=True);continue
        if stack and stack[-1]=='switch':
            info=switches[len(stack)];require(info['labels'] and not info['terminal'],'invalid instruction in switch case')
            if not info['open']:emit('{');info.update(open=True,empty=False)
            if op in ('break','ret','continue'):info['terminal']=True
        if op=='switch':
            require(not controls,'unsupported switch flags');a=operands(w,1,pos);emit('switch ('+scalar(source(a[0]))+') {');stack.append('switch');switches[len(stack)]={'labels':set(),'open':False,'terminal':False,'empty':False};continue
        if op in ('if','breakc','continuec','discard','retc'):
            require(controls in (0,0x40000),'unsupported conditional flags');a=operands(w,1,pos);c=cond(a[0],token)
            if op=='if':emit('if ('+c+') {');stack.append('if')
            elif op=='discard':require(ir['profile'].startswith('ps'),'discard outside PS');emit('if ('+c+') discard;')
            elif op=='retc':
                emit('if ('+c+') {')
                for line in output_lines():emit('    '+line)
                emit('}')
            else:require('loop' in stack or (op=='breakc' and 'switch' in stack),'conditional break/continue outside target');emit('if ('+c+') '+op[:-1]+';')
            continue
        if op in ('loop','endloop','endif','else','break','continue','ret','nop'):
            require(len(w)==1 and not controls,'invalid flow instruction')
            if op=='loop':emit('[loop] while (true) {');stack.append('loop')
            elif op in ('endloop','endif','else'):
                require(stack and stack[-1] in (('loop',) if op=='endloop' else ('if',) if op=='else' else ('if','else')),'unbalanced control flow');stack.pop();emit('} else {' if op=='else' else '}');
                if op=='else':stack.append('else')
            elif op in ('break','continue'):require('loop' in stack or (op=='break' and 'switch' in stack),'break/continue outside target');emit(op+';')
            elif op=='ret':
                if stack:
                    for line in output_lines():emit(line)
                else:seen_ret=True
            continue
        if op in ('emit','cut','emitthencut','op_117','op_118','op_119'):
            require(geometry and gs_primitive and gs_topology and gs_max and not controls and gs_vertex_counts<={gs_primitive[1]},'invalid geometry emit/cut')
            if op.startswith('op_'):
                o=operands(w,1,pos)[0];require(gs_stream and o['type']==16 and o['indices']==[0] and o['count']==0 and not o['modifier'],'unsupported geometry stream')
            else:require(len(w)==1 and not gs_stream,'legacy geometry emit on explicit stream')
            if op in ('emit','emitthencut','op_117','op_119'):
                if explicit_gs_init:
                    # Scope a fresh fully initialized stream record at each emission.
                    emit('{')
                    emit('    Output output = (Output)0;')
                    for line in output_assignments():emit('    '+line)
                    emit('    facs_stream.Append(output);')
                    emit('}')
                else:
                    for line in output_assignments():emit(line)
                    emit('facs_stream.Append(output);')
                # DXBC output registers become undefined after emit. Retain the
                # lifter's deterministic zero policy for undefined components.
                for i in sorted(outregs):emit(f'o{i} = 0;')
            if op in ('cut','emitthencut','op_118','op_119'):emit('facs_stream.RestartStrip();')
            continue
        if op=='op_111':
            # sampleinfo: the rasterizer operand has no register index.
            # Texture2DMS resource queries remain blocked until its declarations are lifted.
            require(controls in (0,0x800) and ir['profile'].startswith('ps'),'unsupported sampleinfo flags/stage')
            dst,res=operands(w,2,pos)
            require(res['type']==14 and not res['indices'] and not res['modifier'],'unsupported sampleinfo resource')
            ty='uint' if controls==0x800 else 'float'
            e=f'({ty}4(({ty})GetRenderTargetSampleCount(), 0, 0, 0)).'+swizzle(res)
            store(dst,e,ty);continue
        if op=='resinfo':
            require(controls in (0,0x800,0x1000),'unsupported resinfo return type')
            dst,mip,res=operands(w,3,pos)
            require(res['type']==7 and len(res['indices'])==1 and res['indices'][0] in textures and not res['modifier'],'undeclared resinfo texture')
            require(mip['type']==4 and mip['count']==1 or mip['count']==2 and mip['mode']==2,'resinfo mip must be scalar')
            ti=res['indices'][0];check_resource_extension(ti);kind,dim=textures[ti];require(kind!='Buffer','resinfo on buffer');d=2 if kind=='TextureCube' else dim
            n=ins['offset_dword'];v=f'facs_resinfo{n}';m=f'facs_mip{n}'
            emit(f'uint {m} = {scalar(source(mip))};')
            # GetDimensions takes out parameters: use separate scalar lvalues,
            # not a swizzle/expression. Out-of-range mip returns zero sizes,
            # but mip count is retained. The DXBC resource swizzle is last.
            names=[v+c for c in COMP[:d]];levels=v+'Levels'
            emit('uint '+', '.join(z+' = 0u' for z in names+[levels])+';')
            emit(f'facs_t{ti}.GetDimensions(0u, '+', '.join(names+[levels])+');')
            emit(f'if ({m} < {levels}) {{')
            emit(f'    facs_t{ti}.GetDimensions({m}, '+', '.join(names+[levels])+');')
            emit('} else {')
            for z in names:emit(f'    {z} = 0u;')
            emit('}')
            if controls==0x1000:ty='uint';values=names+['0u']*(3-d)+[levels]
            else:
                ty='float';values=[('rcp((float)'+z+')' if controls==0x800 and not (kind in ('Texture1DArray','Texture2DArray') and i==d-1) else '(float)'+z) for i,z in enumerate(names)]+['0.0']*(3-d)+['(float)'+levels]
            store(dst,f'({ty}4('+', '.join(values)+')).'+swizzle(res),ty);continue
        require(controls in (0,0x2000),'unsupported opcode modifier');sat=bool(controls&0x2000)
        if op in ('op_194','op_210','op_215','op_216','op_217'):
            require(fp64_flags and not sat,'unsupported FP64 opcode/profile/modifier')
            dst,*args=operands(w,3 if op in ('op_194','op_210') else 2,pos)
            require(dst['type']==0 and not dst['modifier'],'unsupported double destination')
            m=mask(dst);n=ins['offset_dword'];target=reg(dst)
            def pair(o,j):
                require(o['count']==2,'unsupported double source width')
                if o['type']==5:
                    require(o['mode']==0 and o['sel']==0 and len(o['imm'])==4,'unsupported immediate64 selection')
                    bits=[f'0x{x:08x}u' for x in o['imm'][2*j:2*j+2]]
                else:
                    require(swizzle(o) in ('xyzw','xyxy','zwxy','zwzw'),'unsupported double swizzle')
                    v=source(dict(o,modifier=0));bits=[f'({v}).{c}' for c in COMP[2*j:2*j+2]]
                value='asdouble('+', '.join(bits)+')'
                if o['modifier'] in (2,3):value='abs('+value+')'
                if o['modifier'] in (1,3):value='-('+value+')'
                return value
            if op=='op_215':
                require(len(m)<=2,'invalid dtoi mask')
                # Snapshot both conversions before overwriting packed source lanes.
                for j,c in enumerate(m):
                    d=f'facs_dtoi{n}_{j}';v=f'facs_i64result{n}_{j}'
                    emit(f'precise double {d} = {pair(args[0],j)};')
                    emit(f'uint {v};')
                    emit(f'if ({d} != {d}) {v} = 0u;')
                    emit(f'else if ({d} >= (double)2147483647) {v} = 0x7fffffffu;')
                    emit(f'else if ({d} <= (double)(-2147483647 - 1)) {v} = 0x80000000u;')
                    emit(f'else {v} = asuint((int){d});')
                for j,c in enumerate(m):emit(f'{target}.{c} = facs_i64result{n}_{j};')
                continue
            require(m in ('xy','zw','xyzw'),'invalid packed double destination')
            pairs=[j for j in range(2) if COMP[2*j] in m]
            for j in pairs:
                if op in ('op_216','op_217'):
                    ty='int' if op=='op_216' else 'uint'
                    require(not args[0]['modifier'],'unsupported integer to double modifier')
                    e=f'(double)({source(args[0],ty)}).{COMP[j]}'
                else:e=f'({pair(args[0],j)} {"*" if op=="op_194" else "/"} {pair(args[1],j)})'
                d=f'facs_double{n}_{j}';emit(f'precise double {d} = {e};')
                emit(f'uint {d}Lo, {d}Hi;');emit(f'asuint({d}, {d}Lo, {d}Hi);')
            for j in pairs:
                d=f'facs_double{n}_{j}';emit(f'{target}.{COMP[2*j:2*j+2]} = uint2({d}Lo, {d}Hi);')
            continue
        if op in ('op_130','op_131'):
            # SM5 half conversion: uint register bits, not numeric casts of float32.
            require(not sat and ir['profile'].endswith('_5_0'),'unsupported half conversion modifier/profile')
            dst,src=operands(w,2,pos)
            if op=='op_130':store(dst,'f32tof16('+source(src,'float')+')')
            else:
                require(not src['modifier'],'unsupported packed half source modifier')
                store(dst,'f16tof32('+source(src)+')','float')
            continue
        if op in ('op_134','op_136','op_137','op_141'):
            # firstbit_hi counts from MSB, HLSL firstbithigh returns the LSB-based index.
            require(not sat and ir['profile'].endswith('_5_0'),'unsupported bit intrinsic modifier/profile')
            dst,src=operands(w,2,pos)
            require(not src['modifier'],'unsupported bit intrinsic source modifier')
            if op=='op_134':e='countbits('+source(src)+')'
            elif op=='op_141':e='reversebits('+source(src)+')'
            else:
                n=ins['offset_dword'];fun='firstbitlow' if op=='op_136' else 'firstbithigh'
                # signed high bit searches for the first bit different from sign.
                emit(f'int4 facs_bitIndex{n} = {fun}('+source(src,'int' if op=='op_137' else 'uint')+');')
                e='uint4('+', '.join(f'(facs_bitIndex{n}.{c} < 0 ? 0xffffffffu : (uint)'+(f'facs_bitIndex{n}.{c}' if op=='op_136' else f'(31 - facs_bitIndex{n}.{c})')+')' for c in COMP)+')'
            store(dst,e);continue
        if op=='op_135':
            require(not sat and ir['profile'].endswith('_5_0'),'unsupported firstbit_hi modifier/profile')
            dst,src=operands(w,2,pos);require(not src['modifier'],'unsupported firstbit_hi source modifier');n=ins['offset_dword']
            emit(f'int4 facs_bitIndex{n} = firstbithigh('+source(src)+');')
            store(dst,'uint4('+', '.join(f'(facs_bitIndex{n}.{c} < 0 ? 0xffffffffu : (uint)(31 - facs_bitIndex{n}.{c}))' for c in COMP)+')');continue
        if op=='op_142':
            # SWAPC reads ALL operands before either destination is written.
            require(not sat and ir['profile'].endswith('_5_0'),'unsupported swapc modifier/profile')
            d0,d1,cond0,x,y=operands(w,5,pos);n=ins['offset_dword']
            require(all(not z['modifier'] for z in (cond0,x,y)),'unsupported swapc source modifier')
            for label,o in [('Cond',cond0),('X',x),('Y',y)]:emit(f'uint4 facs_swap{label}{n} = '+source(o)+';')
            # Snapshot dynamic destination addresses too; the first write can modify their index.
            targets=[]
            for j,d in enumerate((d0,d1)):
                if d['type']==13:targets.append(None);continue
                require(d['type'] in (0,2,3) and not d['modifier'],'unsupported swapc destination')
                target=reg(d)
                if d['type']==3 and isinstance(d['indices'][1],tuple):
                    ix=f'facs_swapAddress{n}_{j}';emit(f'uint {ix} = '+target[target.index('[')+1:-1]+';');target=target[:target.index('[')]+f'[{ix}]'
                targets.append(target)
            for j,(d,target) in enumerate(zip((d0,d1),targets)):
                if target is None:continue
                t,f=('Y','X') if j==0 else ('X','Y')
                e='uint4('+', '.join(f'(facs_swapCond{n}.{c} != 0u ? facs_swap{t}{n}.{c} : facs_swap{f}{n}.{c})' for c in COMP)+')'
                emit(target+'.'+mask(d)+' = ('+e+').'+mask(d)+';')
            continue
        if op in ('op_138','op_139'):
            require(not sat,'saturated bitfield extract');a=operands(w,4,pos);n=ins['offset_dword'];width,offset,value=[source(z) for z in a[1:]]
            emit(f'uint4 facs_bfeWidth{n} = {width} & 31u;')
            emit(f'uint4 facs_bfeOffset{n} = {offset} & 31u;')
            if op=='op_138':
                e=f'(({value} >> facs_bfeOffset{n}) & ((1u << facs_bfeWidth{n}) - 1u))'
            else:
                # Clamp extracted width to bits remaining in the source word.
                emit(f'uint4 facs_bfeCount{n} = min(facs_bfeWidth{n}, 32u - facs_bfeOffset{n});')
                emit(f'uint4 facs_bfeShift{n} = (32u - facs_bfeCount{n}) & 31u;')
                emit(f'uint4 facs_bfeBits{n} = {value} >> facs_bfeOffset{n};')
                e='uint4('+', '.join(f'(facs_bfeCount{n}.{c} == 0u ? 0u : asuint(asint(facs_bfeBits{n}.{c} << facs_bfeShift{n}.{c}) >> facs_bfeShift{n}.{c}))' for c in COMP)+')'
            store(a[0],e);continue
        if op=='op_140':
            require(not sat,'saturated bfi');a=operands(w,5,pos);n=ins['offset_dword']
            width,offset,insert,base=[source(z) for z in a[1:]]
            emit(f'uint4 facs_bfiOffset{n} = {offset} & 31u;')
            emit(f'uint4 facs_bfiMask{n} = ((1u << ({width} & 31u)) - 1u) << facs_bfiOffset{n};')
            store(a[0],f'((({insert} << facs_bfiOffset{n}) & facs_bfiMask{n}) | ({base} & ~facs_bfiMask{n}))');continue
        if op in ('op_165','op_167'):
            require(not sat and ir['profile'].endswith('_5_0'),'unsupported buffer load modifier/profile')
            a=operands(w,3 if op=='op_165' else 4,pos);dst,addr=a[:2];res=a[-1];idx=res['indices']
            require(res['type']==7 and len(idx)==1 and isinstance(idx[0],int) and not res['modifier'],'unsupported buffer load resource')
            ti=idx[0];require(ti in (raw_buffers if op=='op_165' else structured_buffers),'buffer load declaration mismatch');check_resource_extension(ti)
            def scalar_address(o):
                require((o['type']==4 and o['count']==1) or (o['count']==2 and o['mode']==2),'non-scalar buffer address');return scalar(source(o))
            if dst['type']==13:continue
            require(dst['type'] in (0,2,3),'unsupported buffer destination');m=mask(dst);sw=swizzle(res);address=scalar_address(addr);n=ins['offset_dword'];var=f'facs_loadAddress{n}'
            emit(f'uint {var} = {address};')
            vals=[]
            if op=='op_167':
                off=a[2];require(off['type']==4 and off['count']==1 and not off['modifier'],'dynamic structured byte offset unsupported');b=off['imm'][0];stride=structured_buffers[ti]
                require(b%4==0 and all(b+4*COMP.index(sw[COMP.index(c)])<stride for c in m),'structured load outside stride')
                for c in COMP:
                    j=b//4+COMP.index(sw[COMP.index(c)]);vals.append(f'facs_t{ti}[{var}].w{j}' if c in m else '0u')
            else:
                if addr['type']==4:require(addr['imm'][0]%4==0,'unaligned raw load')
                for c in COMP:
                    j=4*COMP.index(sw[COMP.index(c)]);vals.append(f'facs_t{ti}.Load({var} + {j}u)' if c in m else '0u')
            store(dst,'uint4('+', '.join(vals)+')');continue
        if op=='op_121':
            require(not sat and ir['profile'].endswith('_5_0'),'unsupported bufinfo modifier/profile');dst,res=operands(w,2,pos);idx=res['indices']
            require(res['type']==7 and len(idx)==1 and isinstance(idx[0],int) and not res['modifier'],'unsupported bufinfo resource');ti=idx[0]
            require(ti in raw_buffers or ti in structured_buffers or ti in textures and textures[ti][0]=='Buffer','bufinfo on non-buffer')
            n=ins['offset_dword'];v=f'facs_bufinfo{n}';emit(f'uint {v} = 0u;')
            if ti in structured_buffers:
                emit(f'uint {v}Stride = 0u;');emit(f'facs_t{ti}.GetDimensions({v}, {v}Stride);')
            else:emit(f'facs_t{ti}.GetDimensions({v});')
            store(dst,f'uint4({v}, {v}, {v}, {v})');continue
        if op=='ld':
            dst,coord,tex=operands(w,3,pos)
            require(tex['type']==7 and len(tex['indices'])==1 and tex['indices'][0] in textures,'undeclared load texture')
            ti=tex['indices'][0];check_resource_extension(ti);kind,dim=textures[ti];require(kind in ('Buffer','Texture1D','Texture2D','Texture3D','Texture1DArray','Texture2DArray'),'unsupported load resource')
            # DXBC addresses store mip level in .w, even on 1D/2D.
            args=['('+source(coord,'int')+').'+(COMP[:dim]+'w' if kind!='Buffer' else 'x')]
            if offsets is not None:
                spatial=dim-1 if kind in ('Texture1DArray','Texture2DArray') else dim
                require(kind!='Buffer' and not any(offsets[spatial:]),'unsupported load offset dimension')
                args.append(str(offsets[0]) if spatial==1 else f'int{spatial}('+', '.join(map(str,offsets[:spatial]))+')')
            store(dst,f'(facs_t{ti}.Load('+', '.join(args)+')).'+swizzle(tex),resource_types[ti],sat);continue
        if op in ('sample','sample_l','sample_c','sample_c_lz','sample_d','sample_b'):
            a=operands(w,4 if op=='sample' else 6 if op=='sample_d' else 5,pos);dst,coord,tex,samp=a[:4];require(tex['type']==7 and len(tex['indices'])==1 and tex['indices'][0] in textures and samp['type']==6 and len(samp['indices'])==1 and samp['indices'][0] in samplers,'undeclared sampler/texture');ti=tex['indices'][0];si=samp['indices'][0];kind,dim=textures[ti];check_resource_extension(ti);require(kind!='Buffer' and resource_types[ti]=='float','sampling non-float or buffer resource');spatial=dim-1 if kind in ('Texture1DArray','Texture2DArray') else dim;coords='('+source(coord,'float')+').'+COMP[:dim]
            comparison=op in ('sample_c','sample_c_lz');require(samplers[si]==int(comparison),'sampler mode mismatch');require(not comparison or kind!='Texture3D' and (op!='sample_c' or ir['profile'].startswith('ps')),'unsupported comparison sample stage/resource');fun={'sample':'Sample','sample_l':'SampleLevel','sample_c':'SampleCmp','sample_c_lz':'SampleCmpLevelZero','sample_d':'SampleGrad','sample_b':'SampleBias'}[op];extra=[] if op=='sample' else [('('+source(z,'float')+').'+COMP[:spatial]) for z in a[4:]] if op=='sample_d' else [scalar(source(a[4],'float'))]
            if offsets is not None:
                require(textures[ti][0]!='TextureCube' and not any(offsets[spatial:]),'unsupported sample offset dimension');extra.append(str(offsets[0]) if spatial==1 else f'int{spatial}('+', '.join(map(str,offsets[:spatial]))+')')
            e=f'facs_t{ti}.{fun}('+', '.join([f'facs_s{si}',coords]+extra)+')';e='('+e+').'+('xxxx' if comparison else swizzle(tex));store(dst,e,'float',sat);continue
        if op=='sincos':
            a=operands(w,3,pos);e=source(a[2],'float');n=ins['offset_dword'];emit(f'float4 facs_sin{n} = sin({e});');emit(f'float4 facs_cos{n} = cos({e});');store(a[0],f'facs_sin{n}','float',sat);store(a[1],f'facs_cos{n}','float',sat);continue
        if op=='mov':
            a=operands(w,2,pos);ty='float' if a[0]['type'] in (12,38,39) or a[1]['modifier'] or sat else 'uint';store(a[0],source(a[1],ty),ty,sat);continue
        if op=='movc':
            a=operands(w,4,pos);ty='float' if a[0]['type'] in (12,38,39) or sat or any(x['modifier'] for x in a[2:]) else 'uint';c=source(a[1]);x,y=[source(z,ty) for z in a[2:]];e=ty+'4('+', '.join(f'(({c}).{k} != 0u ? ({x}).{k} : ({y}).{k})' for k in COMP)+')';store(a[0],e,ty,sat);continue
        if op in cmp:
            require(not sat,'saturated compare');a=operands(w,3,pos);ty,sign=cmp[op];x,y=[source(z,ty) for z in a[1:]];e='uint4('+', '.join(f'(({x}).{k} {sign} ({y}).{k} ? 0xffffffffu : 0u)' for k in COMP)+')';store(a[0],e);continue
        if op=='udiv':
            require(not sat,'saturated udiv');a=operands(w,4,pos);n=ins['offset_dword'];x,y=[source(z) for z in a[2:]];emit(f'uint4 facs_divx{n} = {x};');emit(f'uint4 facs_divy{n} = {y};');
            for dst,operator in zip(a[:2],('/','%')):
                e='uint4('+', '.join(f'(facs_divy{n}.{k} == 0u ? 0xffffffffu : facs_divx{n}.{k} {operator} max(facs_divy{n}.{k},1u))' for k in COMP)+')';store(dst,e)
            continue
        if op in ('imul','umul','ineg','imad','umad','imax','imin','umax','umin'):
            require(not sat,'saturated integer');a=operands(w,2 if op=='ineg' else 4 if op in ('imul','umul','imad','umad') else 3,pos)
            def bits(o):
                if o['modifier']==1:return '(0u - '+source(dict(o,modifier=0))+')'
                return source(o)
            if op in ('imul','umul'):
                require(a[0]['type']==13,'multiply high word unsupported');store(a[1],'('+bits(a[2])+' * '+bits(a[3])+')');continue
            if op=='ineg':e='(0u - '+bits(a[1])+')';ty='uint'
            elif op in ('imad','umad'):e='('+bits(a[1])+' * '+bits(a[2])+' + '+bits(a[3])+')';ty='uint'
            else:
                ty='int' if op.startswith('i') else 'uint';e=op[1:]+'('+source(a[1],ty)+', '+source(a[2],ty)+')'
            store(a[0],e,ty);continue
        if op in ('and','or','xor','not','iadd','ishl','ishr','ushr'):
            require(not sat,'saturated integer');a=operands(w,2 if op=='not' else 3,pos)
            def intbits(o):
                if op=='iadd' and o['modifier']==1:
                    return '(0u - '+source(dict(o,modifier=0))+')'
                return source(o)
            x=source(a[1],'int') if op=='ishr' else intbits(a[1])
            if op=='not':e='~('+x+')'
            else:
                y=intbits(a[2]);y='('+y+' & 31u)' if op in ('ishl','ishr','ushr') else y
                e='('+x+' '+{'and':'&','or':'|','xor':'^','iadd':'+','ishl':'<<','ishr':'>>','ushr':'>>'}[op]+' '+y+')'
            store(a[0],e,'int' if op=='ishr' else 'uint');continue
        if op in ('ftoi','ftou'):
            require(not sat,'saturated float-to-int conversion');a=operands(w,2,pos);n=ins['offset_dword'];conversions.add(op)
            bits=source(a[1]) if not a[1]['modifier'] else 'asuint('+source(a[1],'float')+')'
            emit(f'uint4 facs_convert{n} = {bits};')
            store(a[0],'uint4('+', '.join(f'facs_{op}(facs_convert{n}.{c})' for c in COMP)+')');continue
        if op in ('itof','utof'):
            a=operands(w,2,pos);src,dst={'itof':('int','float'),'utof':('uint','float'),'ftoi':('float','int'),'ftou':('float','uint')}[op];store(a[0],f'({dst}4)({source(a[1],src)})',dst,sat);continue
        if op in ('dp2','dp3','dp4'):
            a=operands(w,3,pos);k=COMP[:int(op[-1])];x,y=[source(z,'float') for z in a[1:]];store(a[0],f'(dot(({x}).{k}, ({y}).{k})).xxxx','float',sat);continue
        if op=='div':
            dst,x,y=operands(w,3,pos)
            if dst['type']==13:continue
            # Select destination lanes BEFORE arithmetic. Inactive lanes may
            # contain zero divisors; do not modify any active divisor or NaN.
            m='x' if dst['type'] in (12,38,39) else mask(dst)
            if m!='xyzw':
                e=f'(({source(x,"float")}).{m} / ({source(y,"float")}).{m})'
                store(dst,e,'float',sat,projected=True);continue
        require(op in floats,'unsupported instruction '+op);fun,n=floats[op];a=operands(w,n+1,pos);s=[source(o,'float') for o in a[1:]];e='('+s[0]+' '+fun+' '+s[1]+')' if fun in ('+','*','/') else fun+'('+', '.join(s)+')';store(a[0],e,'float',sat)
    require(seen_ret and not stack,'missing return/unbalanced control flow')
    if geometry:
        require(gs_primitive and (gs_topology or no_emit_gs) and gs_max and (bool(inputs) or (system_only_gs and primitive_id)) and gs_vertex_counts==({gs_primitive[1]} if inputs else set()) and primitive_id==gs_id_declared,'incomplete geometry declarations')
        if no_emit_gs: gs_topology='TriangleStream' # placeholder stream type, never emitted
        require(ir['profile']!='gs_5_0' or gs_stream or no_emit_gs,'missing explicit geometry stream')
        require(gs_max*(gs_instances or 1)<=1024,'geometry instance vertex budget exceeded')
        require(not (instance_sig or gs_instance_used or gs_instance_declared) or gs_instances is not None,'missing geometry instance count')
    lines=['// Typed DXBC register lift v0.2; standalone stage, UNVALIDATED.', '// Original resource names and binding metadata are separate.']
    for op in sorted(conversions):
        # SM4/5: truncation toward zero, clamp at signed/unsigned endpoints,
        # NaN -> 0. Integer operations avoid float literal rounding at 2^31/2^32.
        lines += [f'uint facs_{op}(uint b) {{',
                  '    uint e = (b >> 23u) & 255u;',
                  '    uint f = b & 0x007fffffu;',
                  '    bool neg = (b & 0x80000000u) != 0u;',
                  '    if (e == 255u && f != 0u) return 0u;',
                  '    if (e < 127u) return 0u;']
        if op=='ftou':lines+=['    if (neg) return 0u;', '    if (e >= 159u) return 0xffffffffu;']
        else:lines+=['    if (e >= 158u) return neg ? 0x80000000u : 0x7fffffffu;']
        lines+=['    uint m = f | 0x00800000u;',
                '    uint mag = e >= 150u ? (m << ((e - 150u) & 31u)) : (m >> ((150u - e) & 31u));',
                '    return '+('mag;' if op=='ftou' else 'neg ? 0u - mag : mag;'),'}']
    if icb:lines.append('static const uint4 facs_icb[%d] = { '%len(icb)+', '.join('uint4('+', '.join(f'0x{x:08x}u' for x in row)+')' for row in icb)+' };')
    for i,n in sorted(buffers.items()):lines.append(f'cbuffer facs_cb{i} : register(b{i}) {{ uint4 facs_b{i}[{n}]; }};')
    for i,(ty,dim) in sorted(textures.items()):lines.append(f'{ty}<{resource_types[i]}4> facs_t{i} : register(t{i});')
    for i in sorted(raw_buffers):lines.append(f'ByteAddressBuffer facs_t{i} : register(t{i});')
    for i,stride in sorted(structured_buffers.items()):
        if not any(j<i and v==stride for j,v in structured_buffers.items()):
            lines.append('struct facs_struct'+str(stride)+' { '+' '.join(f'uint w{j};' for j in range(stride//4))+' };')
        lines.append(f'StructuredBuffer<facs_struct{stride}> facs_t{i} : register(t{i});')
    for i,mode in sorted(samplers.items()):lines.append(f'{"SamplerComparisonState" if mode else "SamplerState"} facs_s{i} : register(s{i});')
    modifiers={0:'',1:'nointerpolation ',2:'',3:'centroid ',4:'noperspective ',5:'noperspective centroid ',6:'sample ',7:'noperspective sample '}
    for name,sigs in [('Input',inputs),('Output',outputs)]:
        if not sigs:continue
        lines+=['struct '+name+' {']
        for i,s in enumerate(sigs):
            ty=types[s['component_type']];m=sig_mask(s);prefix=modifiers[interp.get(s['register'],0)] if name=='Input' else '';lines.append(f'    {prefix}{ty+(str(len(m)) if len(m)>1 else "")} {field(i,s)} : {sem(s)};')
        lines+=['};']
    if geometry:
        typ,n=gs_primitive
        if not inputs:
            require(system_only_gs,'geometry has no vertex inputs')
            args=f'{typ} float4 facs_unused_input[{n}] : SV_Position, '
        else:args=f'{typ} Input input[{n}], '
        if no_emit_gs: lines+=['struct Output { float4 unused : SV_Position; };']
        args+=('uint facs_primitive_id : SV_PrimitiveID, ' if primitive_id else '')+('uint facs_gs_instance_id : SV_GSInstanceID, ' if gs_instance_used or instance_sig else '')+f'inout {gs_topology}<Output> facs_stream'
        if gs_instances is not None and (gs_instances>1 or gs_instance_used or instance_sig):lines.append(f'[instance({gs_instances})]')
        lines += [f'[maxvertexcount({gs_max})]',f'void main({args}) {{']
        if not explicit_gs_init:lines.append('    Output output;')
        for i in sorted(inregs):
            lines.append(f'    uint4 v{i}[{n}];')
            for k in range(n):lines.append(f'    v{i}[{k}] = 0;')
    else:lines+=['Output main('+('Input input' if inputs else '')+') {','    Output output;']
    lines += ([] if geometry else [f'    uint4 v{i} = 0;' for i in sorted(inregs)])+[f'    uint4 o{i} = 0;' for i in sorted(outregs)]+[f'    uint4 r{i} = 0;' for i in range(temps)]
    for i,n in sorted(indexable.items()):
        if explicit_gs_init:
            # Same zero policy, but FXC can see each element at declaration.
            lines.append(f'    uint4 x{i}[{n}] = {{'+', '.join(['uint4(0u, 0u, 0u, 0u)']*n)+'};')
        else:
            lines.append(f'    uint4 x{i}[{n}];')
            # Match the existing zero-initialization policy for ordinary temps.
            lines.append(f'    [unroll] for (uint facs_init{i}=0; facs_init{i}<{n}u; ++facs_init{i}) x{i}[facs_init{i}]=0;')
    for i,s in enumerate(inputs):
        if geometry:
            for k in range(gs_primitive[1]):
                value=f'input[{k}].{field(i,s)}';lines.append(f'    v{s["register"]}[{k}].{sig_mask(s)} = '+(value if s['component_type']==1 else f'asuint({value})')+';')
        else:lines.append(f'    v{s["register"]}.{sig_mask(s)} = '+(f'input.{field(i,s)}' if s['component_type']==1 else f'asuint(input.{field(i,s)})')+';')
    for lo,n,m in sorted(used_input_ranges):
        # Inputs are immutable. Initialize each entry after unpacking signature fields.
        require(sum(1 for a,count,mask_ in input_ranges if a<lo+n and lo<a+count and mask_&m)==1,'overlapping indexed input ranges')
        lines.append(f'    uint4 facs_input_range_{lo}_{m}[{n}];')
        for j in range(n):lines.append(f'    facs_input_range_{lo}_{m}[{j}] = v{lo+j};')
    if depth:lines.append('    uint4 facs_depth = 0;')
    if coverage:lines.append('    uint4 facs_coverage = 0;')
    if body:lines+=['', '    // '+ir['profile']+' instructions. uint4 registers preserve the original bits.']
    lines+=body
    if outputs and not geometry:lines+=['', '    // Write stage outputs.']
    lines+=['    '+line for line in output_lines()]+['}'];return '\n'.join(lines)+'\n'
