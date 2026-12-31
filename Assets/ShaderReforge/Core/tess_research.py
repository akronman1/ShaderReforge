"""Bounded SM5 triangular tessellation lowering for the desktop exporter.
Lower static control-point reads into synthetic helper inputs, preserving the
original arithmetic through lift2. Explicit CP and indexed fork phases use a bounded, checked subset.
"""
from lift import require, sig_mask, sem
from lift2 import lift, operand
from dxbc import full_precision_signature
import copy

def sig(ir,output=False):
    s=full_precision_signature(ir['signatures'],'OSGN' if output else 'ISGN','OSG1' if output else 'ISG1','OSG5' if output and ir['profile'].startswith('gs_') else None)
    require(s is not None,'tessellation missing signature');return s

def signature_key(s):return (s['semantic'].upper(),s['index'],s['system_value'],s['component_type'],s['register'],s['mask'])

def check_link(a,b,raster=False):
    tab={(s['semantic'].upper(),s['index']):s for s in a}
    require(len(tab)==len(a),'duplicate tessellation producer semantic')
    for s in b:
        k=(s['semantic'].upper(),s['index'])
        if raster and k[0] in ('SV_ISFRONTFACE','SV_SAMPLEINDEX','SV_COVERAGE','SV_PRIMITIVEID'):continue
        t=tab.get(k);require(t is not None and t['component_type']==s['component_type'] and t['mask'].bit_count()>=s['mask'].bit_count(),'tessellation incompatible semantic '+str(k))

def struct(name,ss):
    lines=['struct '+name+' {']
    for i,s in enumerate(ss):
        n=len(sig_mask(s));require(n and s['component_type'] in (1,2,3),'unsupported tess signature')
        ty={1:'uint',2:'int',3:'float'}[s['component_type']]+(str(n) if n>1 else '')
        lines.append(f'    {ty} f{i} : {sem(s)};')
    return '\n'.join(lines+['};'])

def patch_signature(ir,allow_custom=False):
    ss=full_precision_signature(ir['signatures'],'PCSG','PSG1')
    require(ss is not None and (len(ss)>=4 if allow_custom else len(ss)==4),'unsupported custom patch constant signature')
    require([(s['semantic'].upper(),s['index'],s['component_type'],s['register'],s['mask']) for s in ss[:4]]==[("SV_TESSFACTOR",i,3,i,1) for i in range(3)]+[("SV_INSIDETESSFACTOR",0,3,3,1)],'unsupported patch constant layout')
    return ss

def patch_struct(name,extra=()):
    tail=struct(name,extra).splitlines()[1:-1] if extra else []
    return '\n'.join([f'struct {name} {{ float edges[3] : SV_TessFactor; float inside : SV_InsideTessFactor;']+tail+['};'])
def patch_field(i):return f'edges[{i}]' if i<3 else 'inside'

def ins_words(i):return [int(x,16) for x in i['tokens']]
def with_words(i,w):return dict(i,tokens=[f'{x:08x}' for x in w])

