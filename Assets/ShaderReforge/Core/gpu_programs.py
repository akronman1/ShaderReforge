"""Read serialized shader program slots and identify their actual payloads."""
import re
import struct
from collections import Counter
from unity_reader import MAX_BLOCK, Reader, decompress
from dxbc import dxbc_view
import native_bridge

D3D11_COMPILER_PLATFORM=4
MAX_PROGRAM_BYTES=32*1024**2

class SegmentBudget:
    def __init__(self):
        self.expanded=MAX_BLOCK*2
        self.raw=MAX_BLOCK
        self.entries=131072
        self.segments=4096

    def charge(self, *, expanded=0, raw=0, entries=0, segments=0):
        self.expanded-=expanded
        self.raw-=raw
        self.entries-=entries
        self.segments-=segments
        if min(self.expanded,self.raw,self.entries,self.segments)<0:
            raise ValueError('shader program budget exceeded')

def listify(value):
    """Normalize scalar offsets in older serialized shader wrappers."""
    return value if isinstance(value,(list,tuple)) else [value]

def keywords(r,budget):
    result=[]
    for _ in range(r.count(8192)):
        size=r.count(1_000_000)
        budget[0]-=size+64
        if budget[0]<0:raise ValueError('shader keyword budget exceeded')
        result.append(r.take(size).decode('utf-8','replace'))
        r.align()
    return result

def unpack_program(raw):
    if native_bridge._transform and isinstance(raw,bytes) and len(raw)<=MAX_PROGRAM_BYTES:
        packet=native_bridge.transform(14,raw)
        if packet is not None:
            p=Reader(packet,'<')
            version,gpu=p.i32(),p.i32()
            groups=[[p.take(p.u32()).decode('utf-8','replace') for _ in range(p.u32())]
                    for _ in range(2)]
            start,length,tail=p.u32(),p.u32(),p.u32()
            return dict(header_version=version,gpu_program_type=gpu,keywords=groups[0],
                        local_keywords=groups[1],code_size=length,wrapper_tail_bytes=tail),raw[start:start+length]
    r=Reader(raw,'<');version=r.i32();gpu=r.i32();r.take(12)
    if not 201509030<=version<=209912310:raise ValueError(f'unknown program header {version}')
    if version>=201608170:r.take(4)
    budget=[1024**2]
    global_keywords=keywords(r,budget);local=[]
    if 201806140<=version<202012090:local=keywords(r,budget)
    code=r.take(r.count(len(raw)));r.align()
    return dict(header_version=version,gpu_program_type=gpu,keywords=global_keywords,local_keywords=local,code_size=len(code),wrapper_tail_bytes=len(raw)-r.pos),code

