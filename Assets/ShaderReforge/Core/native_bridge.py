"""Optional Rust operations. A declined operation leaves Python in charge."""
import ctypes as c
import struct
from io import BytesIO
from unity_reader import _NATIVE

_PULL=c.CFUNCTYPE(c.c_size_t,c.c_void_p,c.c_size_t)
_PUSH=c.CFUNCTYPE(c.c_int,c.c_void_p,c.c_size_t)


def _function(name,args):
    fn=getattr(_NATIVE,name,None)
    if fn:
        fn.argtypes=args
        fn.restype=c.c_int
    return fn


_lzma=_function('sr_lzma_v1',[_PULL,_PUSH,c.c_size_t,c.c_size_t,c.c_uint8,c.c_uint32])


def expand(data,start,length,size,props,dictionary,file=None):
    if not _lzma:
        return None
    sink=BytesIO() if file is None else file
    initial=sink.tell()
    errors=[]

    @_PULL
    def pull(dst,n):
        nonlocal start
        try:
            part=data[start:start+n]
            if len(part)!=n:return 0
            c.memmove(dst,part,n)
            start+=n
            return n
        except BaseException as exc:
            errors.append(exc)
            return 0

    @_PUSH
    def push(src,n):
        try:
            return int(sink.write(c.string_at(src,n))==n)
        except BaseException as exc:
            errors.append(exc)
            return 0

    if _lzma(pull,push,length,size,props,dictionary):
        return sink.getvalue() if file is None else True
    if file is not None:
        file.seek(initial)
        file.truncate()
    if errors:raise errors[0]
    return None

_transform=_function('sr_transform_v1',[c.c_uint32,c.c_char_p,c.c_size_t,_PUSH])


def transform(op,data):
    if not _transform:return None
    result=[]
    @_PUSH
    def receive(ptr,n):
        try:
            result.append(c.string_at(ptr,n))
            return 1
        except MemoryError:
            return 0
    if _transform(op,data,len(data),receive):
        return result[0]
    return None


def instructions(chunk,names):
    if not _transform:return None
    result=transform(1,bytes(chunk))
    if result is None:return None
    end=4+struct.unpack_from('<I',result)[0]
    words=result[end:].decode('ascii').split()
    return [{'offset_dword':i,'opcode':op,'name':names[op] if op<len(names) else f'op_{op}',
             'tokens':words[i-2:i-2+n]}
            for i,op,n in struct.iter_unpack('<III',memoryview(result)[4:end])]


def match(tables,scopes,project=False):
    if not _transform or any(len(t)>4096 for t in tables):return None
    active=set().union(*scopes)
    if len(active)>64:return None
    bits={name:1<<i for i,name in enumerate(active)}
    def mask(names):
        value=0
        for name in names:value|=bits[name]
        return value
    payload=bytearray(struct.pack('<I',len(tables)))
    for table,scope in zip(tables,scopes):
        payload.extend(struct.pack('<QI',mask(scope),len(table)))
        payload.extend(struct.pack(f'<{len(table)}Q',*map(mask,table)))
    result=transform(3 if project else 2,bytes(payload))
    if result is None:return None
    if project:
        a,b=(list(t.items()) for t in tables)
        return {a[i][0]|b[j][0]:(a[i][1],b[j][1]) for i,j in struct.iter_unpack('<II',result)}
    base=struct.unpack_from('<I',result)[0]
    values=[list(t.values()) for t in tables]
    rows=struct.iter_unpack('<'+'I'*len(tables),memoryview(result)[4:])
    return {k:tuple(v[i] for v,i in zip(values,row)) for k,row in zip(tables[base],rows)}


def hlsl_stage(src,prefix,tex,sam):
    if not _transform or not src.isascii():return None
    names={'Input':prefix+'Input','Output':prefix+'Output','main':prefix,'facs_icb':prefix+'ICB',
           'facs_ftou':prefix+'FToU','facs_ftoi':prefix+'FToI'}
    for stem,bindings in [('facs_t',tex),('facs_s',sam)]:
        for index,name in bindings.items():
            if name in names or name.startswith(('facs_t','facs_s','facs_cb')):return None
            names[stem+str(index)]=name
    if any(value in names for value in names.values()):return None
    parts=[struct.pack('<I',len(names))]
    for pair in names.items():
        for text in pair:
            blob=text.encode()
            parts.extend((struct.pack('<I',len(blob)),blob))
    parts.append(src.encode('ascii'))
    out=transform(4,b''.join(parts))
    return None if out is None else out.decode()


def selectors(blocks,dynamic,aliases):
    if not _transform or len(dynamic)>64 or len(blocks)>4096:return None
    names=sorted(dynamic)
    bits={k:1<<i for i,k in enumerate(names)}
    packet=bytearray(struct.pack('<II',len(blocks),len(names)))
    for k in names:
        text=(aliases or {}).get(k,k).encode()
        if b'\n' in text:return None
        packet.extend(struct.pack('<I',len(text)))
        packet.extend(text)
    for keys,_ in blocks:
        packet.extend(struct.pack('<Q',sum(bits.get(k,0) for k in keys)))
    out=transform(5,bytes(packet))
    return None if out is None else out.decode().split('\n')