def helper(ir,ins,cp,outs,kind,available_patch=()):
    # Synthetic helper input signatures are ordinary uint4 values. Every
    # source lane comes from the actual original signature or system operand.
    slots={};initial=[];virtual=[]
    def slot(t,k):
        key=(t,k)
        if key in slots:return slots[key]
        v=len(slots);require(v<128,'too many tessellation helper registers');slots[key]=v
        virtual.append(dict(semantic='TEXCOORD',index=v,system_value=0,component_type=1,register=v,mask=15,read_write_mask=15))
        initial.append(f'    data.f{v} = uint4(0u,0u,0u,0u);')
        if t==25:
            j,r=k;require(0<=j<3,'control point index out of bounds')
            hits=[(i,s) for i,s in enumerate(cp) if s['register']==r];require(hits,'unknown control point register')
            for i,s in hits:
                x=f'points[{j}].f{i}';initial.append(f'    data.f{v}.{sig_mask(s)} = '+(x if s['component_type']==1 else 'asuint('+x+')')+';')
        elif t==28:
            require(kind=='domain','domain location outside DS');initial.append(f'    data.f{v}.xyz = asuint(location);')
        else:
            require(kind=='join' and k[0] in available_patch,'unwritten patch constant read');initial.append(f'    data.f{v}.x = asuint(patch.{patch_field(k[0])});')
        return v
    body=[]
    for i in ins:
        op=i['opcode'];w=ins_words(i)
        if op in (95,96,97,98,99,100):
            o,p=operand(w,1);require(o['type'] in (25,27,28) and p+(op in (96,97,99,100))==len(w),'unsupported tess input declaration');continue
        if op in (101,102,103):continue
        if op==91:raise ValueError('indexed tessellation declaration unsupported')
        if op in (53,88,89,90,104,105,106,161,162):body.append(i);continue
        require(op not in range(113,117) and op not in range(147,155),'unexpected tessellation phase declaration')
        p=1
        while w[p-1]>>31:
            require(p<len(w),'truncated tess opcode extension');p+=1
        new=w[:p]
        while p<len(w):
            start=p;o,p=operand(w,p);t=o['type'];idx=o['indices']
            if t in (25,27,28):
                require(len(idx)=={25:2,27:1,28:0}[t] and all(isinstance(x,int) for x in idx),'relative tessellation input unsupported')
                v=slot(t,tuple(idx));token=w[start];extension=w[start+1:start+2] if token>>31 else []
                token=(token&0x80000fff)|(1<<12)|(1<<20);new.extend([token]+extension+[v])
            else:
                require(t in (0,2,3,4,6,7,8,9,13),'unsupported tessellation operand type '+str(t));new.extend(w[start:p])
        require(len(new)<128,'rewritten instruction too long');new[0]=(new[0]&0x80ffffff)|(len(new)<<24);body.append(with_words(i,new))
    helper_out=copy.deepcopy(outs)
    if kind!='domain':
        for i,s in enumerate(helper_out):s.update(semantic='TEXCOORD',index=i,system_value=0)
    # The helper is an ordinary function, never an actual VS entry point.
    code=lift(dict(profile='vs_5_0',signatures={'ISGN':virtual,'OSGN':helper_out},instructions=body),semantic_fields=False)
    return code,initial,bool(virtual)

def domain_program(ir):
    require(ir['profile']=='ds_5_0','not DS SM5');cp=sig(ir);outs=sig(ir,True);pc=patch_signature(ir,True)
    require(all(x['read_write_mask']==0 for x in pc[4:]),'read custom DS patch constant unsupported')
    decl={i['opcode']:ins_words(i) for i in ir['instructions'] if i['opcode'] in (147,149)}
    require(decl=={147:[0x01001893],149:[0x01001095]},'unsupported DS triangle control point layout')
    code,init,has=helper(ir,[i for i in ir['instructions'] if i['opcode'] not in (147,149)],cp,outs,'domain')
    wrapper=[struct('FACSDomainCP',cp),patch_struct('FACSDomainPatch',pc[4:]), '[domain("tri")]', 'FACSDomainBodyOutput FACSDomain(FACSDomainPatch patch, float3 location : SV_DomainLocation, const OutputPatch<FACSDomainCP,3> points) {']
    if has:wrapper+=['    FACSDomainBodyInput data;']+init
    wrapper+=['    return FACSDomainBody('+('data' if has else '')+');','}']
    return [('FACSDomainBody',code)],'\n'.join(wrapper)+'\n'