def program_blobs(shader,unity,platforms=(D3D11_COMPILER_PLATFORM,),*, budget=None):
    if budget is None:budget=SegmentBudget()
    payload=shader.get('compressedBlob',[])
    if len(payload)>MAX_BLOCK:raise ValueError('compressed shader blob size limit')
    blob=bytes(payload);plats=shader.get('platforms',[]);offs=shader.get('offsets',[]);cs=shader.get('compressedLengths',[]);us=shader.get('decompressedLengths',[])
    if not (len(plats)==len(offs)==len(cs)==len(us)):raise ValueError('inconsistent platform arrays')
    if len(plats)>128:raise ValueError('shader compiler slot limit')
    v=tuple(map(int,re.match(r'(\d+)\.(\d+)',unity).groups()));wide=v>=(2019,3)
    for p,offsets,compressed,uncompressed in zip(plats,offs,cs,us):
        if platforms is not None and int(p) not in platforms:continue
        offsets,compressed,uncompressed=map(listify,(offsets,compressed,uncompressed))
        if not len(offsets)==len(compressed)==len(uncompressed):raise ValueError('segment array mismatch')
        budget.charge(segments=len(offsets))
        for o,c,u in zip(offsets,compressed,uncompressed):
            if o<0 or c<0 or o+c>len(blob):raise ValueError('compressed range outside shader blob')
            if not 0<=u<=MAX_BLOCK:raise ValueError('shader segment size limit')
            budget.charge(expanded=u)
        segments=[decompress(blob[o:o+c],u,2) if u else b'' for o,c,u in zip(offsets,compressed,uncompressed)]
        if not segments or not segments[0]:continue
        r=Reader(segments[0],'<')
        n=r.count(budget.entries);budget.charge(entries=n)
        table_end=4+n*(12 if wide else 8)
        if table_end>len(segments[0]):raise ValueError('truncated shader program table')
        if native_bridge._transform and MAX_PROGRAM_BYTES==32*1024**2:
            header=struct.pack(f'<II{len(segments)}I',wide,len(segments),*map(len,segments))
            table=native_bridge.transform(13,header+segments[0][:table_end])
            if table is not None:
                # Charge at yield time, just like the reference iterator.
                for i,(o,ln,seg) in enumerate(struct.iter_unpack('<III',table)):
                    budget.charge(raw=ln)
                    yield int(p),i,seg,segments[seg][o:o+ln]
                continue
        for i in range(n):
            o=r.u32();ln=r.u32();seg=r.u32() if wide else 0
            if seg>=len(segments) or o+ln>len(segments[seg]):raise ValueError(f'program {i} outside segment')
            if seg==0 and o<table_end:raise ValueError(f'program {i} overlaps table')
            if ln>MAX_PROGRAM_BYTES:raise ValueError('shader program record size limit')
            budget.charge(raw=ln)
            raw=segments[seg][o:o+ln];yield int(p),i,seg,raw

def dxil_header(chunk):
    if len(chunk)<28 or chunk[8:12]!=b'DXIL':return False
    _,words,_,_,offset,size=struct.unpack_from('<6I',chunk)
    start=8+offset
    return offset>=16 and size>=4 and start+size<=4*words<=len(chunk) and chunk[start:start+4]==b'BC\xc0\xde'

def spirv_header(code):
    endian='<' if code.startswith(b'\x03\x02\x23\x07') else '>'
    if len(code)<24 or len(code)%4:return False
    _,version,_,bound,schema=struct.unpack_from(endian+'5I',code)
    if version>>16!=1 or version&255 or not bound or schema:return False
    pos=20
    for _ in range(1_000_000):
        words=struct.unpack_from(endian+'I',code,pos)[0]>>16
        if not words or pos+4*words>len(code):return False
        pos+=4*words
        if pos==len(code):return True
    return False

def smolv_header(code,start):
    if len(code)-start<=24 or code[start:start+4]!=b'LOMS':return False
    _,version,_,bound,schema,size=struct.unpack_from('<6I',code,start)
    return (version&0x00ff0000)==0x00010000 and bound>0 and schema==0 and 24<=size<=MAX_PROGRAM_BYTES and size%4==0

def vulkan_wrapper(code):
    fragments=[]
    first=len(code)
    for pos in range(4,4+8*6,8):
        if pos+8>first:break
        offset,length=struct.unpack_from('<II',code,pos)
        if not offset and not length:continue
        if offset<pos+8 or length<=24 or offset+length>len(code) or not smolv_header(code,offset):
            return False
        first=min(first,offset)
        fragments.append((offset,offset+length))
    fragments.sort()
    return bool(fragments) and all(a[1]<=b[0] for a,b in zip(fragments,fragments[1:]))

def metal_header(code):
    if len(code)<88:return False
    size=struct.unpack_from('<Q',code,16)[0]
    return 88<=size<=len(code) and all(88<=start<=size and length<=size-start
        for start,length in struct.iter_unpack('<QQ',code[24:88]) if start or length)

_FORMATS=('UNKNOWN','DXBC','DXIL','SPIRV','SPIRV_SMOLV','METAL','GLES','GLSL')

