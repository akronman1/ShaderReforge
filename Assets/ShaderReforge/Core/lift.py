"""Restricted native DXBC -> register-level HLSL lifter.
Only straight-line floating-point VS/PS instructions with immediate addressing.
Reject unsupported semantics instead of inventing source. Output is a standalone
stage candidate, NOT a Unity-compatible replacement shader.
"""
import re

class Unsupported(ValueError): pass
COMP='xyzw'

def require(ok,msg):
    if not ok: raise Unsupported(msg)

def operand(words,pos):
    require(pos<len(words),'truncated operand');t=words[pos];pos+=1
    count=t&3;mode=(t>>2)&3;typ=(t>>12)&255;dim=(t>>20)&3;modifier=0
    if t>>31:
        require(pos<len(words),'truncated extended operand');ex=words[pos];pos+=1
        require((ex&63)==1 and not (ex>>31) and (ex&~0x3fc1)==0,'unsupported extended operand');modifier=(ex>>6)&255
        require(modifier in (0,1,2,3),'unsupported source modifier')
    indices=[]
    for i in range(dim):
        require(((t>>(22+3*i))&7)==0,'relative/64-bit operand index')
        require(pos<len(words),'truncated operand index');indices.append(words[pos]);pos+=1
    imm=[]
    if typ==4:
        require(count in (1,2),'unsupported immediate size');n=1 if count==1 else 4
        require(pos+n<=len(words),'truncated immediate');imm=words[pos:pos+n];pos+=n
    return {'type':typ,'indices':indices,'count':count,'mode':mode,'sel':(t>>4)&255,'modifier':modifier,'imm':imm},pos

def mask(o):
    require(o['count']==2 and o['mode']==0 and 0<o['sel']<16,'destination is not a four-component write mask')
    return ''.join(c for i,c in enumerate(COMP) if o['sel']&(1<<i))

def swizzle(o):
    require(o['count']==2,'source is not a four-component operand')
    if o['mode']==1:return ''.join(COMP[(o['sel']>>(2*i))&3] for i in range(4))
    if o['mode']==2:return COMP[o['sel']&3]*4
    raise Unsupported('masked source operand')