def explicit_cp_program(body,cp,out):
    # Recognize the original simple CP phase as a sequence of typed bitwise
    # MOVs. The only relative input index must be the current CP ID.
    from lift import swizzle, mask, COMP
    temp_ids=set();written=set();lines=[];ret=False
    for i in body:
        w=ins_words(i);op=i['opcode'];require(not ret,'instructions after CP return')
        if op in (95,96,97,101,102,103,104):continue
        if op==62:
            require(len(w)==1,'invalid CP ret');ret=True;continue
        require(op==54 and not(w[0]&0x80fff800),'unsupported explicit CP instruction')
        d,p=operand(w,1);a,p=operand(w,p);require(p==len(w) and not d['modifier'] and not a['modifier'],'unsupported CP operand');dm=mask(d)
        if d['type']==0:
            require(dm=='x' and len(d['indices'])==1 and a['type']==22 and not a['indices'],'unsupported CP temporary');temp_ids.add(d['indices'][0]);continue
        require(d['type']==2 and len(d['indices'])==1 and isinstance(d['indices'][0],int),'unsupported CP destination');r=d['indices'][0]
        if a['type']==22:
            require(not a['indices'] and a['count']==1,'invalid CP ID source');values=['id']*4
        else:
            require(a['type']==1 and len(a['indices'])==2 and isinstance(a['indices'][0],tuple) and isinstance(a['indices'][1],int),'unsupported explicit CP input')
            base,rel=a['indices'][0];require(base==0 and rel['type']==0 and len(rel['indices'])==1 and rel['indices'][0] in temp_ids and swizzle(rel)=='xxxx' and not rel['modifier'],'unsupported CP relative index')
            fields={}
            for k,x in enumerate(cp):
                if x['register']!=a['indices'][1]:continue
                sm=sig_mask(x)
                for n,c in enumerate(sm):
                    e=f'points[id].f{k}'+('.'+COMP[n] if len(sm)>1 else '');fields[c]=e if x['component_type']==1 else 'asuint('+e+')'
            values=[fields.get(c) for c in swizzle(a)]
        for c in dm:
            k=COMP.index(c);require(values[k] is not None,'CP reads unavailable lane');lines.append(f'    o{r}.{c} = {values[k]};');written.add((r,c))
    require(ret and written=={(s['register'],c) for s in out for c in sig_mask(s)},'incomplete explicit CP write set')
    result=['    FACSHullOutput output;']+[f'    uint4 o{i} = 0;' for i in sorted({s['register'] for s in out})]+lines
    for i,s in enumerate(out):
        e=f'o{s["register"]}.{sig_mask(s)}';result.append(f'    output.f{i} = '+(e if s['component_type']==1 else ('asint(' if s['component_type']==2 else 'asfloat(')+e+')')+';')
    return '\n'.join(result+['    return output;'])

