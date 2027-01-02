"""Exact desktop variant domains. No invented stages or missing combinations."""
import itertools, re, math, struct
import native_bridge
from modern_bindings import QUALIFICATION, declaration_matched
STEREO={'UNITY_SINGLE_PASS_STEREO','STEREO_INSTANCING_ON','STEREO_MULTIVIEW_ON'}
class VariantError(ValueError): pass

def require(ok, message):
    if not ok: raise VariantError(message)

def key(v):return frozenset(v['keywords_from_pass'])

def stage_table(variants, stage):
    table={}
    for v in variants:
        if v['stage']!=stage or key(v)&STEREO: continue
        k=key(v)
        require(all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',s) and s not in ('_','__') for s in k), 'unresolved or invalid keyword')
        require(v['binding_status']=='MATCHED' and len(v['candidates'])==1,'unresolved stage variant')
        if k in table:
            old=table[k]
            require(old['candidates']==v['candidates'] and old['bindings']==v['bindings'],'conflicting hardware-tier variants')
        else:table[k]=v
    require(table,'missing desktop '+stage)
    return table

def _native_groups(domain, keys, scopes, sparse):
    if not native_bridge._transform or len(keys)>64 or not 1<=len(domain)<=4096:
        return None
    names=sorted(keys)
    if any(scopes.get(k,'global') not in ('local','global') for k in names):
        return None
    bits={name:1<<i for i,name in enumerate(names)}
    local=sum(bits[k] for k in names if scopes.get(k)=='local')
    packet=bytearray(struct.pack('<IQQI',sparse,local,(1<<len(names))-1,len(domain)))
    for row in domain:
        packet.extend(struct.pack('<Q',sum(bits.get(k,0) for k in row)))
    data=native_bridge.transform(19,bytes(packet))
    if data is None:
        return None
    result=[]
    for mask,empty in struct.iter_unpack('<QB',data):
        choices=[frozenset()] if empty else []
        choices.extend(frozenset([k]) for k in names if mask & bits[k])
        result.append(('local' if mask & local else 'global',choices))
    return result


def factor_domain(domain, scopes):
    """Infer mutually exclusive groups; prove exact Cartesian equality before emitting."""
    require(domain,'empty keyword domain')
    fixed=set.intersection(*(set(k) for k in domain)); keys=set.union(*(set(k) for k in domain))-fixed
    native=_native_groups(domain,keys,scopes,False)
    if native is not None:
        return fixed,native
    edges={k:{j for j in keys-{k} if not any({k,j}<=v for v in domain)} for k in keys}
    groups=[]; remaining=set(keys)
    while remaining:
        start=min(remaining); component={start}; todo=[start]
        while todo:
            for k in edges[todo.pop()]-component:component.add(k);todo.append(k)
        require(all(component-{k}<=edges[k] for k in component),'sparse keyword domain (nonexclusive dependencies)')
        remaining-=component
        require(len({scopes.get(k,'global') for k in component})==1,'mixed local/global keyword group')
        choices=[frozenset([k]) for k in sorted(component)]
        if any(not (component&k) for k in domain):choices.insert(0,frozenset())
        groups.append((scopes.get(start,'global'),choices))
    count=1
    for _,choices in groups:count*=len(choices)
    require(count==len(domain),'sparse keyword domain (missing combinations)')
    expected={frozenset(fixed).union(*c) for c in itertools.product(*(choices for _,choices in groups))}
    require(expected==set(domain),'sparse keyword domain (missing combinations)')
    return fixed,groups

def sparse_groups(domain, scopes, limit=4096, research_default=False):
    """An explicitly partial domain: cover every observed combination, never
    coalesce co-occurring keywords. Group only pairwise exclusive same-scope
    keywords. The Cartesian excess is rejected by the emitted #error branch.
    No claim is made about Unity's runtime selection or missing bytecode.
    """
    require(domain,'empty keyword domain')
    fixed=set.intersection(*(set(k) for k in domain)); keys=set.union(*(set(k) for k in domain))-fixed
    require(not any(k.startswith('UNITY_PASS_') for k in keys),'dynamic implicit Unity pass keyword')
    groups=_native_groups(domain,keys,scopes,True)
    if groups is None:
        edges={k:{j for j in keys-{k} if scopes.get(k,'global')==scopes.get(j,'global') and not any({k,j}<=v for v in domain)} for k in keys}
        # Deterministic clique partition. A keyword appears in exactly one group.
        remaining=set(keys); groups=[]
        while remaining:
            start=min(remaining,key=lambda k:(-len(edges[k]&remaining),k)); component={start}
            for k in sorted(remaining-{start},key=lambda k:(-len(edges[k]&remaining),k)):
                if component<=edges[k]:component.add(k)
            remaining-=component
            choices=[frozenset([k]) for k in sorted(component)]
            if any(not (component&k) for k in domain):choices.insert(0,frozenset())
            groups.append((scopes.get(start,'global'),choices))
    count=1
    for _,choices in groups:count*=len(choices)
    require(count<=limit,'sparse keyword expansion exceeds limit')
    expected={frozenset(fixed).union(*c) for c in itertools.product(*(choices for _,choices in groups))}
    require(set(domain)<=expected,'sparse keyword coverage incomplete')
    # If the pragma-default combination is absent, do not import an asset
    # whose first variant necessarily hits the explicit error branch.
    if research_default:
        # Only for offline research: pick an observed representative;
        # Unity actual default selection is not qualified.
        selected=min(domain,key=lambda k:(bool(k&{'INSTANCING_ON','PROCEDURAL_INSTANCING_ON'}),len(k),tuple(sorted(k))))
        groups=[(scope,sorted(choices,key=lambda c:c!=(selected & frozenset().union(*choices)))) if not any(c&{'INSTANCING_ON','PROCEDURAL_INSTANCING_ON'} for c in choices) else (scope,choices) for scope,choices in groups]
    first=frozenset(fixed).union(*(choices[0] for _,choices in groups))
    require(first in domain,'sparse pragma-default combination absent')
    return fixed,groups,expected-set(domain)

def expanded_domain(fixed,groups):
    return {frozenset(fixed).union(*c) for c in itertools.product(*(choices for _,choices in groups))}


def scopes_from_pass(pa, variants, *, experimental_local_flags=False):
    names=pa.get('m_NameIndices',[])
    if isinstance(names,dict):names=list(names.items())
    names={int(x['second'] if isinstance(x,dict) else x[1]):str(x['first'] if isinstance(x,dict) else x[0]) for x in names}
    scopes={}
    for v in variants:
        if v['variant']<0 or key(v)&STEREO:continue
        if 'modern_group' in v:
            # Scoped to the 2022.3.22f1 Win64 fixture.
            flags=v.get('modern_keyword_flags',{})
            allowed=(0,1) if experimental_local_flags else (0,)
            require(set(flags)==set(v['keywords_from_pass']) and all(type(f) is int and f in allowed for f in flags.values()),'modern keyword scope flags not qualified')
            for k,f in flags.items():
                scope='local' if f==1 else 'global'
                require(scopes.get(k,scope)==scope,'conflicting modern keyword scope '+k)
                scopes[k]=scope
            continue
        sp=pa[v['stage']]['m_SubPrograms'][v['variant']]
        for field,scope in [('m_KeywordIndices','global'),('m_GlobalKeywordIndices','global'),('m_LocalKeywordIndices','local')]:
            for idx in sp.get(field,[]):
                k=names.get(idx)
                require(k is not None,'unresolved keyword scope')
                require(k not in scopes or scopes[k]==scope,'conflicting keyword scope '+k)
                scopes[k]=scope
    return scopes

def stage_keys(table):
    # A shared keyword stripped in one stage must not become stage-private.
    observed=set().union(*table)
    masks={frozenset(v['modern_stage_mask']) for v in table.values() if 'modern_stage_mask' in v}
    if not masks:return observed
    require(len(masks)==1 and all('modern_stage_mask' in v for v in table.values()),'inconsistent stage masks')
    mask=masks.pop()
    require(observed<=mask,'keyword outside stage mask')
    return mask

def paired_domain(variants,allow_tessellation=False):
    stages=['progVertex','progFragment']
    if allow_tessellation and any(v['stage'] in ('progHull','progDomain') for v in variants):stages+=['progHull','progDomain']
    if any(v['stage']=='progGeometry' for v in variants):stages.append('progGeometry')
    tables=[stage_table(variants,stage) for stage in stages]
    keys=[stage_keys(table) for table in tables]
    active=set().union(*(set().union(*t) for t in tables))
    keys=[k&active for k in keys]
    # For small tables marshalling costs more than the set operations.
    if max(map(len,tables))>=64:
        matched=native_bridge.match(tables,keys)
        if matched is not None:return matched
    # One observed stage must explicitly provide the complete keyword domain.
    # Its projection must equal each other stage domain. Never Cartesian-join
    # independent stage variants for which no complete pair/triple was observed.
    for i,table in enumerate(tables):
        if all(k<=keys[i] and {v&k for v in table}==set(other) for k,other in zip(keys,tables)):
            domain={v:tuple(other[v&k] for k,other in zip(keys,tables)) for v in table}
            require(len(domain)<=4096,'variant domain too large');return domain
    raise VariantError('unpaired desktop variants')


def projected_desktop_domain(variants):
    """Research-only natural join of two stage projections. This does not
    prove that a full keyword tuple existed in the original build."""
    require(variants and all(declaration_matched(v) and v['stage'] in ('progVertex','progFragment') for v in variants),'stage projection requires qualified modern VS/PS')
    a,b=(stage_table(variants,stage) for stage in ('progVertex','progFragment'))
    active=set().union(*a,*b)
    ak,bk=(stage_keys(t)&active for t in (a,b));shared=ak&bk
    require((shared or all("modern_stage_mask" in v for v in variants)) and ak-bk and bk-ak,'stage projection lacks independent shared domain')
    matched=native_bridge.match((a,b),(ak,bk),project=True)
    if matched is not None:return matched
    require({k&shared for k in a}=={k&shared for k in b},'stage projection shared domains differ')
    buckets={}
    for k,v in b.items():buckets.setdefault(k&shared,[]).append((k,v))
    domain={}
    for k,v in a.items():
        for l,w in buckets[k&shared]:
            combined=k|l
            require(combined not in domain and len(domain)<4096,'ambiguous or oversized stage projection')
            domain[combined]=(v,w)
    require({k&ak for k in domain}==set(a) and {k&bk for k in domain}==set(b),'stage projection loses source variants')
    return domain


# Research model derived from repeatable projections of the saved 2021 D3D11
# corpus. The target Unity compiler's actual expansion is NOT certified.
# Only use when explicitly requested, keep such exports out of automatic A/B.
FWDADD_KEYS=frozenset('POINT DIRECTIONAL SPOT POINT_COOKIE DIRECTIONAL_COOKIE SHADOWS_DEPTH SHADOWS_SCREEN SHADOWS_CUBE SHADOWS_SOFT SHADOWS_SHADOWMASK LIGHTMAP_SHADOW_MIXING'.split())
FWDBASE_KEYS=frozenset('DIRECTIONAL LIGHTMAP_ON DIRLIGHTMAP_COMBINED DYNAMICLIGHTMAP_ON LIGHTMAP_SHADOW_MIXING VERTEXLIGHT_ON LIGHTPROBE_SH SHADOWS_SCREEN SHADOWS_SHADOWMASK'.split())

def _fwdadd_model():
    out=set()
    for light,shadow in [('DIRECTIONAL','SHADOWS_SCREEN'),('DIRECTIONAL_COOKIE','SHADOWS_SCREEN'),('POINT','SHADOWS_CUBE'),('POINT_COOKIE','SHADOWS_CUBE'),('SPOT','SHADOWS_DEPTH')]:
        out.update((frozenset([light]),frozenset([light,shadow])))
        if shadow!='SHADOWS_SCREEN':out.add(frozenset([light,shadow,'SHADOWS_SOFT']))
    return out

def _fwdbase_model(alpha=False):
    base=[(),('LIGHTMAP_ON',),('LIGHTMAP_ON','LIGHTPROBE_SH'),('LIGHTPROBE_SH',),('LIGHTPROBE_SH','VERTEXLIGHT_ON')]
    if not alpha:base.append(('VERTEXLIGHT_ON',))
    return {frozenset(('DIRECTIONAL',)+x+y) for x in base for y in ([()] if alpha else [(),('SHADOWS_SCREEN',)])}

def native_domain(pa,domain,scopes,allow_partial=False):
    tags=pa.get('m_State',{}).get('m_Tags',{}).get('tags',[])
    if isinstance(tags,dict):tags=list(tags.items())
    mode=next((str(b).upper() for a,b in ((t.get('first',''),t.get('second','')) if isinstance(t,dict) else t for t in tags) if str(a).upper()=='LIGHTMODE'),'')
    models={'FORWARDADD':[('multi_compile_fwdadd_fullshadows',FWDADD_KEYS,_fwdadd_model())],
            'FORWARDBASE':[('multi_compile_fwdbase',FWDBASE_KEYS,_fwdbase_model()),('multi_compile_fwdbasealpha',FWDBASE_KEYS-frozenset({'SHADOWS_SCREEN','SHADOWS_SHADOWMASK'}),_fwdbase_model(True))]}
    seen=set().union(*domain)
    for pragma,universe,model in models.get(mode,[]):
        if not (universe&seen) or any(scopes.get(k,'global')!='global' for k in universe&seen):continue
        skipped=universe-seen
        expected={k for k in model if not k&skipped}
        projected={k&universe for k in domain}
        if not expected or expected!=projected:continue
        rest={k-universe for k in domain}
        try:fixed,groups=factor_domain(rest,scopes)
        except VariantError:
            if not allow_partial:continue
            try:fixed,groups,_=sparse_groups(rest,scopes,limit=131072,research_default=True)
            except VariantError:continue
        native=('native:'+pragma+':'+','.join(sorted(skipped)),sorted(expected,key=lambda k:tuple(sorted(k))))
        groups=[native]+groups
        if allow_partial and len(expected)*math.prod(len(c) for _,c in groups[1:])>131072:continue
        expanded=expanded_domain(fixed,groups)
        if expanded==set(domain) or (allow_partial and set(domain)<=expanded):return fixed,groups
    raise VariantError('native shortcut model does not cover exact observed domain')


# ShaderUtil.GetShaderVariantEntriesFiltered, Unity 2022.3.22f1 / D3D11 / Built-in.
# Each row is one real compiler keyword set for the indicated pragma and skips.
def _profile(rows):
    return {frozenset(row.split()) for row in rows.strip().splitlines()}

LIGHTING_PROFILES=(
    ('FORWARDADD','multi_compile_fwdadd_fullshadows',FWDADD_KEYS,'LIGHTMAP_SHADOW_MIXING SHADOWS_SHADOWMASK'.split(),_profile("""
DIRECTIONAL
DIRECTIONAL SHADOWS_SCREEN
DIRECTIONAL_COOKIE
DIRECTIONAL_COOKIE SHADOWS_SCREEN
POINT
POINT SHADOWS_CUBE
POINT SHADOWS_CUBE SHADOWS_SOFT
POINT_COOKIE
POINT_COOKIE SHADOWS_CUBE
POINT_COOKIE SHADOWS_CUBE SHADOWS_SOFT
SHADOWS_DEPTH SHADOWS_SOFT SPOT
SHADOWS_DEPTH SPOT
SPOT
""")),
    ('FORWARDADD','multi_compile_fwdadd_fullshadows',FWDADD_KEYS,'LIGHTMAP_SHADOW_MIXING SHADOWS_SHADOWMASK SHADOWS_SOFT'.split(),_profile("""
DIRECTIONAL
DIRECTIONAL SHADOWS_SCREEN
DIRECTIONAL_COOKIE
DIRECTIONAL_COOKIE SHADOWS_SCREEN
POINT
POINT SHADOWS_CUBE
POINT_COOKIE
POINT_COOKIE SHADOWS_CUBE
SHADOWS_DEPTH SPOT
SPOT
""")),
    ('FORWARDBASE','multi_compile_fwdbase',FWDBASE_KEYS,'DYNAMICLIGHTMAP_ON SHADOWS_SHADOWMASK'.split(),_profile("""
DIRECTIONAL
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING LIGHTPROBE_SH
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING LIGHTPROBE_SH SHADOWS_SCREEN
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING SHADOWS_SCREEN
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON LIGHTPROBE_SH
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON LIGHTPROBE_SH SHADOWS_SCREEN
DIRECTIONAL DIRLIGHTMAP_COMBINED LIGHTMAP_ON SHADOWS_SCREEN
DIRECTIONAL LIGHTMAP_ON
DIRECTIONAL LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING
DIRECTIONAL LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING LIGHTPROBE_SH
DIRECTIONAL LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING LIGHTPROBE_SH SHADOWS_SCREEN
DIRECTIONAL LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING SHADOWS_SCREEN
DIRECTIONAL LIGHTMAP_ON LIGHTPROBE_SH
DIRECTIONAL LIGHTMAP_ON LIGHTPROBE_SH SHADOWS_SCREEN
DIRECTIONAL LIGHTMAP_ON SHADOWS_SCREEN
DIRECTIONAL LIGHTMAP_SHADOW_MIXING LIGHTPROBE_SH SHADOWS_SCREEN
DIRECTIONAL LIGHTMAP_SHADOW_MIXING LIGHTPROBE_SH SHADOWS_SCREEN VERTEXLIGHT_ON
DIRECTIONAL LIGHTMAP_SHADOW_MIXING SHADOWS_SCREEN VERTEXLIGHT_ON
DIRECTIONAL LIGHTPROBE_SH
DIRECTIONAL LIGHTPROBE_SH SHADOWS_SCREEN
DIRECTIONAL LIGHTPROBE_SH SHADOWS_SCREEN VERTEXLIGHT_ON
DIRECTIONAL LIGHTPROBE_SH VERTEXLIGHT_ON
DIRECTIONAL SHADOWS_SCREEN
DIRECTIONAL SHADOWS_SCREEN VERTEXLIGHT_ON
DIRECTIONAL VERTEXLIGHT_ON
""")),
    ('FORWARDBASE','multi_compile_fwdbasealpha',(FWDBASE_KEYS-{'SHADOWS_SCREEN','SHADOWS_SHADOWMASK'}),'DIRLIGHTMAP_COMBINED DYNAMICLIGHTMAP_ON LIGHTMAP_SHADOW_MIXING'.split(),_profile("""
DIRECTIONAL
DIRECTIONAL LIGHTMAP_ON
DIRECTIONAL LIGHTMAP_ON LIGHTPROBE_SH
DIRECTIONAL LIGHTPROBE_SH
DIRECTIONAL LIGHTPROBE_SH VERTEXLIGHT_ON
""")),
    ('FORWARDBASE','multi_compile_fwdbasealpha',(FWDBASE_KEYS-{'SHADOWS_SCREEN','SHADOWS_SHADOWMASK'}),'DIRLIGHTMAP_COMBINED DYNAMICLIGHTMAP_ON LIGHTMAP_ON LIGHTMAP_SHADOW_MIXING'.split(),_profile("""
DIRECTIONAL
DIRECTIONAL LIGHTPROBE_SH
DIRECTIONAL LIGHTPROBE_SH VERTEXLIGHT_ON
""")),
)


def qualified_lighting_domain(pa, domain, scopes, allow_partial=False):
    """Use only shortcut/skip combinations enumerated by the target Editor."""
    tags=pa.get('m_State',{}).get('m_Tags',{}).get('tags',[])
    if isinstance(tags,dict):tags=list(tags.items())
    mode=next((str(b).upper() for a,b in ((t.get('first',''),t.get('second','')) if isinstance(t,dict) else t for t in tags) if str(a).upper()=='LIGHTMODE'),'')
    candidates=[]
    for light_mode,pragma,universe,skip,profile in LIGHTING_PROFILES:
        if light_mode!=mode or any(scopes.get(key,'global')!='global' for key in universe&set().union(*domain)):continue
        projected={key&universe for key in domain}
        if not projected<=profile or (not allow_partial and projected!=profile):continue
        rest={key-universe for key in domain}
        try:
            fixed,groups=factor_domain(rest,scopes)
        except VariantError:
            if not allow_partial:continue
            try:fixed,groups,_=sparse_groups(rest,scopes,limit=131072,research_default=True)
            except VariantError:continue
        descriptor='native:'+pragma+':'+','.join(sorted(skip))
        groups=[(descriptor,sorted(profile,key=lambda keys:tuple(sorted(keys))))]+groups
        if math.prod(len(choices) for _,choices in groups)>131072:continue
        expanded=expanded_domain(fixed,groups)
        if set(domain)<=expanded and (allow_partial or not expanded-set(domain)):
            candidates.append((len(expanded),fixed,groups))
    require(candidates,'no Unity-qualified lighting shortcut covers the domain')
    _,fixed,groups=min(candidates,key=lambda candidate:candidate[0])
    return fixed,groups


def coupled_keywords(domain):
    """Report identical nonconstant occurrence vectors, never alias material keys."""
    columns={}
    for k in sorted(set().union(*domain)):
        bits=tuple(k in v for v in domain)
        if not all(bits):columns.setdefault(bits,[]).append(k)
    return [names for names in columns.values() if len(names)>1]

def scoped_stage_groups(groups,domain):
    # Omitting stage-private keys from the other compiler invocation must
    # select a real row with exactly the same program and bindings.
    rows=next(iter(domain.values()))
    if len(rows)!=2 or not all('modern_stage_mask' in v for v in rows):return groups
    masks=[set(v['modern_stage_mask']) for v in rows]
    removed=[set(),set()]
    defaults=[set(),set()]
    result=[]
    for scope,choices in groups:
        keys=set().union(*choices)
        if scope in ('local','global') and not keys&{'INSTANCING_ON','PROCEDURAL_INSTANCING_ON'}:
            for i,suffix in enumerate(('vertex','fragment')):
                if not keys<=masks[i]-masks[1-i]:continue
                omit=removed[1-i]|keys
                default=defaults[1-i]|(frozenset() if frozenset() in choices else choices[0])
                if all((k-omit)|default in domain and domain[(k-omit)|default][1-i] is pair[1-i] for k,pair in domain.items()):
                    defaults[1-i]=default
                    removed[1-i]=omit
                    scope=('local_' if scope=='local' else '')+suffix
        result.append((scope,choices))
    return result

def separate_forward_lights(pa,domain,scopes,fixed,groups):
    """Keep the mandatory ForwardAdd light enum independent of shadow modes."""
    tags=pa.get('m_State',{}).get('m_Tags',{}).get('tags',[])
    if isinstance(tags,dict):tags=tags.items()
    pairs=((t['first'],t['second']) if isinstance(t,dict) else t for t in tags)
    if not any(str(k).upper()=='LIGHTMODE' and str(v).upper()=='FORWARDADD' for k,v in pairs):
        return fixed,groups
    lights=frozenset('DIRECTIONAL DIRECTIONAL_COOKIE POINT POINT_COOKIE SPOT'.split())
    if not lights<=set().union(*domain) or any(len(k&lights)!=1 for k in domain):
        return fixed,groups
    if any(scopes.get(k,'global')!='global' for k in lights):return fixed,groups
    affected=[(scope,set().union(*choices)) for scope,choices in groups if any(c&lights for c in choices)]
    if len(affected)<2 or any(scope!='global' for scope,_ in affected):return fixed,groups
    # The greedy sparse grouping can make every light optional, so Unity
    # selects no light at import. Re-factor only these mixed groups.
    rest=set().union(*(keys for _,keys in affected))-lights
    if not rest or not rest<={'SHADOWS_DEPTH','SHADOWS_SCREEN','SHADOWS_CUBE'}:return fixed,groups
    if any(len(k&rest)>1 for k in domain) or not any(not k&rest for k in domain):return fixed,groups
    remaining=[(s,g) for s,g in groups if not any(c&lights for c in g)]
    groups=[('global',[frozenset([k]) for k in sorted(lights)]),
            ('global',[frozenset()]+[frozenset([k]) for k in sorted(rest)])]+remaining
    require(math.prod(len(g) for _,g in groups)<=131072,'ForwardAdd keyword expansion exceeds limit')
    require(set(domain)<=expanded_domain(fixed,groups),'incomplete ForwardAdd keyword layout')
    return fixed,groups



def orl_vertexlight_pairs(parsed,pa,variants,domain,record):
    """Research only. ORL PBR adds VERTEXLIGHT_ON independently on the fragment stage.
    Restrict reuse to the observed lightmapped family and retain the actual PS."""
    if (record.get('missingStage')!='progVertex' or
        parsed.get('m_CustomEditorName')!='ORL.ShaderInspector.InspectorGUI' or
        parsed.get('m_Name') not in {'orels1/Standard','orels1/Standard Glass',
            'orels1/Standard Foliage','orels1/Standard AudioLink Vertex Animation'}):
        return {}
    versions=[p.get('m_DefValue[0]') for p in parsed.get('m_PropInfo',{}).get('m_Props',[])
              if p.get('m_Name')=='INTERNAL_ShaderVersion']
    tags=pa.get('m_State',{}).get('m_Tags',{}).get('tags',[])
    if isinstance(tags,dict):tags=tags.items()
    pairs=((t['first'],t['second']) if isinstance(t,dict) else t for t in tags)
    if versions!=[700] or [str(v).upper() for k,v in pairs if str(k).upper()=='LIGHTMODE']!=['FORWARDBASE']:
        return {}
    light='VERTEXLIGHT_ON'
    required={'DIRECTIONAL','LIGHTMAP_ON','DIRLIGHTMAP_COMBINED',light}
    if not required<=set(record['sharedKeywords']):return {}
    vs,ps=(stage_table(variants,name) for name in ('progVertex','progFragment'))
    vm,pm=stage_keys(vs),stage_keys(ps)
    if any(light in k and 'LIGHTMAP_ON' in k for k in vs):return {}
    recovered={}
    for state in record['unmatchedKeywords']:
        k=frozenset(state)
        base=k-{light}
        if not required<=k or base not in domain or k in domain:continue
        vertex,original=domain[base]
        fragment=ps.get(k&pm)
        if fragment is None or vertex is not vs.get(base&vm) or original is not ps.get(base&pm):continue
        if key(vertex)|key(fragment)!=k or fragment['bindings']!=original['bindings']:continue
        if any(v.get('modern_keyword_flags',{}).get(name)!=0
               for v in (vertex,fragment) for name in required&key(v)):continue
        recovered[k]=(vertex,fragment)
    return recovered


def partial_shared_domain(variants):
    """Only join complete private axes with a one-sided gap in shared states."""
    require(variants and all(v.get('modern_qualification')==QUALIFICATION and 'modern_stage_mask' in v
            and v['stage'] in ('progVertex','progFragment') for v in variants),'partial projection requires modern masks')
    a,b=(stage_table(variants,stage) for stage in ('progVertex','progFragment'))
    active=set().union(*a,*b)
    ak,bk=(stage_keys(t)&active for t in (a,b))
    shared=ak&bk
    require(shared and ak-bk and bk-ak,'independent stage axes required')
    left,right=({k&shared for k in t} for t in (a,b))
    require(left<right or right<left,'shared gaps on both stages')
    xs,ys=({k-shared for k in t} for t in (a,b))
    require(len(left)*len(xs)==len(a) and len(right)*len(ys)==len(b),'incomplete private keyword axis')
    require(len(left|right)*len(xs)*len(ys)<=4096,'oversized partial projection')
    matched={}
    holes=set()
    for common in left|right:
        for x in xs:
            for y in ys:
                key=common|x|y
                if common in left and common in right:
                    matched[key]=(a[common|x],b[common|y])
                else:holes.add(key)
    require(len(matched)>1 and set().union(*matched)==active,'partial projection loses active keywords')
    record=dict(qualification='PARTIAL_SHARED_STAGE_PROJECTION',combinedCount=len(matched),
                sharedKeywords=sorted(shared),missingStage='progVertex' if left<right else 'progFragment',
                unmatchedKeywords=sorted(sorted(k) for k in holes))
    return matched,set(matched)|holes,record


def partial_stage_domain(variants):
    # One serialized stage must cover every active keyword.
    require(all(v.get('modern_qualification')==QUALIFICATION and 'modern_stage_mask' in v
                and v['stage'] in ('progVertex','progFragment') for v in variants),
            'partial pairing requires qualified VS/PS masks')
    tables=[stage_table(variants,s) for s in ('progVertex','progFragment')]
    active=set().union(*tables[0],*tables[1])
    masks=[stage_keys(t)&active for t in tables]
    require(masks[0]<masks[1] or masks[1]<masks[0],'partial pairing requires nested stage masks')
    i=0 if masks[0]==active else 1
    full,other=tables[i],tables[1-i]
    shared=masks[1-i]
    require(shared and len(full)<=4096,'invalid partial pairing domain')
    # No smaller-stage state can disappear. Preserve the larger-stage layout
    # for the pragmas, so orphaned keywords reach the explicit error branch.
    require(set(other)<{k&shared for k in full},'partial pairing would drop both stages')
    matched={}
    missing=[]
    for k in sorted(full,key=lambda v:tuple(sorted(v))):
        if k&shared not in other:
            missing.append(sorted(k))
            continue
        pair=(full[k],other[k&shared])
        matched[k]=pair if i==0 else pair[::-1]
    require(len(matched)>1 and set().union(*matched)==active,'partial pairing loses active keywords')
    record=dict(qualification='PARTIAL_NESTED_STAGE_PROJECTION',combinedCount=len(matched),
                sharedKeywords=sorted(shared),missingStage=('progFragment' if i==0 else 'progVertex'),
                unmatchedKeywords=missing)
    return matched,set(full),record


def plan(pa, variants, allow_sparse=False, allow_native=False, *, qualified_shortcuts=False, experimental_local_flags=False, projection_records=None):
    partial=None
    try:domain=paired_domain(variants,allow_native)
    except VariantError as ex:
        if str(ex)!='unpaired desktop variants' or projection_records is None or not allow_sparse:raise
        try:domain=projected_desktop_domain(variants)
        except VariantError as failure:
            if not (allow_native and experimental_local_flags and qualified_shortcuts):raise
            if str(failure)=='stage projection shared domains differ':
                partial,domain,record=partial_shared_domain(variants)
            elif str(failure)=='stage projection lacks independent shared domain':
                partial,domain,record=partial_stage_domain(variants)
            else:raise
        else:
            record=dict(qualification='INFERRED_SHARED_STAGE_PROJECTION_NOT_ORIGINAL_PAIRS',combinedCount=len(domain))
        projection_records.append(record)
    scopes=scopes_from_pass(pa,variants,experimental_local_flags=experimental_local_flags)
    try:fixed,groups=factor_domain(domain,scopes)
    except VariantError as ex:
        if str(ex)=='mixed local/global keyword group':
            # Exclusive choices with different scopes cannot share a pragma.
            # Keep both scopes, require an observed default and guard holes.
            if not (allow_sparse and experimental_local_flags and projection_records is not None
                    and all(v.get('modern_qualification') == QUALIFICATION for v in variants)):raise
            fixed,groups,_=sparse_groups(domain,scopes)
        elif not str(ex).startswith("sparse keyword domain"):raise
        elif projection_records is not None and allow_sparse and coupled_keywords(domain):
            # Native lighting expansion can add unrelated holes for dependent local toggles.
            # Prefer the smaller proven cover, preserving #error for every absent tuple.
            try:fixed,groups,_=sparse_groups(domain,scopes,limit=131072,research_default=True)
            except VariantError as failure:
                if not (allow_native and qualified_shortcuts and str(failure)=='sparse keyword expansion exceeds limit'):raise
                fixed,groups=qualified_lighting_domain(pa,domain,scopes,allow_partial=True)
            if allow_native and qualified_shortcuts and not any(s.startswith('native:') for s,_ in groups):
                try:other=qualified_lighting_domain(pa,domain,scopes,allow_partial=True)
                except VariantError:pass
                else:
                    if len(expanded_domain(*other))<len(expanded_domain(fixed,groups)):fixed,groups=other
        elif allow_native:
            lighting=qualified_lighting_domain if qualified_shortcuts else native_domain
            try:fixed,groups=lighting(pa,domain,scopes,allow_partial=allow_sparse)
            except VariantError:
                if not allow_sparse:raise ex
                fixed,groups,_=sparse_groups(domain,scopes,limit=131072,research_default=True)
        elif allow_sparse:fixed,groups,_=sparse_groups(domain,scopes)
        else:raise
    require(not any(k.startswith('UNITY_PASS_') for k in set().union(*domain)-fixed),'dynamic implicit Unity pass keyword')
    if allow_sparse and qualified_shortcuts and projection_records is not None:
        fixed,groups=separate_forward_lights(pa,domain,scopes,fixed,groups)
    if partial is not None:
        require(domain<=expanded_domain(fixed,groups),'unmatched stage states lost from pragma layout')
        if not any(scope.startswith('native:') for scope,_ in groups):
            default=frozenset(fixed).union(*(choices[0] for _,choices in groups))
            require(default in partial,'unmatched partial stage default')
        domain=partial
    elif projection_records is not None:groups=scoped_stage_groups(groups,domain)
    return domain, fixed, groups

def directives(fixed,groups):
    result=[]
    for scope,choices in groups:
        if scope.startswith('native:'):
            _,pragma,skips=scope.split(':',2)
            result.append('#pragma '+pragma)
            if skips:result.append('#pragma skip_variants '+' '.join(skips.split(',')))
            continue
        result.append('#pragma multi_compile'+('_'+scope if scope in ('local','local_vertex','local_fragment','vertex','fragment') else '')+' '+' '.join(next(iter(k)) if k else '_' for k in choices))
        # A mandatory stage-specific enum is absent when Unity compiles
        # the opposite stage. Use its proven representative in that stage only.
        if scope.endswith(('vertex','fragment')) and frozenset() not in choices:
            other='VERTEX' if scope.endswith('fragment') else 'FRAGMENT'
            absent=' && '.join('!defined('+next(iter(k))+')' for k in choices)
            result.extend(['#if defined(SHADER_STAGE_'+other+') && '+absent,
                           '#define '+next(iter(choices[0]))+' 1','#endif'])
    for k in sorted(fixed):
        if not k.startswith('UNITY_PASS_'):result.extend(['#ifndef '+k,'#define '+k+' 1','#endif'])
    return result

def fog_snapshot(state,dynamic):
    # UnityCG deliberately undefines fog keywords in shadow/deferred/prepassbase.
    # Save the observed selector before that include, without redefining Unity's macros.
    tags=state.get('m_Tags',{});raw=tags.get('tags',[]) if isinstance(tags,dict) else []
    if isinstance(raw,dict): raw=list(raw.items())
    mode=next((str(b).upper() for a,b in ((t.get('first',''),t.get('second','')) if isinstance(t,dict) else t for t in raw) if str(a).upper()=='LIGHTMODE'),'')
    # m_Tags representations vary by serialized version; inspect the same tag layout as reconstruct.tags.
    aliases={k:'FACS_OBSERVED_'+k for k in sorted(dynamic & {'FOG_LINEAR','FOG_EXP','FOG_EXP2'})} if mode in ('SHADOWCASTER','DEFERRED','PREPASSBASE') else {}
    result=[]
    for key,alias in aliases.items():result.extend(['#if defined('+key+')','#define '+alias+' 1','#endif'])
    return result,aliases

def condition(k, dynamic, aliases=None):
    aliases=aliases or {}
    return ' && '.join(('' if n in k else '!')+'defined('+aliases.get(n,n)+')' for n in sorted(dynamic)) or '1'


def inspect_domain(parsed, variants):
    """Record exact pairs and logical constraints for later qualification. No source fabricated."""
    result=[]
    for si,sub in enumerate(parsed['m_SubShaders']):
        for pi,pa in enumerate(sub['m_Passes']):
            if pa.get('m_Type',0)!=0:continue
            row={'subshader':si,'pass':pi,'name':pa.get('m_State',{}).get('m_Name','')}
            vv=[v for v in variants if v['subshader']==si and v['pass']==pi]
            try:
                domain=paired_domain(vv);scopes=scopes_from_pass(pa,vv,experimental_local_flags=all(declaration_matched(v) for v in vv))
                keys=set().union(*domain);fixed=set.intersection(*(set(k) for k in domain));dynamic=keys-fixed
                row.update(scopes={k:scopes.get(k,'global') for k in sorted(keys)},fixed=sorted(fixed),
                           observed=[dict(keywords=sorted(k),**{n:v['candidates'][0]['sha256'] for n,v in zip(('vertex','fragment','geometry'),stages)}) for k,stages in sorted(domain.items(),key=lambda x:tuple(sorted(x[0])))],
                           implications=[{'if':a,'then':b} for a in sorted(dynamic) for b in sorted(dynamic-{a}) if all(a not in k or b in k for k in domain)],
                           exclusions=[[a,b] for a in sorted(dynamic) for b in sorted(dynamic) if a<b and not any(a in k and b in k for k in domain)])
                try:factor_domain(domain,scopes);row['status']='EXACT_CARTESIAN'
                except VariantError as ex:row.update(status='SPARSE_BLOCKED',reason=str(ex))
            except VariantError as ex:row.update(status='UNPAIRED',reason=str(ex))
            result.append(row)
    return {'scope':'Observed D3D11 non-stereo pairs, not a reconstruction of missing variants','passes':result}
