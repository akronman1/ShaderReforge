"""Preserve non-D3D programs separately from the qualified graphics pipeline."""
import hashlib
import re
import struct
import native_bridge
from dxbc import analyze, shader_stream
from gpu_programs import classify, MAX_PROGRAM_BYTES

EXT = {'GLSL':'glsl', 'GLES':'gles.glsl', 'SPIRV':'spv', 'SPIRV_SMOLV':'smolv.bin',
       'METAL':'metal.bin', 'DXIL':'dxil', 'DXBC':'dxbc'}


def save_payload(out, data, fmt):
    digest = hashlib.sha256(data).hexdigest()
    path = out/'gpu'/(digest+'.'+EXT.get(fmt,'bin'))
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        path.write_bytes(data)
    return dict(format=fmt, sha256=digest, file=path.relative_to(out).as_posix(), bytes=len(data))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def vector_compute(ir, name, variant):
    """Lift straight-line SM5 instructions one register component at a time."""
    import struct
    from lift2 import operand
    from lift import mask, swizzle, COMP

    require(not any(variant.get(k) for k in ('textures','cbs','builtinSamplers')), 'unsupported compute resources')
    inputs=variant.get('inBuffers',[])
    outputs=variant.get('outBuffers',[])
    require(len(outputs)==1 and len(inputs)<=1,'unsupported buffer count')
    resources={}
    names={name}
    for kind,items in (('t',inputs),('u',outputs)):
        for item in items:
            key=item['name']
            index=item['bindPoint']
            require(isinstance(key,str) and re.fullmatch(r'[A-Za-z_]\w{0,127}',key,re.ASCII)
                    and key not in names and type(index) is int and 0<=index<(8 if kind=='u' else 128),
                    'invalid resource name or slot')
            names.add(key)
            resources[kind]=(index,key,item.get('texDimension',-1))
    require(all(not re.fullmatch(r'sr(Thread|Lane|Shared|Value\d+)',k) for k in names),'identifier conflict')
    insts=ir['instructions']
    require(0<len(insts)<=8192 and insts[-1]['tokens']==['0100003e'],'invalid kernel termination')
    declared=set()
    registers={}
    body=[]
    decl=[]
    signature=[]
    temp_count=dispatch_mask=shared_size=stores=0
    size=None
    image=False
    def read(o, lane, ty='uint'):
        kind=o['type']
        if kind==4:
            require(not o['indices'] and o['mode']==0 and o['sel']==0,'unsupported immediate')
            bits=o['imm'][0 if len(o['imm'])==1 else lane]
            if ty=='float' and (bits==0 or 0<((bits>>23)&255)<255):
                value=repr(struct.unpack('<f',struct.pack('<I',bits))[0])+'f'
                actual='float'
            else:
                actual,value='uint',str(bits)+'u'
        else:
            c=swizzle(o)[lane]
            if kind==0:
                require(len(o['indices'])==1,'invalid register')
                k=(o['indices'][0],c)
                require(k in registers,'uninitialized component')
                actual,value=registers[k]
            elif kind==32:
                require(not o['indices'] and dispatch_mask & (1<<COMP.index(c)),'invalid dispatch component')
                actual,value='uint','srThread.'+c
            elif kind==36:
                require(not o['indices'] and c=='x' and 'lane' in declared,'missing group index')
                actual,value='uint','srLane'
            else:
                raise ValueError('unsupported source kind '+str(kind))
        if actual!=ty:value='as'+ty+'('+value+')'
        mod=o['modifier']
        require(not mod or ty=='float' or mod==1,'unsupported integer modifier')
        if mod in (2,3):value='abs('+value+')'
        if mod in (1,3):value=('(0u - '+value+')' if ty=='uint' else '(-'+value+')')
        return value

    def write(dst,ty,expr):
        require(dst['type']==0 and not dst['modifier'] and len(dst['indices'])==1
                and dst['indices'][0]<temp_count,'invalid temporary')
        # Read all lanes before committing a self-swizzled vector assignment.
        pending={}
        for c in mask(dst):
            key='srValue'+str(len(body))
            body.append(f'{ty} {key} = {expr(COMP.index(c))};')
            pending[dst['indices'][0],c]=(ty,key)
        registers.update(pending)

    def once(key):
        require(not body and key not in declared,'duplicate or late declaration')
        declared.add(key)

    binary={0:('+','float'),56:('*','float'),14:('/','float'),30:('+','uint'),
            41:('<<','uint'),85:('>>','uint'),1:('&','uint'),60:('|','uint'),87:('^','uint')}
    for inst in insts[:-1]:
        op=inst['opcode']
        w=[int(x,16) for x in inst['tokens']]
        if w==[0x0100086a]:
            once('flags')
            continue
        if w==[0x010018be]:
            require(shared_size,'barrier without group memory')
            body.append('GroupMemoryBarrierWithGroupSync();')
            continue
        pos=1
        if op==167 and w[0]>>31:
            require(w[1:3]==[0x80002302,0x199983],'unsupported structured load layout')
            pos=3
        flags=0x80000000 if pos==3 else 0x1800 if op==156 else 0
        require(w[0]==(len(w)<<24 | flags | op),'unsupported instruction modifiers')
        if op in (162,158,156):
            kind='t' if op==162 else 'u'
            once(kind)
            require(kind in resources,'missing resource metadata')
            index,key,dim=resources[kind]
            require(w[1:]==[0x107000 if kind=='t' else 0x11e000,index,0x5555 if op==156 else 4]
                    and dim==(2 if op==156 else -1),'buffer layout mismatch')
            if op==156:image=True
            resource={162:'StructuredBuffer<uint>',158:'RWStructuredBuffer<uint>',156:'RWTexture2D<float4>'}[op]
            decl.append(f'{resource} {key} : register({kind}{index});')
        elif op==95:
            if w[1:]==[0x24000]:
                once('lane')
                signature.append('uint srLane : SV_GroupIndex')
            else:
                once('thread')
                dispatch_mask=(w[1]>>4)&7
                require(dispatch_mask and w[1:]==[0x20002 | dispatch_mask<<4],'unsupported input mask')
                signature.append('uint3 srThread : SV_DispatchThreadID')
        elif op==104:
            once('temps')
            require(len(w)==2 and w[1]<=256,'invalid temporary count')
            temp_count=w[1]
        elif op==160:
            once('shared')
            require(w[1:4]==[0x11f000,0,4] and len(w)==5 and 0<w[4]<=8192,'invalid group memory')
            shared_size=w[4]
            decl.append(f'groupshared uint srShared[{shared_size}];')
        elif op==155:
            once('threads')
            size=w[1:]
            require(len(size)==3 and size==variant['threadGroupSize'] and min(size)>0
                    and size[0]*size[1]*size[2]<=1024 and size[2]<=64,'thread group mismatch')
        else:
            args=[]
            while pos<len(w):
                o,pos=operand(w,pos)
                require(all(type(i) is int for i in o['indices']),'relative operand')
                args.append(o)
            require(size and args,'missing declaration or operands')
            dst,*src=args
            if op in binary and len(src)==2:
                symbol,ty=binary[op]
                def expression(i):
                    rhs=read(src[1],i,ty)
                    if op in (41,85):rhs='('+rhs+' & 31u)'
                    return read(src[0],i,ty)+' '+symbol+' '+rhs
                write(dst,ty,expression)
            elif op==50 and len(src)==3:
                write(dst,'float',lambda i:'mad('+', '.join(read(v,i,'float') for v in src)+')')
            elif op==86 and len(src)==1:
                write(dst,'float',lambda i:'float('+read(src[0],i)+')')
            elif op==54 and len(src)==1:
                write(dst,'uint',lambda i:read(src[0],i))
            elif op in (167,168) and len(src)==3:
                index,offset,value=src
                require(read(offset,0)=='0u','nonzero byte offset')
                address=read(index,0)
                target=value if op==167 else dst
                require(not target['modifier'] and len(target['indices'])==1,'invalid resource operand')
                if target['type']==31:
                    require(shared_size and target['indices']==[0],'invalid group memory reference')
                    key='srShared'
                else:
                    kind='t' if op==167 else 'u'
                    require(kind in declared and target['type']==(7 if op==167 else 30)
                            and target['indices']==[resources[kind][0]] and (op==167 or not image),
                            'invalid structured resource')
                    key=resources[kind][1]
                if op==167:
                    require(all(swizzle(target)[COMP.index(c)]=='x' for c in mask(dst)) and len(mask(dst))==1,
                            'unsupported structured load')
                    write(dst,'uint',lambda i:f'{key}[{address}]')
                else:
                    require(mask(dst)=='x','unsupported structured store')
                    body.append(f'{key}[{address}] = {read(value,0)};')
                    stores+=target['type']==30
            elif op==164 and len(src)==2:
                index,key,_=resources['u']
                require(image and dst['type']==30 and dst['indices']==[index] and not dst['modifier']
                        and mask(dst)=='xyzw','unsupported typed store')
                coord=', '.join(read(src[0],i) for i in range(2))
                rgba=', '.join(read(src[1],i,'float') for i in range(4))
                body.append(f'{key}[uint2({coord})] = float4({rgba});')
                stores+=1
            else:
                raise ValueError('unsupported compute instruction '+str(op))
    require(stores and size and resources.keys()<=declared,'incomplete compute resources or stores')
    return '\n'.join([f'#pragma kernel {name}', '#pragma only_renderers d3d11','',
        '// Experimental recovery. Structured buffers preserve raw 32-bit values.',
        *decl,'','[numthreads('+', '.join(map(str,size))+')]',
        f'void {name}('+', '.join(signature)+')','{',*('    '+s for s in body),'}',''])



