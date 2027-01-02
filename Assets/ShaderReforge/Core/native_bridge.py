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


# Project export packets use little-endian u32 lengths. An unavailable
# operation leaves the original validators and diagnostic messages in charge.
_U32 = struct.Struct('<I')
_LIMIT = 64 << 20


def _text(packet, value):
    data = value.encode('utf-8')
    packet.extend(_U32.pack(len(data)))
    packet.extend(data)


def constant_reads(src, names, instancing, uniform, lightmap, sh, *, indexed=None):
    if not _transform or not src.isascii() or len(src) > _LIMIT:
        return None
    special = {}
    split, custom = {}, {}
    if indexed is not None:
        prefix, arrays, clamp, split, custom = indexed
    for kind, indices in enumerate((instancing, uniform, lightmap, sh, split, custom), 1):
        for index in indices:
            if index in special:
                return None
            special[index] = kind
    packet = bytearray()
    if indexed is not None:
        _text(packet, prefix)
    packet.extend(_U32.pack(len(names)))
    total = 0
    for index, slots in names.items():
        if type(index) is not int or not 0 <= index <= 0xffffffff:
            return None
        kind = special.get(index, 0)
        if kind:
            slots = {}
        total += len(slots)
        if total > 65536:
            return None
        packet.extend(struct.pack('<II', index, kind))
        if indexed is not None:
            if kind == 0:
                ranges = arrays.get(index, ())
                packet.extend(struct.pack('<II', index in clamp, len(ranges)))
                for start, count, name, dim in ranges:
                    if not (0 <= start <= 65536 and 0 < count <= 65536 and 0 <= dim <= 4):
                        return None
                    packet.extend(struct.pack('<III', start, count, dim))
                    _text(packet, name)
            elif kind == 5:
                packet.extend(_U32.pack(split[index]))
            elif kind == 6:
                suffix, stride, fields = custom[index]
                packet.extend(_U32.pack(stride//16))
                _text(packet, suffix)
                packet.extend(_U32.pack(len(fields)))
                for off, name, typ in fields:
                    dim = int(typ[-1]) if typ[-1].isdigit() else 1
                    packet.extend(struct.pack('<II', off, dim))
                    _text(packet, name)
        packet.extend(_U32.pack(len(slots)))
        for j, slot in slots.items():
            if len(slot) != 4 or not 0 <= j <= 0xffffffff:
                return None
            packet.extend(_U32.pack(j))
            for component in slot:
                _text(packet, component or '')
            if len(packet)+len(src) > _LIMIT:
                return None
    packet.extend(src.encode('ascii'))
    if indexed is not None:
        result = transform(21, bytes(packet))
        if result is None:
            return None
        end = 4 + _U32.unpack_from(result)[0]
        return result[4:end].decode('utf-8'), result[end:].decode('utf-8')
    result = transform(8, bytes(packet))
    return None if result is None else result.decode('utf-8')


def grouped_buffers(groups):
    if not _transform or not groups:
        return None
    packet = bytearray(_U32.pack(len(groups)))
    for cb, items in groups.items():
        _text(packet, cb)
        packet.extend(_U32.pack(len(items)))
        for off, name, typ in items:
            if type(off) is not int or not 0 <= off <= 65536:
                return None
            packet.extend(_U32.pack(off))
            _text(packet, name)
            _text(packet, typ)
            if len(packet) > _LIMIT:
                return None
    result = transform(9, bytes(packet))
    return None if result is None else result.decode('utf-8')[:-1].split('\n')


def factor_sections(selectors, sections):
    """Intern complete lines. Zero denotes a generated directive in the reply."""
    if not _transform or not 2 <= len(sections) <= 4096:
        return None
    ids = {}
    lines = [None]
    packet = bytearray(struct.pack('<II', len(sections), 0))
    rows = bytearray()
    for selector, row in zip(selectors, sections):
        for part in ((selector, *row[0]), *row[1:]):
            rows.extend(_U32.pack(len(part)))
            for line in part:
                index = ids.get(line)
                if index is None:
                    if not line.isascii() or len(packet)+len(line) > _LIMIT:
                        return None
                    index = ids[line] = len(lines)
                    lines.append(line)
                    _text(packet, line)
                rows.extend(_U32.pack(index))
            if len(rows)+len(packet) > _LIMIT:
                return None
    _U32.pack_into(packet, 4, len(ids))
    packet.extend(rows)
    reply = transform(10, bytes(packet))
    if reply is None:
        return None
    result = []
    pos = 0
    while pos < len(reply):
        index = _U32.unpack_from(reply, pos)[0]
        pos += 4
        if index:
            result.append(lines[index])
        else:
            size = _U32.unpack_from(reply, pos)[0]
            pos += 4
            result.append(reply[pos:pos+size].decode('ascii'))
            pos += size
    return result


def resource_declarations(src):
    if not _transform or not src.isascii() or len(src) > _LIMIT:
        return None
    packet = transform(11, src.encode('ascii'))
    if packet is None:
        return None
    end = _U32.unpack_from(packet)[0]
    textures, samplers = [], []
    for line in packet[4:end].decode('ascii').splitlines():
        target = textures if line[0] == 't' else samplers
        target.append(line[1:].split(' '))
    return packet[end:].decode('ascii'), textures, samplers