def classify(code, gpu_type=None):
    if not code:
        return 'EMPTY', b'', None
    if (native_bridge._transform and isinstance(code,bytes) and len(code)<=MAX_PROGRAM_BYTES
            and MAX_PROGRAM_BYTES==32*1024**2):
        gpu=int(gpu_type) if gpu_type in (2,3,4,5,23,24,25) else 0
        result=native_bridge.transform(15,struct.pack('<I',gpu)+code)
        if result is not None:
            kind,start,length=struct.unpack('<III',result)
            return _FORMATS[kind],code[start:start+length],start
    start=-1
    while (start:=code.find(b'DXBC',start+1,64))>=0:
        try:
            data,chunks=dxbc_view(memoryview(code)[start:])
        except ValueError:
            continue
        if any(tag=='DXIL' for tag,_ in chunks):
            if any(tag=='DXIL' and dxil_header(chunk) for tag,chunk in chunks):
                return 'DXIL',bytes(data),start
        elif any(tag in ('SHDR','SHEX') and len(chunk)>=8 and len(chunk)%4==0
                 and struct.unpack_from('<I',chunk,4)[0]==len(chunk)//4 for tag,chunk in chunks):
            return 'DXBC',bytes(data),start
    if code.startswith((b'\x03\x02\x23\x07', b'\x07\x23\x02\x03')) and spirv_header(code):
        return 'SPIRV',code,0
    if smolv_header(code,0) or (gpu_type==25 and vulkan_wrapper(code)):
        return 'SPIRV_SMOLV',code,0
    if code.startswith(b'MTLB') and metal_header(code):
        return 'METAL',code,0
    # Unity's Metal payload can prefix source with an entry point and binary header.
    if gpu_type in (23,24) and not code.startswith(b'MTLB') and b'#include <metal_stdlib>' in code[:65536]:
        return 'METAL',code,0
    try:
        payload=code.rstrip(b'\0')
        decoded=payload.decode('utf-8')
        if '\0' not in decoded and ('#version' in decoded or '#ifdef VERTEX' in decoded or '#ifdef FRAGMENT' in decoded):
            es_source=re.search(r'(?m)^\s*#version\s+(?:100\b|\d+\s+es\b)', decoded)
            return ('GLES' if es_source or gpu_type in (2,3,4,5) else 'GLSL'),payload,0
    except UnicodeDecodeError:
        pass
    return 'UNKNOWN',code,0

def parameter_indices(shader,programs):
    refs=set()
    for sub in shader.get('m_ParsedForm',{}).get('m_SubShaders',[]):
        for pa in sub.get('m_Passes',[]):
            for prog in pa.values():
                if not isinstance(prog,dict):continue
                groups=prog.get('m_PlayerSubPrograms',[])
                params=prog.get('m_ParameterBlobIndices',[])
                if not groups or len(groups)!=len(params):continue
                for group,indices in zip(groups,params):
                    if group and len(group)==len(indices) and all(
                        isinstance(entry,dict) and (entry.get('m_BlobIndex'),entry.get('m_GpuProgramType')) in programs
                        for entry in group):
                        refs.update(i for i in indices if isinstance(i,int))
    return refs

def shader_program_formats(shader,unity):
    """Inspect one shader, keeping errors local to the compiler slot."""
    formats={}
    program_types=set()
    unreadable={}
    budget=SegmentBudget()
    for platform in dict.fromkeys(shader.get('platforms',[])):
        counts=Counter()
        errors=[]
        try:
            for _,index,_,raw in program_blobs(shader,unity,(int(platform),),budget=budget):
                try:
                    header,code=unpack_program(raw)
                    fmt,_,_=classify(code,header['gpu_program_type'])
                    program_types.add((index,header['gpu_program_type']))
                    counts[fmt]+=1
                except ValueError as ex:
                    unreadable.setdefault(int(platform),{})[index]=str(ex)
        except (ValueError,TypeError,AttributeError) as ex:
            errors.append(str(ex))
        formats[int(platform)]=(counts,errors)
    parameters=parameter_indices(shader,program_types)
    for slot,records in unreadable.items():
        counts,errors=formats[slot]
        for index,error in records.items():
            if index in parameters:
                counts['PARAMETERS_UNDECODED']+=1
            else:
                counts['UNKNOWN']+=1
                if len(errors)<8:errors.append(f'Program {index}: {error}')
    return formats