def _native_compute(ir, name, variant, stream=None):
    """Pack bounded SM5 metadata. Declined kernels retain Python diagnostics."""
    if not native_bridge._transform:
        return None
    try:
        if any(variant.get(k) for k in ('textures','cbs','builtinSamplers')):
            return None
        inputs = variant.get('inBuffers', [])
        outputs = variant.get('outBuffers', [])
        size = variant['threadGroupSize']
        rows = ir['instructions']
        if (len(inputs)>1 or len(outputs)!=1 or not isinstance(size,list) or len(size)!=3
                or (stream is None and (not 0<len(rows)<=8192 or rows[-1]['tokens']!=['0100003e']))):
            return None
        packet = bytearray()
        names = set()

        def identifier(value):
            if value in names or not re.fullmatch(r'[A-Za-z_]\w{0,127}',value,re.ASCII):
                raise ValueError('invalid identifier')
            names.add(value)
            packet.extend(struct.pack('<I',len(value)))
            packet.extend(value.encode('ascii'))

        def resource(item):
            identifier(item['name'])
            slot = item['bindPoint']
            dim = item.get('texDimension',-1)
            if type(slot) is not int or dim not in (-1,2):
                raise ValueError('unsupported resource')
            packet.extend(struct.pack('<Ii',slot,dim))

        identifier(name)
        packet.extend(struct.pack('<3I',*size))
        resource(outputs[0])
        packet.extend(struct.pack('<I',len(inputs)))
        if inputs:
            resource(inputs[0])
        if stream is not None:
            packet.extend(struct.pack('<I',0xffffffff))
            packet.extend(stream)
        else:
            packet.extend(struct.pack('<I',len(rows)-1))
        for row in rows[:-1]:
            tokens = row['tokens']
            if not 1<=len(tokens)<=127:
                return None
            packet.extend(struct.pack(f'<{len(tokens)+2}I',row['opcode'],len(tokens),
                                      *(int(token,16) for token in tokens)))
    except (ValueError,TypeError,KeyError,IndexError,struct.error,OverflowError):
        return None
    result = native_bridge.transform(16,bytes(packet))
    return None if result is None else result.decode('ascii')


