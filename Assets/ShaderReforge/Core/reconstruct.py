"""Conservative ShaderLab metadata reconstruction. Never installs an incomplete shader."""
import json, re, math

def keyword_names(pas,sp):
    """Resolve indices from the serialized pass name table; never guess a missing name."""
    names=pas.get('m_NameIndices',[])
    if isinstance(names,dict):names=list(names.items())
    by_index={int(v['second'] if isinstance(v,dict) else v[1]):str(v['first'] if isinstance(v,dict) else v[0]) for v in names}
    fields=('m_KeywordIndices','m_GlobalKeywordIndices','m_LocalKeywordIndices')
    return list(dict.fromkeys(by_index.get(i,f'#index:{i}') for f in fields for i in sp.get(f,[])))

def repair_variant_keywords(parsed, variants):
    """Read original metadata for old cached analyses without rereading the bundle."""
    result=[]
    for v in variants:
        v=dict(v)
        if v.get('variant',-1)>=0:
            pa=parsed['m_SubShaders'][v['subshader']]['m_Passes'][v['pass']]
            prog=pa[v['stage']]
            if 'modern_group' in v:
                from modern_bindings import keyword_data
                group=v['modern_group'];sp=prog['m_PlayerSubPrograms'][group][v['variant']]
                if prog['m_ParameterBlobIndices'][group][v['variant']]!=v['parameter_blob_index']:
                    raise ValueError('cached modern parameter reference mismatch')
                kw,flags=keyword_data(parsed,sp)
                if kw!=v['keywords_from_pass'] or flags!=v['modern_keyword_flags']:
                    raise ValueError('cached modern keyword mismatch')
            else:sp=prog['m_SubPrograms'][v['variant']]
            if sp.get('m_BlobIndex')!=v['blob_index'] or sp.get('m_GpuProgramType')!=v['gpu_program_type']:
                raise ValueError('cached variant does not match original metadata')
            if 'modern_group' not in v:v['keywords_from_pass']=keyword_names(pa,sp)
        result.append(v)
    return result

def quote(x):return json.dumps(str(x),ensure_ascii=False)
def num(x):
    # ShaderLab's property parser does not accept all exponent literals.
    # Keep the existing nine significant digits, expanding only exponents.
    if not math.isfinite(x):return '0 /* nonfinite */'
    from decimal import Decimal
    v=format(x,'.9g')
    return format(Decimal(v),'f') if 'e' in v.lower() else v
def tags(data):
    a=data.get('tags',[]) if isinstance(data,dict) else []
    if isinstance(a,dict): a=list(a.items())
    return 'Tags { '+ ' '.join(quote(x.get('first',''))+'='+quote(x.get('second','')) if isinstance(x,dict) else quote(x[0])+'='+quote(x[1]) for x in a)+' }' if a else ''
def drawer_attribute(a):
    """Long explicit Enum pairs exceed Unity's built-in constructor count.
    Use one ASCII argument carrying UTF-8 name/value pairs as hexadecimal.
    Original metadata remains unchanged; numeric defaults are not touched.
    """
    m=re.fullmatch(r'Enum\((.*)\)',a)
    if not m:return a
    parts=[x.strip() for x in m[1].split(',')]
    if len(parts)<=14 or len(parts)%2 or len(parts)>128:return a
    try:
        for name,value in zip(parts[::2],parts[1::2]):
            if not name or not math.isfinite(float(value)) or abs(float(value))>3.402823466e38:return a
            if any(c in name for c in '\r\n\x00'):return a
            # Unity treats numeric-only names as numeric constructor arguments.
            if re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?',name):return a
    except ValueError:return a
    payload='\x00'.join(parts).encode('utf-8').hex()
    return 'FACSLongEnum(FACS_'+payload+')'


PROPERTY_FLAGS=('HideInInspector','PerRendererData','NoScaleOffset','Normal','HDR',
                'Gamma','NonModifiableTextureData','MainTexture','MainColor')

def prop(p,*,modern=False):
    n=p.get('m_Name','');t=p.get('m_Type');v=[p.get(f'm_DefValue[{i}]',p.get(f'm_DefValue_{i}_',0.0)) for i in range(4)]
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',n):return '// unsupported property '+quote(n)
    attrs=''.join('['+drawer_attribute(a)+'] ' for a in p.get('m_Attributes',[]) if isinstance(a,str) and '\n' not in a)
    if modern:
        flags=p.get('m_Flags',0)
        if type(flags) is not int or not 0<=flags<1<<len(PROPERTY_FLAGS):
            return '// unsupported property flags '+quote(n)
        attrs+=''.join('['+label+'] ' for i,label in enumerate(PROPERTY_FLAGS)
                       if flags&(1<<i) and label not in p.get('m_Attributes',[]))
    if modern and t==5:
        import struct
        val=p.get('integer_default_bits')
        if val is None and isinstance(v[0],float) and math.isfinite(v[0]):
            val=struct.unpack('<i',struct.pack('<f',v[0]))[0]
        if type(val) is not int or not -(1<<31)<=val<(1<<31):
            return '// unavailable integer default '+quote(n)
        typ='Integer';default=str(val)
    elif t in (0,1):typ=['Color','Vector'][t];default='('+', '.join(map(num,v))+')'
    elif t==2:typ='Float';default=num(v[0])
    elif t==3:typ=f'Range({num(v[1])}, {num(v[2])})';default=num(v[0])
    elif t==4:
        tex=p.get('m_DefTexture',{});typ={2:'2D',3:'3D',4:'Cube',5:'2DArray',6:'CubeArray'}.get(tex.get('m_TexDim'))
        if modern and tex.get('m_TexDim')==1:typ='any'
        if not typ:return '// unsupported texture dimension '+quote(n)
        default=quote(tex.get('m_DefaultName',''))+' {}'
    else:return '// unsupported property type '+str(t)+' '+quote(n)
    return f'{attrs}{n} ({quote(p.get("m_Description",n))}, {typ}) = {default}'