def sem(sig):
    name=sig['semantic'];i=sig['index'];require(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',name) is not None,'bad semantic')
    return name+str(i) if i or not name.upper().startswith('SV_') or name.upper()=='SV_TARGET' else name

def field_type(m):return 'float' if len(m)==1 else 'float'+str(len(m))
def sig_mask(s):return ''.join(c for i,c in enumerate(COMP) if s['mask']&(1<<i))

def lift(ir):
    require(ir.get('profile') in ('vs_4_0','vs_4_1','vs_5_0','ps_4_0','ps_4_1','ps_5_0'),'unsupported profile')
    inputs=ir['signatures'].get('ISGN');outputs=ir['signatures'].get('OSGN')
    require(inputs is not None and outputs is not None and outputs,'missing legacy input/output signature')
    for sig in inputs+outputs:
        require(sig['component_type']==3 and sig['register']<128 and sig_mask(sig),'non-float/special signature')
    inregs={s['register'] for s in inputs};outregs={s['register'] for s in outputs};temps=0;buffers={};textures={};samplers=set();body=[];seen_ret=False;decl_done=False
    def reg(o):
        typ=o['type'];idx=o['indices']
        if typ in (0,1,2):
            require(len(idx)==1,'register arity');i=idx[0];require(i in (range(temps) if typ==0 else inregs if typ==1 else outregs),'undeclared register');return 'rvo'[typ]+str(i)
        if typ==8:
            require(len(idx)==2 and idx[0] in buffers and idx[1]<buffers[idx[0]],'undeclared cbuffer element');return f'facs_b{idx[0]}[{idx[1]}]'
        raise Unsupported('unsupported register type '+str(typ))
    def source(o):
        if o['type']==4:
            vals=[f'asfloat(0x{x:08x}u)' for x in o['imm']]
            expr='float4('+', '.join(vals*4 if len(vals)==1 else vals)+')'
            if o['count']==2:
                if o['mode']==0:require(o['sel']==0,'unsupported immediate selection mask')
                else:expr+='.'+swizzle(o)
        else:expr=reg(o)+'.'+swizzle(o)
        if o['modifier'] in (2,3):expr='abs('+expr+')'
        if o['modifier'] in (1,3):expr='-('+expr+')'
        return expr
    def operands(w,n):
        result=[];pos=1
        for _ in range(n):o,pos=operand(w,pos);result.append(o)
        require(pos==len(w),'unrecognized trailing instruction data');return result
    for ins in ir['instructions']:
        op=ins['name'];w=[int(x,16) for x in ins['tokens']];token=w[0]
        require(not seen_ret,'instructions after ret')
        if op.startswith('dcl_'):
            require(not decl_done,'declaration after executable instruction')
            require(not (token>>31),'extended declaration')
            if op=='dcl_temps':require(len(w)==2 and w[1]<4096,'invalid temp count');temps=w[1]
            elif op=='dcl_constant_buffer':
                o,pos=operand(w,1);idx=o['indices'];require(pos==len(w) and o['type']==8 and len(idx)==2 and 0<idx[1]<=4096,'unsupported constant buffer');buffers[idx[0]]=idx[1]
            elif op=='dcl_resource':
                o,pos=operand(w,1);dim=(token>>11)&31
                require(o['type']==7 and len(o['indices'])==1 and pos+1==len(w) and w[pos]==0x5555 and dim in (2,3,5,6),'unsupported resource declaration');textures[o['indices'][0]]={2:('Texture1D',1),3:('Texture2D',2),5:('Texture3D',3),6:('TextureCube',3)}[dim]
            elif op=='dcl_sampler':
                o,pos=operand(w,1);require(o['type']==6 and len(o['indices'])==1 and pos==len(w) and ((token>>11)&15)==0,'unsupported sampler');samplers.add(o['indices'][0])
            elif op in ('dcl_input','dcl_input_siv','dcl_output','dcl_output_siv','dcl_input_ps','dcl_input_ps_siv'):
                o,pos=operand(w,1);require(len(o['indices'])==1 and o['type'] in (1,2),'unsupported input/output declaration');require(o['indices'][0] in (inregs if o['type']==1 else outregs),'declaration missing signature')
                if op.startswith('dcl_input_ps'):require(((token>>11)&15) in (0,2),'non-default pixel interpolation')
            elif op=='dcl_global_flags':require(((token>>11)&0x1fff) in (0,1),'unsupported global flags')
            else:raise Unsupported('unsupported '+op)
            continue
        decl_done=True
        if op=='ret':require(len(w)==1,'invalid ret');seen_ret=True;continue
        if op=='nop':continue
        require((token&0x80ffd800)==0 or (token&0x80ffd800)==0x2000,'unsupported opcode modifier')
        arity={'mov':1,'add':2,'mul':2,'div':2,'min':2,'max':2,'mad':3,'dp2':2,'dp3':2,'dp4':2,'sqrt':1,'rsq':1,'exp':1,'log':1,'frc':1,'round_ne':1,'round_ni':1,'round_pi':1,'round_z':1,'deriv_rtx':1,'deriv_rty':1,'sample':4,'sample_l':5}.get(op)
        # Sample operands: destination, coordinate, texture, sampler [, LOD].
        if op in ('sample','sample_l'):
            a=operands(w,4 if op=='sample' else 5);dst,coord,tex,samp=a[:4]
            require(tex['type']==7 and len(tex['indices'])==1 and tex['indices'][0] in textures and samp['type']==6 and len(samp['indices'])==1 and samp['indices'][0] in samplers,'undeclared sampler/texture')
            ti=tex['indices'][0];si=samp['indices'][0];dim=textures[ti][1];coords='('+source(coord)+').'+COMP[:dim]
            expr=f'facs_t{ti}.'+('Sample' if op=='sample' else 'SampleLevel')+f'(facs_s{si}, {coords}'+(')' if op=='sample' else ', ('+source(a[4])+').x)')
            expr='('+expr+').'+swizzle(tex)
        else:
            require(arity is not None,'unsupported instruction '+op);a=operands(w,arity+1);dst=a[0];s=[source(o) for o in a[1:]]
            if op=='mov':expr=s[0]
            elif op in ('add','mul','div'):expr='('+s[0]+' '+{'add':'+','mul':'*','div':'/'}[op]+' '+s[1]+')'
            elif op in ('dp2','dp3','dp4'):
                n=int(op[-1]);d=f'dot(({s[0]}).{COMP[:n]}, ({s[1]}).{COMP[:n]})';expr=f'({d}).xxxx'
            else:
                fun={'exp':'exp2','log':'log2','frc':'frac','round_ne':'round','round_ni':'floor','round_pi':'ceil','round_z':'trunc','deriv_rtx':'ddx','deriv_rty':'ddy'}.get(op,op);expr=fun+'('+', '.join(s)+')'
        require(dst['type'] in (0,2) and dst['modifier']==0,'unsupported destination');m=mask(dst)
        if token&0x2000:expr='saturate('+expr+')'
        body.append(f'    {reg(dst)}.{m} = ({expr}).{m};')
    require(seen_ret,'no return instruction')
    lines=['// Native restricted DXBC lift. Candidate, not validated or Unity-bound.', '// Register bindings refer to the original DXBC; Unity names are in metadata.json.']
    for i,n in sorted(buffers.items()):lines.append(f'cbuffer facs_cb{i} : register(b{i}) {{ float4 facs_b{i}[{n}]; }};')
    for i,(typ,dim) in sorted(textures.items()):lines.append(f'{typ}<float4> facs_t{i} : register(t{i});')
    for i in sorted(samplers):lines.append(f'SamplerState facs_s{i} : register(s{i});')
    for name,sigs in [('Input',inputs),('Output',outputs)]:
        if not sigs:continue
        lines+=['struct '+name+' {']+[f'    {field_type(sig_mask(s))} f{i} : {sem(s)};' for i,s in enumerate(sigs)]+['};']
    lines+=['Output main('+('Input input' if inputs else '')+') {','    Output output;']
    lines += [f'    float4 v{i} = 0;' for i in sorted(inregs)]+[f'    float4 o{i} = 0;' for i in sorted(outregs)]+[f'    float4 r{i} = 0;' for i in range(temps)]
    lines += [f'    v{s["register"]}.{sig_mask(s)} = input.f{i};' for i,s in enumerate(inputs)]+body
    lines += [f'    output.f{i} = o{s["register"]}.{sig_mask(s)};' for i,s in enumerate(outputs)]+['    return output;','}']
    return '\n'.join(lines)+'\n'