def compute_source(ir, name, variant):
    """SM5 scalar uint arithmetic and stores to one 4-byte structured UAV."""
    require(ir.get('profile') == 'cs_5_0', 'requires cs_5_0')
    require(re.fullmatch(r'[A-Za-z_]\w{0,127}', name, re.ASCII), 'invalid kernel identifier')
    source = _native_compute(ir, name, variant)
    if source is not None:
        return source
    if variant.get('inBuffers') or any(inst['opcode'] in (0,14,50,56,86,156,160) for inst in ir['instructions']):
        return vector_compute(ir,name,variant)
    buffers = variant.get('outBuffers', [])
    require(len(buffers)==1 and not any(variant.get(k) for k in ('textures','inBuffers','cbs','builtinSamplers')),
            'unsupported compute resources')
    buf = buffers[0]['name']
    require(re.fullmatch(r'[A-Za-z_]\w{0,127}', buf, re.ASCII) and buf != name, 'invalid UAV identifier')
    slot = buffers[0]['bindPoint']
    require(type(slot) is int and 0 <= slot < 8, 'invalid UAV slot')
    ops = {30:'+', 41:'<<', 85:'>>', 1:'&', 60:'|', 87:'^'}
    declarations = set()
    body = []
    initialized = set()
    mask = temps = stores = 0
    size = None
    instructions = ir['instructions']
    require(0 < len(instructions) <= 8192 and instructions[-1]['tokens']==['0100003e'], 'invalid kernel termination')
    for inst in instructions[:-1]:
        op = inst['opcode']
        words = [int(x,16) for x in inst['tokens']]
        if words == [0x0100086a] and not declarations and not body:
            declarations.add(106)
            continue
        require(words[0] == (len(words)<<24 | op), 'unsupported instruction modifiers')
        args = iter(words[1:])
        def take():
            x = next(args,None)
            require(x is not None, 'incomplete instruction')
            return x
        def temp():
            i = take()
            require(i < temps, 'undeclared temporary')
            return 'srTemp'+str(i)
        def source():
            t = take()
            if t == 0x4001:
                return str(take())+'u'
            if t == 0x10000a:
                key = temp()
                require(key in initialized, 'uninitialized temporary')
                return key
            if t in (0x2000a,0x2001a,0x2002a):
                component = (t>>4)&3
                require(mask & (1<<component), 'undeclared dispatch component')
                return 'srThread.'+'xyz'[component]
            raise ValueError('unsupported scalar operand')
        if op in (158,95,104,155):
            require(not body and op not in declarations, 'unexpected declaration')
            declarations.add(op)
            if op==158:
                require([take(),take(),take()]==[0x11e000,slot,4], 'UAV slot or stride mismatch')
            elif op==95:
                token=take()
                mask=(token>>4)&7
                require(mask and token==0x20002 | (mask<<4), 'unsupported kernel input')
            elif op==104:
                temps=take()
                require(temps<=256, 'too many temporaries')
            else:
                size=[take(),take(),take()]
                x,y,z=size
                require(size==variant['threadGroupSize'] and min(size)>0 and x*y*z<=1024 and z<=64,
                        'thread group mismatch')
        elif op in ops or op==54:
            require(take()==0x100012, 'unsupported destination')
            key=temp()
            expr=source()
            if op!=54:
                rhs=source()
                if op in (41,85):
                    rhs='('+rhs+' & 31u)'
                expr+=' '+ops[op]+' '+rhs
            body.append(('' if key in initialized else 'uint ')+key+' = '+expr+';')
            initialized.add(key)
        elif op==168:
            require(158 in declarations and take()==0x11e012 and take()==slot, 'unexpected UAV store')
            index=source()
            require(source()=='0u', 'nonzero structured offset')
            body.append(f'{buf}[{index}] = {source()};')
            stores+=1
        else:
            raise ValueError('unsupported compute opcode '+str(op))
        require(next(args,None) is None,'unexpected instruction operands')
    require(size and stores, 'missing thread group or UAV store')
    require(not {buf,name} & (initialized | {'srThread'}), 'identifier conflict')
    return '\n'.join([f'#pragma kernel {name}', '#pragma only_renderers d3d11', '',
        '// Experimental DXBC recovery. Verify dispatch dimensions and buffer layout.',
        f'RWStructuredBuffer<uint> {buf} : register(u{slot});', '',
        '[numthreads('+', '.join(map(str,size))+')]',
        f'void {name}(uint3 srThread : SV_DispatchThreadID)', '{',
        *('    '+s for s in body), '}', ''])