def indexed_hull_program(ir,cp,out,pc,header,phases,partition,topology):
    # Interpret *only* statically bounded fork address arithmetic. The data
    # values are kept as bit expressions. No guessed patch constants.
    from lift import swizzle, mask, COMP
    require([signature_key(s) for s in cp]==[signature_key(s) for s in out],'indexed explicit hull CP unsupported')
    require(all(op==115 for op,_ in phases),'indexed join unsupported')
    cbs={};decl=[]
    for i in header:
        w=ins_words(i)
        if i['opcode']==106:require(w in ([0x0100086a],[0x0100006a]),'unsupported indexed HS flags');continue
        require(i['opcode']==89,'unsupported indexed HS resource');o,p=operand(w,1);require(p==len(w) and o['type']==8 and len(o['indices'])==2 and all(isinstance(j,int) for j in o['indices']),'invalid indexed HS cbuffer');b,n=o['indices'];cbs[b]=n;decl.append(f'cbuffer facs_cb{b} : register(b{b}) {{ uint4 facs_b{b}[{n}]; }};')
    writes={}; valid={(x['register'],c) for x in pc for c in sig_mask(x)}
    for op,body in phases:
        counts=[ins_words(i) for i in body if i['opcode']==153];require(len(counts)<=1,'duplicate fork count');count=counts[0][1] if counts else 1
        require(1<=count<=32,'unsupported fork count');allowed=set();ranges=[]
        for i in body:
            w=ins_words(i)
            if i['opcode'] in (101,102,103,91):
                o,p=operand(w,1);require(o['type']==2 and len(o['indices'])==1 and isinstance(o['indices'][0],int) and o['count']==2 and o['mode']==0,'unsupported indexed HS declaration');r=o['indices'][0];m=mask(o)
                if i['opcode']==91:require(p+1==len(w) and 1<=w[p]<=32,'invalid indexed output range');ranges.append((r,w[p],m))
                else:allowed.update((r,c) for c in m)
        for instance in range(count):
            temps={};ret=False
            def values(o):
                require(not o['modifier'],'unsupported indexed HS modifier');t=o['type'];idx=o['indices']
                if t==23:require(counts and not idx,'invalid fork ID');v=[instance]*4
                elif t==4:require(not idx,'indexed HS immediate index');v=o['imm']*4 if len(o['imm'])==1 else o['imm']
                elif t==0:require(len(idx)==1 and isinstance(idx[0],int),'unsupported indexed HS temp');v=[temps.get((idx[0],c)) for c in COMP]
                elif t==8:
                    require(len(idx)==2 and all(isinstance(x,int) for x in idx) and idx[0] in cbs and idx[1]<cbs[idx[0]],'unsupported indexed HS cbuffer read');v=[f'facs_b{idx[0]}[{idx[1]}].{c}' for c in COMP]
                else:raise ValueError('unsupported indexed HS source')
                if o['count']==1:return v
                require(o['count']==2,'invalid indexed HS source width')
                return [v[COMP.index(c)] for c in swizzle(o)]
            for i in body:
                w=ins_words(i);op=i['opcode'];require(not ret,'indexed HS trailing code')
                if op in (95,101,102,103,104,91,153):continue
                if op==62:require(len(w)==1,'indexed HS ret');ret=True;continue
                require(op in (54,30,79,55,56) and not(w[0]&0x80fff800),'unsupported indexed HS instruction')
                d,p=operand(w,1);src=[]
                while p<len(w):a,p=operand(w,p);src.append(values(a))
                require(len(src)=={54:1,30:2,79:2,55:3,56:2}[op] and d['type'] in (0,2) and len(d['indices'])==1 and not d['modifier'],'invalid indexed HS operation');idx=d['indices'][0]
                if isinstance(idx,tuple):
                    base,rel=idx;v=values(rel);require(d['type']==2 and isinstance(v[0],int) and len(set(v))==1,'unknown indexed HS destination');r=base+v[0];require(any(a<=r<a+n and set(mask(d))<=set(m) for a,n,m in ranges),'indexed HS output outside declared range')
                else:r=idx
                for c in mask(d):
                    j=COMP.index(c);v=[a[j] for a in src];require(all(a is not None for a in v),'indexed HS uninitialized value')
                    if op==54:z=v[0]
                    elif op in (30,79):require(all(isinstance(a,int) for a in v),'nonconstant fork address');z=(v[0]+v[1])&0xffffffff if op==30 else (0xffffffff if v[0]<v[1] else 0)
                    elif op==55:require(isinstance(v[0],int),'nonconstant fork branch');z=v[1] if v[0] else v[2]
                    else:
                        bits=lambda a:f'0x{a:08x}u' if isinstance(a,int) else a
                        z=f'asuint(asfloat({bits(v[0])}) * asfloat({bits(v[1])}))'
                    if d['type']==0:temps[(r,c)]=z
                    else:
                        require((r,c) in allowed and (r,c) not in writes,'invalid/overlapping indexed HS write');writes[(r,c)]=z
            require(ret,'indexed HS missing ret')
    require(valid<=writes.keys(),'incomplete indexed hull patch writes')
    # Non-signature padding writes do not reach the pipeline interface.
    fields=[]
    for i,x in enumerate(pc):
        require(x['component_type']==3,'unsupported indexed patch data type');a=[]
        for c in sig_mask(x):
            v=writes[(x['register'],c)];a.append(f'asfloat(0x{v:08x}u)' if isinstance(v,int) else f'asfloat({v})')
        value=a[0] if len(a)==1 else f'float{len(a)}('+', '.join(a)+')'
        fields.append(f'    patch.{patch_field(i) if i<4 else "f"+str(i-4)} = {value};')
    code=decl+[struct('FACSHullCP',cp),patch_struct('FACSHullPatchData',pc[4:]),'FACSHullPatchData FACSHullPatch(InputPatch<FACSHullCP,3> points) {','    FACSHullPatchData patch;']+fields+['    return patch;','}', '[domain("tri")]',f'[partitioning("{partition}")]',f'[outputtopology("{topology}")]','[outputcontrolpoints(3)]','[patchconstantfunc("FACSHullPatch")]','FACSHullCP main(InputPatch<FACSHullCP,3> points, uint id : SV_OutputControlPointID) { return points[id]; }']
    return [('FACSHull','\n'.join(code)+'\n')],''