def state(s):
    def sv(k,enum=None):
        d=s.get(k,{})
        if not isinstance(d,dict):return None
        n=d.get('name','');v=d.get('val')
        if n and n!='<noninit>':return '['+n+']'
        if v is None:return None
        return enum.get(v) if enum is not None else num(v)
    enum={'zClip':{0:'Off',1:'On'},'zWrite':{0:'Off',1:'On'},'culling':{0:'Off',1:'Front',2:'Back'},'zTest':{0:'Off',1:'Never',2:'Less',3:'Equal',4:'LEqual',5:'Greater',6:'NotEqual',7:'GEqual',8:'Always'},'alphaToMask':{0:'Off',1:'On'}}
    for key,label in [('zClip','ZClip'),('zWrite','ZWrite'),('culling','Cull'),('zTest','ZTest'),('alphaToMask','AlphaToMask')]:
        v=sv(key,enum[key]);
        if v is not None:yield label+' '+v
    a,b=sv('offsetFactor'),sv('offsetUnits')
    if a is not None and b is not None:yield f'Offset {a}, {b}'
    # Render-target state preserved in metadata, even if not expressible by this emitter.
    blend=s.get('rtBlend0',{});m={0:'Zero',1:'One',2:'DstColor',3:'SrcColor',4:'OneMinusDstColor',5:'SrcAlpha',6:'OneMinusSrcColor',7:'DstAlpha',8:'OneMinusDstAlpha',9:'SrcAlphaSaturate',10:'OneMinusSrcAlpha'}
    def bv(key,enum):
        d=blend.get(key,{});n=d.get('name');return '['+n+']' if n and n!='<noninit>' else enum.get(d.get('val'))
    src,dst,sa,da=[bv(k,m) for k in ('srcBlend','destBlend','srcBlendAlpha','destBlendAlpha')]
    if all(x is not None for x in (src,dst,sa,da)):yield f'Blend {src} {dst}, {sa} {da}'
    op={0:'Add',1:'Sub',2:'RevSub',3:'Min',4:'Max'};x,y=bv('blendOp',op),bv('blendOpAlpha',op)
    if x and y:yield f'BlendOp {x}, {y}'
    mask=blend.get('colMask',{});v=mask.get('val');n=mask.get('name')
    if n and n!='<noninit>':yield 'ColorMask ['+n+']'
    elif isinstance(v,(float,int)) and 0<=v<=15 and int(v)==v:yield 'ColorMask '+(''.join(c for bit,c in [(8,'R'),(4,'G'),(2,'B'),(1,'A')] if int(v)&bit) or '0')
    yield '// Stencil, MRT, fog and full render-state data: metadata.json (not emitted yet).'

def skeleton(shader, variants):
    parsed=shader.get('m_ParsedForm',{});name=parsed.get('m_Name') or shader.get('m_Name','Unnamed')
    lines=['// INCOMPLETE ShaderLab reconstruction. Not a compilable replacement.', '// GPU stage code and variants are separate artifacts; do not rename to .shader.', 'Shader '+quote(name),' {','  Properties {']
    modern=any('modern_group' in row for row in variants)
    lines+=['    '+prop(p,modern=modern) for p in parsed.get('m_PropInfo',{}).get('m_Props',[])];lines+=['  }']
    for si,sub in enumerate(parsed.get('m_SubShaders',[])):
        lines+=['  SubShader {','    '+tags(sub.get('m_Tags',{})),f'    LOD {sub.get("m_LOD",0)}']
        for pi,p in enumerate(sub.get('m_Passes',[])):
            if p.get('m_UseName'):lines+=['    UsePass '+quote(p['m_UseName'])];continue
            lines+=['    Pass {'];s=p.get('m_State',{});n=s.get('m_Name') or p.get('m_Name')
            if n:lines+=['      Name '+quote(n)]
            lines+=['      '+tags(s.get('m_Tags',{}))]+['      '+x for x in state(s)]
            vv=[v for v in variants if v['subshader']==si and v['pass']==pi]
            lines+=['      // '+str(len(vv))+' stage variants, see variants.json','      // TODO: pair compatible stages and reconstruct HLSLPROGRAM.','    }']
        lines+=['  }']
    if parsed.get('m_FallbackName'):lines+=['  Fallback '+quote(parsed['m_FallbackName'])]
    lines+=['}'];return '\n'.join(lines)+'\n'
