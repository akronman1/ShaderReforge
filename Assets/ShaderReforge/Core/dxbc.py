"""Validated DXBC container and lossless token IR (not a high-level decompiler)."""
import struct, collections
import native_bridge

MAX_CONTAINER = 32 * 1024**2
MAX_IR_WORDS = 1_000_000
MAX_INSTRUCTIONS = 100_000
MAX_SIGNATURE_ROWS = 16_384

def u32(data, off): return struct.unpack_from('<I',data,off)[0]
STAGES={0:'ps',1:'vs',2:'gs',3:'hs',4:'ds',5:'cs'}
# D3D10 opcodes 0..106 in their wire order. Later opcodes retain numeric identifiers.
OPCODES='add and break breakc call callc case continue continuec cut default deriv_rtx deriv_rty discard div dp2 dp3 dp4 else emit emitthencut endif endloop endswitch eq exp frc ftoi ftou ge iadd if ieq ige ilt imad imax imin imul ine ineg ishl ishr itof label ld ld_ms log loop lt mad min max customdata mov movc mul ne nop not or resinfo ret retc round_ne round_ni round_pi round_z rsq sample sample_c sample_c_lz sample_l sample_d sample_b sqrt switch sincos udiv ult uge umul umad umax umin ushr utof xor dcl_resource dcl_constant_buffer dcl_sampler dcl_index_range dcl_gs_output_primitive_topology dcl_gs_input_primitive dcl_max_output_vertex_count dcl_input dcl_input_sgv dcl_input_siv dcl_input_ps dcl_input_ps_sgv dcl_input_ps_siv dcl_output dcl_output_sgv dcl_output_siv dcl_temps dcl_indexable_temp dcl_global_flags'.split()

def dxbc_view(data):
    """Validate all spans before exposing any chunk, without copying payloads."""
    data=memoryview(data)
    if len(data)<32 or data[:4]!=b'DXBC':raise ValueError('not DXBC')
    size,n=u32(data,24),u32(data,28)
    if not 32<=size<=min(len(data),MAX_CONTAINER) or n>4096 or 32+4*n>size:raise ValueError('bad DXBC header')
    spans=[]
    for i in range(n):
        off=u32(data,32+4*i)
        if off<32+4*n or off+8>size:raise ValueError('bad chunk offset')
        ln=u32(data,off+4)
        if off+8+ln>size:raise ValueError('bad chunk size')
        spans.append((off,off+8+ln))
    ordered=sorted(spans)
    if any(a[1]>b[0] for a,b in zip(ordered,ordered[1:])):raise ValueError('overlapping chunks')
    chunks=[(bytes(data[off:off+4]).decode('ascii','replace'),data[off+8:end]) for off,end in spans]
    return data[:size],chunks

def dxbc_container(data):
    blob,chunks=dxbc_view(data)
    return bytes(blob),[(tag,bytes(chunk)) for tag,chunk in chunks]

def signature(data, tag):
    extended=tag in ('ISG1','OSG1','PSG1')
    if tag not in ('ISGN','OSGN','PCSG','OSG5') and not extended:return None
    if len(data)<8:raise ValueError('invalid signature')
    has_stream=tag=='OSG5' or extended
    n=u32(data,0);base=8;stride=32 if extended else 28 if has_stream else 24
    if n>10000 or base+stride*n>len(data):raise ValueError('invalid signature')
    out=[]
    for i in range(n):
        offset=base+stride*i
        stream=u32(data,offset) if has_stream else None
        name,idx,sys,ctype,reg,mask=struct.unpack_from('<6I',data,offset+(4 if has_stream else 0))
        if name<base+stride*n or name>=len(data):raise ValueError('invalid semantic offset')
        end=data.find(b'\0',name,name+1024)
        if end<0:raise ValueError('unterminated or oversized semantic')
        out.append(dict(semantic=data[name:end].decode('ascii','replace'),index=idx,system_value=sys,component_type=ctype,register=reg,mask=mask&255,read_write_mask=(mask>>8)&255))
        if stream is not None:out[-1]['stream']=stream
        if extended:out[-1]['min_precision']=u32(data,offset+28)
    return out

def full_precision_signature(signatures, legacy, extended, alternate=None):
    """Use legacy signature if present. New chunks are supported only if all
    elements are stream zero and default (32-bit) precision. Do not silently
    promote min-precision or multistream signatures to the legacy layout."""
    result=signatures.get(legacy)
    if result is None and alternate:result=signatures.get(alternate)
    if result is not None:return result
    result=signatures.get(extended)
    if result is None:return None
    if not all(s.get('stream')==0 and s.get('min_precision')==0 for s in result):
        raise ValueError('unsupported extended signature stream/minimum precision')
    return result

def shader_stream(data):
    """Validate container and signatures. Consumers must still check instruction lengths."""
    stream = None
    _,chunks=dxbc_view(data); report={'chunks':[{'tag':tag,'length':len(b)} for tag,b in chunks],'signatures':{},'instructions':[]}
    remaining_signatures=MAX_SIGNATURE_ROWS
    shader_seen=False
    for tag,b in chunks:
        if tag in ('ISGN','OSGN','PCSG','OSG5','ISG1','OSG1','PSG1'):
            if len(b)<8 or tag in report['signatures'] or len(b)>8*1024**2:raise ValueError('invalid signature chunk')
            remaining_signatures-=u32(b,0)
            if remaining_signatures<0:raise ValueError('signature row budget exceeded')
            report['signatures'][tag]=signature(bytes(b),tag)
        if tag=='DXIL':report['format']='DXIL'
        if tag not in ('SHDR','SHEX'):continue
        if shader_seen or len(b)<8 or len(b)%4:raise ValueError('invalid token stream')
        shader_seen=True
        ver,n=struct.unpack_from('<II',b)
        if n!=len(b)//4:raise ValueError('token count mismatch')
        if n>MAX_IR_WORDS:raise ValueError('DXBC IR word budget exceeded')
        report['format']='DXBC';report['profile']=f'{STAGES.get(ver>>16,"type"+str(ver>>16))}_{(ver>>4)&15}_{ver&15}'
        stream = b
    return report, stream


def analyze(data, *, binary_stage=None):
    report, b = shader_stream(data)
    if b is not None and binary_stage is not None:
        result = binary_stage(report, b, OPCODES)
        if result is not None:
            report['hlsl'], histogram = result
            report['opcode_histogram'] = histogram
            report['instruction_count'] = sum(histogram.values())
            return report
    if b is not None:
        n = len(b)//4
        decoded=native_bridge.instructions(b,OPCODES)
        if decoded is not None:
            report['instructions']=decoded
        else:
            _decode_words(report,b,n)
    report['instruction_count']=len(report['instructions']);report['opcode_histogram']=dict(collections.Counter(i['name'] for i in report['instructions']))
    return report


def _decode_words(report,b,n):
    i=2
    while i<n:
        if len(report['instructions'])>=MAX_INSTRUCTIONS:raise ValueError('DXBC IR instruction budget exceeded')
        token=u32(b,4*i);op=token&0x7ff;length=(token>>24)&127
        if op==53:
            if i+1>=n:raise ValueError('truncated customdata')
            length=u32(b,4*(i+1))
        if length<1 or i+length>n:raise ValueError(f'bad instruction at word {i}')
        tokens=[f'{word:08x}' for (word,) in struct.iter_unpack('<I',b[4*i:4*(i+length)])]
        report['instructions'].append({'offset_dword':i,'opcode':op,'name':OPCODES[op] if op<len(OPCODES) else f'op_{op}','tokens':tokens})
        i+=length