def hull_program(ir):
    require(ir['profile']=='hs_5_0','not HS SM5');cp=sig(ir);out=sig(ir,True);pc=patch_signature(ir,True)
    passthrough=[signature_key(s) for s in cp]==[signature_key(s) for s in out]
    header=[];phases=[];cur=None;decl={}
    for i in ir['instructions']:
        op=i['opcode']
        if op in (114,115,116):
            cur=[];phases.append((op,cur));continue
        if cur is not None:cur.append(i);continue
        if op in (113,147,148,149,150,151):
            require(op not in decl,'duplicate hull declaration');decl[op]=ins_words(i);continue
        require(op in (53,88,89,90,106),'unexpected hull global declaration');header.append(i)
    require(set(decl)=={113,147,148,149,150,151} and decl[113]==[0x01000071] and decl[147]==[0x01001893] and decl[148]==[0x01001894] and decl[149]==[0x01001095],'unsupported hull triangle control point layout')
    partition={1:'integer',2:'pow2',3:'fractional_odd',4:'fractional_even'}.get((decl[150][0]>>11)&7)
    topology={3:'triangle_cw',4:'triangle_ccw'}.get((decl[151][0]>>11)&7)
    require(partition and topology and phases,'unsupported hull partition/topology')
    cpbody=None
    if phases[0][0]==114:
        cpbody=explicit_cp_program(phases.pop(0)[1],cp,out)
    else:require(passthrough,'missing hull CP transform')
    require(phases and phases[0][0]==115 and all(op in (115,116) for op,_ in phases),'unsupported hull phase order')
    if len(pc)>4:
        require(cpbody is None,'custom explicit hull CP unsupported');return indexed_hull_program(ir,cp,out,pc,header,phases,partition,topology)
    code=[];calls=[];written=set();join=False
    for n,(op,body) in enumerate(phases):
        require(not join or op==116,'fork after join unsupported');join|=op==116
        indices=[]
        for i in body:
            if i['opcode'] in (153,154):raise ValueError('indexed hull phase unsupported')
            if i['opcode'] in (101,102,103):
                o,p=operand(ins_words(i),1);require(o['type']==2 and len(o['indices'])==1 and o['indices'][0] in range(4) and o['mode']==0 and o['sel']==1,'unsupported hull patch output declaration');indices.append(o['indices'][0])
        require(indices and len(set(indices))==len(indices) and not written.intersection(indices),'overlapping hull phase outputs')
        # Require a static top-level write to each output (and no other output).
        seen=set();branches=[]
        for i in body:
            require(i['name'] not in ('loop','switch','retc','break','breakc','continue','continuec'),'unsupported hull output dataflow')
            if i['name']=='if':branches.append((seen.copy(),None))
            if i['name']=='else':
                before,first=branches[-1];require(first is None,'duplicate hull else');branches[-1]=(before,seen.copy());seen=before.copy()
            if i['name']=='endif':
                before,first=branches.pop();seen &= (before if first is None else first)
            if i['opcode']<88 and i['name'] not in ('ret','retc','nop','if','else','endif','loop','endloop','switch','case','default','endswitch','break','breakc','continue','continuec'):
                w=ins_words(i);p=1
                while w[p-1]>>31:p+=1
                o,_=operand(w,p)
                if o['type']==2:
                    require(len(o['indices'])==1 and o['indices'][0] in indices,'unexpected hull phase output write')
                    if o['mode']==0 and o['sel']&1:seen.add(o['indices'][0])
        require(not branches and seen==set(indices),'unproven hull phase output initialization')
        prefix=f'FACSHullPhase{n}';src,init,has=helper(ir,header+body,cp,[pc[i] for i in indices],'join' if op==116 else 'fork',written);code.append((prefix,src))
        calls.append('    {')
        if has:calls += [f'    {prefix}Input data;']+init
        calls += [f'    {prefix}Output result = {prefix}('+('data' if has else '')+');']
        calls += [f'    patch.{patch_field(i)} = result.f{j};' for j,i in enumerate(indices)]+['    }'];written.update(indices)
    require(written==set(range(4)),'incomplete hull patch constants')
    wrapper=[struct('FACSHullCP',cp)]+([struct('FACSHullOutput',out)] if cpbody is not None else [])+[patch_struct('FACSHullPatchData'),'FACSHullPatchData FACSHullPatch(InputPatch<FACSHullCP,3> points) {','    FACSHullPatchData patch;']+calls+['    return patch;','}', '[domain("tri")]',f'[partitioning("{partition}")]',f'[outputtopology("{topology}")]','[outputcontrolpoints(3)]','[patchconstantfunc("FACSHullPatch")]',('FACSHullOutput' if cpbody is not None else 'FACSHullCP')+' FACSHull(InputPatch<FACSHullCP,3> points, uint id : SV_OutputControlPointID) { '+(cpbody if cpbody is not None else 'return points[id];')+' }']
    return code,'\n'.join(wrapper)+'\n'
