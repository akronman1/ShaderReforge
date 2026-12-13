"""Recover inline sampler bindings from RDEF and version-qualified calibration."""
import hashlib, re, struct
from dxbc import dxbc_container
from sampler_calibration import MODES, SOURCE_VERSION


def measured_modes():
    # Exact inverse of the 60 Unity 2022.3.22f1 Win64 probe results.
    # No masking: mixed axis modes, comparison and unknown bits stay blocked.
    return {f + 84*w + 512*a: '_'.join(filter(None,(name,wrap,aniso)))
            for f,name in enumerate(('Point','Linear','Trilinear'))
            for w,wrap in enumerate(('Repeat','Clamp','Mirror','MirrorOnce'))
            for a,aniso in enumerate(('', 'Aniso2','Aniso4','Aniso8','Aniso16'))}

MODERN_MODES=measured_modes()

def inline_bindings(path, expected, serialized, bindings, *, unresolved=None, calibration=None, modern=False):
    blob=path.read_bytes()
    if hashlib.sha256(blob).hexdigest()!=expected:raise ValueError('sampler DXBC hash mismatch')
    found={}
    for tag,data in dxbc_container(blob)[1]:
        if tag!='RDEF':continue
        if len(data)<28:raise ValueError('short RDEF')
        _,_,n,off,version,_,_=struct.unpack_from('<7I',data)
        # SM4/5.0 resource table; no SM5.1 register spaces.
        if version&0xffff not in (0x400,0x401,0x500):continue
        if n>4096 or off<28 or off+n*32>len(data):raise ValueError('invalid RDEF resource table')
        for i in range(n):
            no,ty,_,_,_,slot,count,_=struct.unpack_from('<8I',data,off+i*32)
            if ty!=3 or count!=1:continue
            if no>=len(data):raise ValueError('RDEF name offset out of range')
            name=data[no:data.index(b'\0',no)].decode('ascii')
            if slot in found:raise ValueError('duplicate RDEF sampler slot')
            found[slot]=name
    texture_slots={t['m_SamplerIndex'] for t in bindings.get('m_TextureParams',[]) if t['m_SamplerIndex']>=0}
    if calibration is not None:
        modes=calibration.get('mapping',{})
        if calibration.get('version')!=SOURCE_VERSION or modes.get('84')!='point_clamp' or not all(str(c) in modes for c in (85,86)) or set(modes.values())!={m.lower() for m in MODES} or len(modes)!=len(MODES):raise ValueError('incomplete source calibration evidence')
    result={};seen=set()
    for s in serialized:
        slot,code=s['bindPoint'],s['sampler']
        if type(slot) is not int or not 0<=slot<16 or slot in seen or slot in texture_slots:raise ValueError('ambiguous inline sampler slot')
        seen.add(slot)
        name=found.get(slot,'')
        if modern:
            if type(code) is not int or code not in MODERN_MODES:raise ValueError(f'unknown inline sampler s{slot} state {code}')
            mode=MODERN_MODES[code]
            if name and not re.fullmatch(r'sampler_(?:[0-9]+_)?'+mode,name,re.I):raise ValueError('modern sampler contradicts same-program RDEF')
            result[slot]=f'sampler_{slot}_{mode}'
        elif code==84 and re.fullmatch(r'sampler_(?:[0-9]+_)?point_clamp',name,re.I):
            result[slot]='facs_inline_point_clamp_s'+str(slot)
        elif calibration is not None and code in (85,86):
            mode=calibration['mapping'].get(str(code),'')
            if not re.fullmatch(r'(?:point|linear|trilinear)_(?:clamp|repeat|mirror|mirroronce)',mode):raise ValueError('invalid calibrated sampler mode')
            if name and not re.fullmatch(r'sampler_(?:[0-9]+_)?'+mode,name,re.I):raise ValueError('calibrated sampler contradicts same-program RDEF')
            result[slot]='facs_inline_'+mode+'_s'+str(slot)
        elif unresolved is not None and code in (85,86) and not name:
            # Audit only: symbolic resource identity, never an inferred filter.
            result[slot]=f'facs_unresolved_state_{code}_s{slot}'
            unresolved.append({'sha256':expected,'slot':slot,'code':code})
    return result