def extract_compute(obj, folder, out, qualified):
    rows=[]
    for group in obj.get('variants',[]):
        for kernel in group.get('kernels',[]):
            for i,v in enumerate(kernel.get('uniqueVariants',[])):
                row=dict(renderer=group.get('targetRenderer'),kernel=kernel.get('name'),variant=i,
                         threadGroupSize=v.get('threadGroupSize'),status='EXTRACTED')
                rows.append(row)
                try:
                    code=v['code']
                    require(isinstance(code,(bytes,bytearray,memoryview)) and 0<len(code)<=MAX_PROGRAM_BYTES,
                            'missing or oversized kernel payload')
                    fmt,data,_=classify(bytes(code))
                    row.update(save_payload(out,data,fmt))
                    if fmt=='UNKNOWN':
                        row['status']='UNKNOWN_FORMAT'
                    if fmt!='DXBC' or not qualified or row['renderer']!=2:
                        continue
                    source=None
                    if native_bridge._transform:
                        header,stream=shader_stream(data)
                        if stream is not None and header.get('profile')=='cs_5_0':
                            source=_native_compute(header,row['kernel'],v,stream)
                    if source is None:
                        ir=analyze(data)
                        row['profile']=ir.get('profile')
                        source=compute_source(ir,row['kernel'],v)
                    else:
                        row['profile']='cs_5_0'
                    path=folder/f'kernel_{len(rows):04d}.compute'
                    path.write_text(source,encoding='utf-8',newline='\n')
                    row.update(candidate=path.relative_to(out).as_posix(),status='CANDIDATE_UNVALIDATED')
                except (ValueError,TypeError,KeyError,IndexError) as ex:
                    row.update(status='EXTRACTED_ONLY' if 'file' in row else 'ERROR',reason=str(ex))
    return rows

