"""Read-only UnityFS and embedded type trees. Native path: formats 17, 21, 22; optional UnityPy fallback."""
import os, struct, lzma, json
from contextlib import contextmanager, ExitStack
from pathlib import Path

MAX_BYTES = 2 * 1024**3
MAX_METADATA = 128 * 1024**2
MAX_BLOCK = 256 * 1024**2
MAX_TREE_NODES = 200_000
MAX_OBJECTS = 500_000
MAX_VALUE_DEPTH = 96
MAX_SHADER_NAME_SCAN = 5_000_000  # bounded visits, no materialized metadata

class DecodeBudget:
    """Conservative per-object quotas for work, Python values and payload copies."""
    def __init__(self):
        self.values = 1_000_000
        self.heap = 96 * 1024**2
        self.payload = MAX_BLOCK

    def charge(self, values=0, heap=0, payload=0):
        self.values -= values
        self.heap -= heap
        self.payload -= payload
        if min(self.values, self.heap, self.payload) < 0:
            raise ValueError('object decoding budget exceeded')

class Reader:
    def __init__(self, data, endian='>'):
        self.data, self.pos, self.endian = data, 0, endian
    def take(self, n):
        if n < 0 or self.pos+n > len(self.data): raise ValueError('truncated data')
        out = self.data[self.pos:self.pos+n]; self.pos += n; return out
    def skip(self,n):
        if n<0 or self.pos+n>len(self.data):raise ValueError('truncated data')
        self.pos+=n
    def read(self, fmt): return struct.unpack(self.endian+fmt, self.take(struct.calcsize(fmt)))[0]
    def u32(self): return self.read('I')
    def i32(self): return self.read('i')
    def cstring(self):
        end = self.data.find(b'\0', self.pos, self.pos+65536)
        if end < 0: raise ValueError('unterminated string')
        return self.take(end-self.pos+1)[:-1].decode('utf-8', 'replace')
    def align(self, n=4): self.skip((-self.pos)%n)
    def count(self, limit=2_000_000):
        n=self.i32()
        if not 0 <= n <= limit: raise ValueError(f'array length out of range: {n}')
        return n

def _load_native():
    path=os.environ.get('SHADERREFORGE_NATIVE')
    if not path or os.name!='nt' or not Path(path).is_absolute():
        return None
    import ctypes as c
    if c.sizeof(c.c_void_p)!=8:return None
    try:
        lib=c.CDLL(path)
        lib.sr_lz4_v1.argtypes=[c.c_char_p,c.c_size_t,c.c_void_p,c.c_size_t]
        lib.sr_lz4_v1.restype=c.c_int
        lib.sr_skip_v1.argtypes=[c.c_char_p,c.c_size_t,c.c_void_p,c.c_size_t,c.c_size_t,c.c_uint32]
        lib.sr_skip_v1.restype=c.c_uint64
        return lib
    except (OSError,AttributeError):
        return None


_NATIVE=_load_native()


def decompress_lz4_block(data,size):
    if _NATIVE and isinstance(data,bytes) and 0<size<=64*1024**2:
        import ctypes
        out=ctypes.create_string_buffer(size)
        if _NATIVE.sr_lz4_v1(data,len(data),out,size):
            return out.raw
        del out
    return _python_lz4(data,size)


def _python_lz4(data, size):
    """Raw LZ4 block decoder (no frame header or external dictionary).
    Bounded by declared uncompressed size; forward overlapping match copies.
    """
    if not 0 <= size <= MAX_BYTES: raise ValueError('decompression limit')
    pos=0; out=bytearray(); end=len(data)
    def length(n):
        nonlocal pos
        if n==15:
            while True:
                if pos>=end: raise ValueError('truncated LZ4 length')
                b=data[pos];pos+=1;n+=b
                if n>size: raise ValueError('LZ4 output overflow')
                if b!=255:break
        return n
    while pos<end:
        token=data[pos];pos+=1
        count=length(token>>4)
        if count>end-pos or count>size-len(out):raise ValueError('invalid LZ4 literal length')
        out.extend(data[pos:pos+count]);pos+=count
        if pos==end:
            if len(out)!=size:raise ValueError('LZ4 size mismatch')
            return bytes(out)
        if pos+2>end:raise ValueError('truncated LZ4 offset')
        off=data[pos]|(data[pos+1]<<8);pos+=2
        if not 0<off<=len(out):raise ValueError('invalid LZ4 offset')
        count=length(token&15)+4
        if count>size-len(out):raise ValueError('LZ4 output overflow')
        # A match may overlap itself: copy its initial period, then repeat.
        if count<=off:out.extend(out[len(out)-off:len(out)-off+count])
        else:
            seed=out[-off:];copies,tail=divmod(count,off)
            # Bound temporary allocations even for long repeated strings.
            batch=max(1,65536//off)
            while copies:
                n=min(copies,batch);out.extend(seed*n);copies-=n
            out.extend(seed[:tail])
    raise ValueError('missing final LZ4 literal sequence')

def decompress(data, size, mode):
    if not 0 <= size <= MAX_BYTES: raise ValueError('decompression limit')
    if mode == 0: out = data
    elif mode in (2,3): out=decompress_lz4_block(data,size)
    elif mode == 1:
        if len(data)<5: raise ValueError('invalid LZMA header')
        p=data[0]; dictionary=int.from_bytes(data[1:5], 'little')
        if p>=225 or dictionary>MAX_BLOCK: raise ValueError('invalid LZMA properties')
        if _NATIVE:
            from native_bridge import expand
            result=expand(data,5,len(data)-5,size,p,dictionary)
            if result is not None:return result
        dec=lzma.LZMADecompressor(format=lzma.FORMAT_RAW,filters=[dict(id=lzma.FILTER_LZMA1,dict_size=dictionary,lc=p%9,lp=(p//9)%5,pb=p//45)])
        out=dec.decompress(data[5:], max_length=size+1)
    else: raise ValueError(f'unsupported compression {mode}')
    if len(out)!=size: raise ValueError(f'decompression size mismatch {len(out)} != {size}')
    return out

LZMA_CHUNK = 1024**2

class DiskBlock:
    """Slice interface over a bounded temporary expanded UnityFS block."""
    def __init__(self, file, size):
        self.file, self.size = file, size
    def __getitem__(self, key):
        if not isinstance(key, slice) or key.step not in (None, 1):
            raise ValueError('unsupported block access')
        a, b, _ = key.indices(self.size)
        self.file.seek(a)
        result = self.file.read(max(0, b-a))
        if len(result) != max(0, b-a): raise ValueError('truncated temporary block')
        return result

def spool_lzma(data, offset, compressed_size, size, file):
    """Expand a raw LZMA block in bounded chunks, without copying its input."""
    if not 0 < size <= MAX_BYTES or compressed_size < 5 or offset < 0 or offset+compressed_size > len(data):
        raise ValueError('invalid LZMA extent')
    header = data[offset:offset+5]
    p = header[0]; dictionary = int.from_bytes(header[1:5], 'little')
    if p >= 225 or dictionary > MAX_BLOCK: raise ValueError('invalid LZMA properties')
    if _NATIVE:
        from native_bridge import expand
        if expand(data,offset+5,compressed_size-5,size,p,dictionary,file):
            file.flush()
            return DiskBlock(file,size)
    dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[dict(id=lzma.FILTER_LZMA1, dict_size=dictionary, lc=p%9, lp=(p//9)%5, pb=p//45)])
    pos = offset+5; end = offset+compressed_size; written = 0
    while not dec.eof:
        if dec.needs_input:
            if pos == end: break  # Unity raw LZMA can omit an EOS marker.
            stop = min(end, pos+LZMA_CHUNK)
            chunk = data[pos:stop]; pos = stop
        else:
            chunk = b''
        out = dec.decompress(chunk, max_length=min(LZMA_CHUNK, size-written+1))
        if len(out) > size-written: raise ValueError('LZMA output overflow')
        file.write(out); written += len(out)
    if written != size: raise ValueError(f'decompression size mismatch {written} != {size}')
    if dec.eof and (dec.unused_data or pos != end): raise ValueError('trailing LZMA data')
    file.flush()
    return DiskBlock(file, size)


_UNITY = getattr(_NATIVE, 'sr_unity_v1', None)
if _UNITY:
    import ctypes as _ct
    _SEND = _ct.CFUNCTYPE(_ct.c_int, _ct.c_void_p, _ct.c_size_t)
    _UNITY.argtypes = [_ct.c_uint32, _ct.c_char_p, _ct.c_size_t,
                       _ct.c_char_p, _ct.c_size_t, _SEND]
    _UNITY.restype = _ct.c_int


_reader_open = getattr(_NATIVE, 'sr_reader_open_v1', None)
_reader = getattr(_NATIVE, 'sr_reader_v1', None)
if _reader and _reader_open:
    import threading
    _RECEIVE = _ct.CFUNCTYPE(_ct.c_int, *([_ct.c_void_p, _ct.c_size_t] * 3))
    _reader_open.argtypes = [_ct.c_char_p, _ct.c_size_t, _SEND]
    _reader_open.restype = _ct.c_void_p
    _reader.argtypes = [_ct.c_void_p, _ct.c_uint32, _ct.c_size_t, _ct.c_size_t,
                        _ct.c_size_t, _SEND, _RECEIVE]
    _reader.restype = _ct.c_int


def _stream_enabled():
    return (_reader and _reader_open and MAX_BLOCK == 256*1024**2
            and MAX_BYTES == 2*1024**3 and MAX_TREE_NODES == 200_000
            and MAX_OBJECTS == 500_000 and MAX_VALUE_DEPTH == 96
            and os.getenv('SHADERREFORGE_PARALLEL','auto').lower() in ('rust','auto'))


class _NativeNode:
    def __init__(self, read, index, length):
        self.read, self.index, self.length = read, index, length

    def __len__(self):
        return self.length

    def __getitem__(self, key):
        if not isinstance(key, slice) or key.step not in (None, 1):
            raise ValueError('unsupported node access')
        start, stop, _ = key.indices(self.length)
        return self.read(1, self.index, start, max(0, stop-start))


@contextmanager
def _native_stream(path, diagnostics=False, limit=MAX_BYTES, legacy=False, **options):
    payload = json.dumps(dict(path=str(Path(path).absolute()), limit=limit, legacy=legacy,
                              **options), ensure_ascii=False, separators=(',', ':')).encode()
    lock = threading.Lock()
    responses, errors = [], []

    @_SEND
    def accept(ptr, size):
        try:
            responses.append(_ct.string_at(ptr, size))
            return 1
        except BaseException as ex:
            errors.append(ex)
            return 0

    def call(op, index=0, start=0, size=0, probe=None, receive=None):
        with lock:
            if not handle:
                raise ValueError('closed native reader')
            responses.clear()
            status = _reader(handle, op, index, start, size, probe or accept,
                             receive or _RECEIVE())
            if errors:
                raise errors.pop()
            if status < 0:
                raise ValueError(responses.pop().decode('utf8','replace') if responses
                                 else 'native reader failed')
            return responses.pop() if responses else status

    handle = _reader_open(payload, len(payload), accept)
    if not handle:
        if errors:
            raise errors.pop()
        raise ValueError(responses.pop().decode('utf8','replace') if responses
                         else 'cannot open native input')
    try:
        info, nodes = json.loads(responses.pop())
        files = [(name, flags, _NativeNode(call, i, length))
                 for i, (name, flags, length) in enumerate(nodes)]
        yield info, files, call
        if diagnostics and info['format'] == 'UnityFS':
            print(call(4).decode(), flush=True)
    finally:
        with lock:
            _reader(handle, 0, 0, 0, 0, accept, _RECEIVE())
            handle = None


def _native_rows(path, shader_filter, compute, materials, schemas, on_node, policy):
    options = dict(common=COMMON, compute=bool(compute), materials=bool(materials),
                   filter=shader_filter is not None or policy is not None, selection=policy, schemas=[
                       (key, row['tree']) for key, row in schemas.rows.items()
                   ] if schemas else [])
    result, errors = [], []
    progress = os.getenv('SR_PROGRESS')
    reason = None

    @_SEND
    def probe(ptr, size):
        nonlocal reason
        try:
            reason = shader_filter(_ct.string_at(ptr, size).decode())
            return int(bool(reason))
        except BaseException as ex:
            errors.append(ex)
            return -1

    @_RECEIVE
    def receive(meta, length, packet, size, data, extent):
        try:
            pid, cl, unity, platform, le, name, error, current, total, exclusion = json.loads(
                _ct.string_at(meta, length))
            if progress and cl == 48:
                print('SR_READ', current, total, flush=True)
            obj = None
            if errors and isinstance(errors[-1], Exception):
                error = str(errors.pop())
            if name is not None:
                obj = NameFilteredShader(name, exclusion if policy is not None else reason)
            elif not error:
                # The borrowed data is valid only inside this callback. Copy
                # referenced byte ranges, never the entire compressed object.
                view = memoryview((_ct.c_ubyte * extent).from_address(data)).cast('B')
                try:
                    obj = _resolve_packet(Reader(_ct.string_at(packet, size), '<'),
                                          view, '<' if le else '>')
                except Exception as ex:
                    error = str(ex)
            result.append((filename, pid, cl, unity, platform, obj, error))
            return 1
        except BaseException as ex:
            errors.append(ex)
            return 0

    with _native_stream(path, diagnostics=True, **options) as (_, files, call):
        for i, (filename, flags, node) in enumerate(files):
            if on_node is not None:
                on_node(filename, flags, len(node))
            if not flags & 4:
                continue
            try:
                call(2, i)
            except ValueError as ex:
                yield filename, 0, 0, '', None, None, str(ex)
                continue
            while True:
                status = call(3, probe=probe, receive=receive)
                if errors:
                    raise errors.pop()
                if not status:
                    break
                yield result.pop()


def _resolve_packet(packet, data, endian):
    end = packet.u32()
    refs = struct.iter_unpack('<BII', memoryview(packet.data)[end:])

    def resolve(_):
        kind, start, length = next(refs)
        if kind in (ord('f'), ord('d')):
            return struct.unpack_from(endian+chr(kind), data, start)[0]
        raw = bytes(data[start:start+length])
        return raw.decode('utf-8', 'replace') if kind == ord('s') else raw

    return json.loads(packet.data[4:end], parse_constant=resolve)


def _unity_packet(op, data, args):
    packet = None
    errors = []

    @_SEND
    def receive(ptr, size):
        nonlocal packet
        try:
            if size > 64*1024**2:
                return 0
            packet = _ct.string_at(ptr, size)
            return 1
        except BaseException as exc:
            errors.append(exc)
            return 0

    ok = _UNITY(op, data, len(data), args, len(args), receive)
    if errors:
        raise errors[0]
    return Reader(packet, '<') if ok and packet is not None else None


def _packet_text(r):
    return r.take(r.u32()).decode('utf-8', 'replace')


def _packet_rows(r, fmt):
    row = struct.Struct('<' + fmt)
    size = r.u32() * row.size
    start = r.pos
    r.skip(size)
    return row.iter_unpack(memoryview(r.data)[start:r.pos])


def _directory(data, start, end, limit):
    if (_UNITY and MAX_BYTES == 2*1024**3 and MAX_BLOCK == 256*1024**2
            and isinstance(limit, int) and 0 <= limit <= MAX_BYTES):
        packet = _unity_packet(1, data, struct.pack('<QQQ', start, end, limit))
        if packet:
            blocks, compressed, starts = [], [], [0]
            for u, c, mode, pos, expanded in _packet_rows(packet, 'IIHQQ'):
                blocks.append((u, c, mode))
                compressed.append(pos)
                starts.append(expanded)
            nodes = [(packet.read('Q'), packet.read('Q'), packet.u32(), _packet_text(packet))
                     for _ in range(packet.u32())]
            return blocks, nodes, compressed, starts

    m = Reader(data)
    m.take(16)
    blocks = [(m.u32(), m.u32(), m.read('H')) for _ in range(m.count(100000))]
    nodes = [(m.read('q'), m.read('q'), m.u32(), m.cstring()) for _ in range(m.count(50000))]
    starts, compressed, pos = [0], [], start
    for u, c, mode in blocks:
        cap = MAX_BYTES if mode & 63 == 1 else MAX_BLOCK
        if not 0 < u <= cap or not 0 < c <= cap or pos+c > end:
            raise ValueError('invalid block extent')
        compressed.append(pos)
        pos += c
        starts.append(starts[-1]+u)
    if starts[-1] > limit:
        raise ValueError('bundle expanded size limit')
    return blocks, nodes, compressed, starts


@contextmanager
def bundle_index(path, diagnostics=False, memory_limit=MAX_BYTES):
    """Memory map compressed input, decompress only blocks intersecting requested ranges."""
    if _stream_enabled() and isinstance(memory_limit, int) and 0 <= memory_limit <= MAX_BYTES:
        with _native_stream(path, diagnostics, memory_limit) as (info, files, _):
            if info['format'] != 'UnityFS':
                raise ValueError('expected UnityFS bundle')
            yield info, files
        return
    import mmap, bisect, tempfile
    from functools import lru_cache
    size=Path(path).stat().st_size
    if not 0<size<=MAX_BYTES: raise ValueError('bundle size outside native limit')
    with open(path,'rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data, ExitStack() as temporary:
        r=Reader(data);sig=r.cstring();version=r.u32();engine=r.cstring();revision=r.cstring()
        if sig!='UnityFS' or version not in (6,7,8):raise ValueError(f'unsupported bundle {sig} v{version}')
        declared=r.read('q');cs=r.u32();us=r.u32();flags=r.u32()
        if declared!=size:raise ValueError('bundle size mismatch')
        if version>=7:r.align(16)
        if not 0<cs<=min(32*1024**2,size-r.pos) or not 0<us<=32*1024**2:
            raise ValueError('invalid bundle metadata extent')
        info=data[-cs:] if flags&0x80 else r.take(cs)
        directory = decompress(info, us, flags & 63)
        if flags & 0x200:
            r.align(16)
        blocks, nodes, compressed, starts = _directory(
            directory, r.pos, size-(cs if flags & 0x80 else 0), memory_limit)
        del directory
        visited=set();decoded=0;spooled={}
        @lru_cache(maxsize=2)
        def block(i):
            nonlocal decoded
            u,c,mode=blocks[i];off=compressed[i];visited.add(i)
            if mode&63==1 and max(u,c)>MAX_BLOCK:
                if i not in spooled:
                    file=temporary.enter_context(tempfile.TemporaryFile(mode='w+b'))
                    spooled[i]=spool_lzma(data,off,c,u,file);decoded+=u
                return spooled[i]
            decoded+=u
            return decompress(data[off:off+c],u,mode&63)
        class Node:
            def __init__(self,offset,length):self.offset=offset;self.length=length
            def __len__(self):return self.length
            def __getitem__(self,key):
                if not isinstance(key,slice) or key.step not in (None,1):raise ValueError('unsupported node access')
                a,b,_=key.indices(self.length);a+=self.offset;b+=self.offset;parts=[]
                while a<b:
                    i=bisect.bisect_right(starts,a)-1;stop=min(b,starts[i+1]);parts.append(block(i)[a-starts[i]:stop-starts[i]]);a=stop
                return b''.join(parts)
        files=[]
        names=set()
        for offset,length,flag,name in nodes:
            if offset<0 or length<0 or offset+length>starts[-1]:raise ValueError('invalid bundle node')
            if flag&4 and name in names:raise ValueError('duplicate serialized file identity')
            if flag&4:names.add(name)
            files.append((name,flag,Node(offset,length)))
        yield dict(format=sig,version=version,engine=engine,unity=revision,metadata_compression=flags&63,
                   compression=sorted({mode&63 for _,_,mode in blocks})),files
        if diagnostics:
            print(f'UnityFS selective read: {len(visited)}/{len(blocks)} unique blocks; {sum(blocks[i][0] for i in visited)}/{starts[-1]} uncompressed bytes touched; {decoded} bytes decoded incl. cache misses',flush=True)

def bundle_nodes(path):
    with bundle_index(path,diagnostics=True) as (_,files):
        for name,flag,data in files:
            if flag&4:
                yield name,data

def sniff_header(head,size):
    for magic in ('UnityFS','UnityRaw','UnityWeb'):
        if head.startswith(magic.encode()+b'\0'):
            return magic
    if len(head)>=20:
        _,declared,version,offset=struct.unpack_from('>4I',head)
        if 9<=version<=22 and head[16] in (0,1):
            if version>=22 and len(head)>=48:
                _,declared,offset=struct.unpack_from('>Iqq',head,20)
            if declared==size and (48 if version>=22 else 20)<=offset<=size:
                return 'SerializedFile'
    return None

def sniff(path):
    with open(path,'rb') as f:
        return sniff_header(f.read(48),Path(path).stat().st_size)

@contextmanager
def input_files(path,diagnostics=False):
    if _stream_enabled():
        with _native_stream(path, diagnostics) as (info, files, _):
            yield info, files
        return
    kind=sniff(path)
    if kind=='UnityFS':
        with bundle_index(path,diagnostics=diagnostics) as contents:
            yield contents
    elif kind=='SerializedFile':
        import mmap
        if Path(path).stat().st_size>MAX_BYTES:raise ValueError('serialized file size outside native limit')
        with open(path,'rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data:
            yield dict(format=kind,version=struct.unpack('>I',data[8:12])[0],compression=[0]),[(Path(path).name,4,data)]
    else:
        raise ValueError(f'{kind or "Unrecognized file"}: unsupported by the native reader; optional UnityPy may help')

# Unity's shared type-tree string identifiers; unknown identifiers remain explicit.
COMMON={86:'ColorRGBA',263:'MonoBehaviour',349:'m_Enabled',374:'m_GameObject',490:'m_Script',741:'Quaternionf',49:'Array',55:'Base',76:'bool',81:'char',106:'data',117:'double',155:'first',161:'float',222:'int',231:'long long',241:'map',387:'m_Index',427:'m_Name',519:'m_Type',543:'pair',688:'PPtr<Texture>',778:'second',789:'short',795:'size',800:'SInt16',807:'SInt32',814:'SInt64',821:'SInt8',840:'string',894:'TypelessData',907:'UInt16',914:'UInt32',921:'UInt64',928:'UInt8',934:'unsigned int',947:'unsigned long long',966:'unsigned short',981:'vector',988:'Vector2f',997:'Vector3f',1006:'Vector4f'}
PRIMITIVES={'bool':'B','char':'B','SInt8':'b','UInt8':'B','short':'h','SInt16':'h','UInt16':'H','unsigned short':'H','int':'i','SInt32':'i','unsigned int':'I','UInt32':'I','SInt64':'q','long long':'q','UInt64':'Q','unsigned long long':'Q','float':'f','double':'d'}

def tree(r, version=17, budget=None):
    if budget is None:budget=[MAX_TREE_NODES,32*1024**2]
    n=r.count(100000); size=r.count(10_000_000)
    budget[0]-=n
    budget[1]-=size
    if min(budget)<0:raise ValueError('serialized type tree budget exceeded')
    width=32 if version>=19 else 24
    rows=r.take(n*width)
    buf=r.take(size)
    strings={}
    def st(i):
        if i&0x80000000:return COMMON.get(i&0x7fffffff,'common_'+str(i&0x7fffffff))
        if i not in strings:
            end=buf.find(b'\0',i,i+4096)
            if end<0:raise ValueError('invalid type tree string')
            budget[1]-=4*(end-i)
            if budget[1]<0:raise ValueError('serialized type tree string budget exceeded')
            strings[i]=buf[i:end].decode('utf-8','replace')
        return strings[i]
    root=[]; stack=[(-1,root)]
    row=struct.Struct(r.endian+'hBBIIiii'+('Q' if version>=19 else ''))
    for fields in row.iter_unpack(rows):
        _,lev,_,t,name,sz,_,flag=fields[:8]
        while stack[-1][0]>=lev:stack.pop()
        if lev!=stack[-1][0]+1 or lev>128:raise ValueError('invalid type tree depth')
        node=(st(t),st(name),sz,flag,[]);stack[-1][1].append(node);stack.append((lev,node[4]))
    return root[0] if root else None


# Separate from the skip plan: full reads also need names, signed types,
# packed byte arrays and the special SerializedProperty integer default.
_value_plans = {}


def _value_plan(root):
    cached = _value_plans.get(id(root))
    if cached:
        return cached[1]
    plan = bytearray()
    count = 0

    def emit(node, property_default=False):
        nonlocal count
        kind, name, size, flags, children = node
        nested = ()
        if kind in ('string', 'TypelessData'):
            op = 's' if kind == 'string' else 'p'
            flags |= 0x4000
        elif kind in PRIMITIVES:
            op = PRIMITIVES[kind]
        elif kind == 'Array' or (children and children[0][0] == 'Array'):
            array = node if kind == 'Array' else children[0]
            elem = array[4][1]
            flags |= array[3]
            if elem[0] in ('UInt8', 'char') and not elem[3] & 0x4000:
                op = 'p'
            else:
                op, nested = 'a', (elem,)
        elif children:
            op, nested = 'o', children
        elif size >= 0:
            op = 'x'
        else:
            raise ValueError('unknown variable type')
        bits = int(bool(flags & 0x4000))
        if name == 'm_Type':
            if op in ('d', 'f'):
                raise ValueError('non-integral property type')
            bits |= 2
        if property_default and kind == 'float' and name == 'm_DefValue[0]':
            bits |= 4
        key = json.dumps(name, ensure_ascii=True).encode('ascii')
        start = len(plan)
        count += 1
        plan.extend(struct.pack('<BBiII', ord(op), bits, size, 0, len(key)))
        plan.extend(key)
        if len(plan) > 8*1024**2-1 or count > MAX_TREE_NODES:
            raise ValueError('native plan limit')
        has_texture = op == 'o' and any(c[1] == 'm_DefTexture' for c in nested)
        for child in nested:
            emit(child, has_texture)
        struct.pack_into('<I', plan, start+6, count)

    emit(root)
    result = bytes(plan)
    if len(_value_plans) >= 8:
        _value_plans.clear()
    _value_plans[id(root)] = (root, result)
    return result


def _whole_value(reader, tree):
    """Accelerate only exact whole-object reads. Name probes remain selective."""
    size = len(reader.data)
    if (_UNITY and reader.endian in ('<', '>') and size <= 64*1024**2
            and MAX_VALUE_DEPTH == 96 and MAX_BLOCK == 256*1024**2):
        try:
            plan = _value_plan(tree)
        except (IndexError, ValueError, struct.error, RecursionError):
            plan = None
        if plan:
            data = reader.data[:]
            packet = _unity_packet(3, data, bytes([reader.endian == '>']) + plan)
            if packet:
                result = _resolve_packet(packet, data, reader.endian)
                reader.pos = size
                return result
            del data
    return value(reader, tree)


def value(r,node,budget=None,depth=0):
    if budget is None:budget=DecodeBudget()
    if depth>MAX_VALUE_DEPTH:raise ValueError('object nesting exceeds decoding limit')
    budget.charge(values=1,heap=40)
    t,name,sz,flag,ch=node
    if t=='string':
        n=r.count(64*1024**2)
        budget.charge(heap=4*n,payload=n)
        val=r.take(n).decode('utf-8','replace');r.align()
    elif t=='TypelessData':
        n=r.count(MAX_BLOCK)
        budget.charge(payload=n)
        val=r.take(n);r.align()
    elif t in PRIMITIVES: val=r.read(PRIMITIVES[t])
    elif t=='Array' or (ch and ch[0][0]=='Array'):
        a=node if t=='Array' else ch[0]; elem=a[4][1]
        packed=elem[0] in ('UInt8','char') and not elem[3]&0x4000
        n=r.count(MAX_BLOCK if packed else budget.values)
        if packed:
            budget.charge(payload=n)
            val=r.take(n)
        else:
            budget.charge(heap=64+16*n)
            val=[]
            for _ in range(n):
                start=r.pos
                child=value(r,elem,budget,depth+1)
                if r.pos==start and n>1:raise ValueError('array elements consume no input bytes')
                val.append(child)
        if a[3]&0x4000:r.align()
    elif ch:
        budget.charge(heap=64+72*len(ch))
        val={}
        for c in ch:
            # SerializedProperty stores Integer defaults as bits in a float.
            # Capture before decoding, as a signaling NaN may lose payload bits.
            if c[:2]==('float','m_DefValue[0]') and val.get('m_Type')==5 and 'm_DefTexture' in {x[1] for x in ch}:
                budget.charge(heap=72)
                val['integer_default_bits']=r.i32()
                r.pos-=4
            val[c[1]]=value(r,c,budget,depth+1)
    elif sz>=0:
        budget.charge(payload=sz)
        val=r.take(sz)
    else: raise ValueError(f'unknown variable type {t} ({name})')
    if flag&0x4000:r.align()
    return val

# Compile a type subtree once per schema. Keeping the original node alongside
# the plan prevents reuse of an id after the reader releases the type tree.
_plans={}


def _skip_plan(root):
    import ctypes
    cached=_plans.get(id(root))
    if cached:return cached[1]
    words=[]
    def emit(node):
        kind,_,size,flags,children=node
        begin=len(words)
        words.extend([0,0,0,0])
        if kind in ('string','TypelessData'):
            op,arg=1,0
            flags|=0x4000
        elif kind in PRIMITIVES:
            op,arg=0,struct.calcsize(PRIMITIVES[kind])
        elif kind=='Array' or (children and children[0][0]=='Array'):
            array=node if kind=='Array' else children[0]
            elem=array[4][1]
            flags|=array[3]
            packed=elem[0] in ('UInt8','char')
            if elem[0] in PRIMITIVES and not elem[3]&0x4000:
                op,arg=2,(struct.calcsize(PRIMITIVES[elem[0]])<<1)|int(packed)
            else:
                op,arg=3,MAX_BLOCK if packed else 2_000_000
                emit(elem)
        elif children:
            op,arg=4,0
            for child in children:emit(child)
        elif size>=0:
            op,arg=0,size
        else:
            raise ValueError('unknown variable type')
        words[begin:begin+4]=[op,arg,len(words)//4,flags&0x4000]
    emit(root)
    plan=(ctypes.c_uint32*len(words))(*words)
    if len(_plans)>=256:_plans.clear()
    _plans[id(root)]=(root,plan)
    return plan


def metadata_reader(data,offset,size,endian):
    # A contiguous snapshot avoids crossing the Python boundary per field.
    span=Span(data,offset,size)
    if _NATIVE and endian=='<' and size<=64*1024**2:
        return Reader(span[:],endian)
    return Reader(span,endian)


def skip_value(r,node,budget):
    if (_NATIVE and r.endian=='<' and isinstance(r.data,bytes) and node[4]
            and node[0] not in ('string','TypelessData') and 0<budget[0]<=MAX_SHADER_NAME_SCAN):
        try:
            plan=_skip_plan(node)
        except (IndexError,ValueError):
            pass
        else:
            result=_NATIVE.sr_skip_v1(r.data,len(r.data),plan,len(plan)//4,r.pos,budget[0])
            if result:
                r.pos=result&0xffffffff
                budget[0]=result>>32
                return
    _python_skip(r,node,budget)


def _python_skip(r,node,budget):
    budget[0]-=1
    if budget[0]<0:raise ValueError('object name scan limit')
    t,_,sz,flag,ch=node
    if t in ('string','TypelessData'):
        r.skip(r.count(MAX_BLOCK));r.align()
    elif t in PRIMITIVES:
        r.skip(struct.calcsize(PRIMITIVES[t]))
    elif t=='Array' or (ch and ch[0][0]=='Array'):
        a=node if t=='Array' else ch[0]
        elem=a[4][1]
        count=r.count(MAX_BLOCK if elem[0] in ('UInt8','char') else 2_000_000)
        if elem[0] in PRIMITIVES and not elem[3]&0x4000:
            r.skip(count*struct.calcsize(PRIMITIVES[elem[0]]))
        else:
            for _ in range(count):skip_value(r,elem,budget)
        if a[3]&0x4000:r.align()
    elif ch:
        for child in ch:skip_value(r,child,budget)
    elif sz>=0:r.skip(sz)
    else:raise ValueError(f'unknown variable type {t}')
    if flag&0x4000:r.align()

class Span:
    def __init__(self,data,offset,size):
        self.data,self.offset,self.size=data,offset,size
    def __len__(self):return self.size
    def __getitem__(self,key):
        start,stop,_=key.indices(self.size)
        data=self.data[self.offset+start:self.offset+stop]
        return data if isinstance(data,bytes) else bytes(data)
    def find(self,needle,start,end):
        found=self[start:end].find(needle)
        return -1 if found<0 else start+found

class SchemaRegistry:
    """Optional exact type-hash registry from original embedded type trees.

    Never substitutes a nearby Unity version or a class-name-only schema.
    An exact object-size check remains mandatory after decoding.
    """
    def __init__(self):self.rows={};self.conflicts=set()
    @staticmethod
    def key(version,unity,platform,endian,cl,stripped,script_index,digest):
        return (version,unity,platform,endian,cl,stripped,script_index,digest)
    @staticmethod
    def canonical(node):
        remaining=[MAX_TREE_NODES]
        def visit(n,depth=0):
            remaining[0]-=1
            if remaining[0]<0 or depth>MAX_VALUE_DEPTH or not isinstance(n,(tuple,list)) or len(n)!=5:raise ValueError('invalid cached type tree')
            t,name,size,flags,children=n
            if not isinstance(t,str) or not isinstance(name,str) or len(t)>4096 or len(name)>4096 or type(size) is not int or type(flags) is not int or not isinstance(children,list):raise ValueError('invalid cached type node')
            return (t,name,size,flags,[visit(c,depth+1) for c in children])
        return visit(node)
    def add(self,key,node,origin):
        if key[4] not in (21,48,72) or key[-1]=='0'*32 or node is None:return
        node=self.canonical(node)
        if key in self.conflicts:raise ValueError('previously conflicting exact type hash: '+str(key))
        if key in self.rows and self.rows[key]['tree']!=node:
            self.conflicts.add(key);del self.rows[key];raise ValueError('conflicting exact type hash: '+str(key))
        if key not in self.rows:self.rows[key]={'tree':node,'origin':origin}
    def get(self,key):return self.rows.get(key,{}).get('tree')
    def save(self,path):
        Path(path).write_text(json.dumps({'version':1,'schemas':[dict(key=list(k),**v) for k,v in sorted(self.rows.items())],'conflicts':[list(k) for k in sorted(self.conflicts)]},ensure_ascii=False,indent=2),encoding='utf-8')
    @classmethod
    def load(cls,path):
        p=Path(path)
        if p.stat().st_size>64*1024**2:raise ValueError('schema registry exceeds 64 MiB')
        data=p.read_bytes()
        obj=cls()
        if _stream_enabled():
            packet=_unity_packet(4, data, b'')
            if packet:
                raw=json.loads(packet.data)
                obj.conflicts={tuple(key) for key in raw.get('conflicts', [])}
                obj.rows={tuple(row['key']):dict(tree=cls.canonical(row['tree']), origin=row.get('origin'))
                          for row in raw['schemas']}
                return obj
        raw=json.loads(data.decode('utf-8'))
        if raw.get('version')!=1 or not isinstance(raw.get('schemas'),list) or len(raw['schemas'])>4096:raise ValueError('invalid schema registry')
        for row in raw['schemas']:
            k=tuple(row['key'])
            if len(k)!=8 or type(k[0]) is not int or not isinstance(k[1],str) or type(k[2]) is not int or k[3] not in ('<','>') or k[4] not in (21,48,72) or type(k[5]) is not int or type(k[6]) is not int or not isinstance(k[7],str) or len(k[7])!=32 or any(x not in '0123456789abcdef' for x in k[7]):raise ValueError('invalid exact schema key')
            obj.add(k,row['tree'],row.get('origin'))
        for conflict in raw.get('conflicts',[]):
            k=tuple(conflict);obj.conflicts.add(k);obj.rows.pop(k,None)
        return obj


def _packet_tree(r):
    rows = _packet_rows(r, 'BIIii')
    local = [_packet_text(r) for _ in range(r.u32())]

    def text(index):
        if index & 0x80000000:
            key = index & 0x7fffffff
            return COMMON.get(key, 'common_'+str(key))
        return local[index]

    root = []
    stack = [root]
    for level, kind, name, size, flags in rows:
        node = (text(kind), text(name), size, flags, [])
        stack[level].append(node)
        del stack[level+1:]
        stack.append(node[4])
    return root[0] if root else None


class SerializedFile:
    def __init__(self,d,schemas=None):
        r=Reader(d[:20]); ms,sz,version,offset=[r.u32() for _ in range(4)]; e=r.read('B');r.take(3)
        if version not in (17,21,22):raise ValueError(f'serialized format {version} unsupported')
        if version>=22:
            r=Reader(d[:48]);r.pos=20;ms=r.u32();sz=r.read('q');offset=r.read('q');r.take(8)
        header_size=r.pos
        if (sz!=len(d) or not header_size<=offset<=sz or e not in (0,1)
                or not 0<ms<=MAX_METADATA or offset-header_size>MAX_METADATA):
            raise ValueError('invalid serialized header')
        self.data, self.offset, self.version = d, offset, version
        self.embedded_schemas = []
        self.borrowed_schema_types = set()
        if _UNITY and MAX_TREE_NODES == 200_000 and MAX_OBJECTS == 500_000:
            packet = _unity_packet(2, bytes(d[:offset]), struct.pack('<Q', len(d)))
            if packet:
                self._index_packet(packet, schemas)
                return
        r = Reader(Span(d, 0, offset), '<' if e == 0 else '>')
        r.pos = header_size
        self.endian, self.unity, self.platform = r.endian, r.cstring(), r.i32()
        self.has_tree = has_tree = bool(r.read('B'))
        types = []
        tree_budget = [MAX_TREE_NODES, 32*1024**2]
        for _ in range(r.count(100000)):
            cl=r.i32();stripped=r.read('B');script_index=r.read('h')
            if cl==114:r.take(16)
            digest=r.take(16).hex()
            tr = tree(r, version, tree_budget) if has_tree else None
            self._add_type(types, schemas, cl, stripped, script_index, digest, tr)
            if has_tree and version>=21:r.skip(4*r.count(100000))
        self.objects={}
        for _ in range(r.count(MAX_OBJECTS)):
            r.align();pid=r.read('q');o=r.read('q') if version>=22 else r.u32();s=r.u32();ti=r.i32()
            if not 0<=ti<len(types) or pid in self.objects:raise ValueError('invalid object identity')
            if o<0 or offset+o+s>len(d):raise ValueError('object outside file')
            self.objects[pid]=(offset+o,s,*types[ti])

    def _index_packet(self, r, schemas):
        self.endian = '<' if r.read('B') == 0 else '>'
        self.unity = _packet_text(r)
        self.platform = r.i32()
        self.has_tree = bool(r.read('B'))
        types = []
        for _ in range(r.u32()):
            cl, stripped, script = r.i32(), r.read('B'), r.read('h')
            digest = r.take(16).hex()
            tr = _packet_tree(r) if self.has_tree else None
            self._add_type(types, schemas, cl, stripped, script, digest, tr)
        self.objects = {pid: (offset, size, *types[index])
                        for pid, offset, size, index in _packet_rows(r, 'qQII')}

    def _add_type(self, types, schemas, cl, stripped, script, digest, tr):
        if cl in (21, 48, 72):
            key = SchemaRegistry.key(self.version, self.unity, self.platform, self.endian,
                                     cl, stripped, script, digest)
            if tr is not None:
                self.embedded_schemas.append((key, tr))
            elif schemas is not None:
                tr = schemas.get(key)
                if tr is not None:
                    self.borrowed_schema_types.add(len(types))
        types.append((cl, tr))

    def read(self,pid):
        offset,size,_,tr=self.objects[pid]
        if tr is None:raise ValueError('stripped type tree; exact embedded schema unavailable; use --schema-cache or explicit UnityPy fallback')
        if size>MAX_BLOCK:raise ValueError('object size outside native limit')
        rr=Reader(Span(self.data,offset,size),self.endian)
        val=_whole_value(rr,tr)
        if rr.pos!=size:raise ValueError(f'type tree consumed {rr.pos}/{size} bytes')
        return val

    def name(self,pid,*,extended=False):
        offset,size,cl,tr=self.objects[pid]
        if tr is None:return ''
        rr=metadata_reader(self.data,offset,size,self.endian) if cl==48 else Reader(Span(self.data,offset,size),self.endian)
        if extended and cl==48:
            return object_name(rr,tr,cl,max_steps=min(MAX_SHADER_NAME_SCAN,max(100000,size)),strict=True)
        return object_name(rr,tr,cl)

def object_name(rr,tr,cl,*,max_steps=100000,strict=False):
    budget=[max_steps]

    def read_name(node):
        prefix=rr.data[rr.pos:rr.pos+4]
        if len(prefix)!=4:raise ValueError('truncated name')
        length=struct.unpack(rr.endian+'I',prefix)[0]
        if length<=4096:return value(rr,node)
        if strict:raise ValueError('shader name too long for prefilter')
        skip_value(rr,node,budget)
        return ''

    def find(children):
        for node in children:
            if node[1]=='m_Name' and node[0]=='string':return read_name(node)
            skip_value(rr,node,budget)
        return ''

    try:
        if cl==48:
            name=''
            for node in tr[4]:
                if node[1]=='m_ParsedForm':return find(node[4]) or name
                if node[1]=='m_Name' and node[0]=='string':name=read_name(node)
                else:skip_value(rr,node,budget)
            return name
        return find(tr[4])
    except (ValueError,IndexError):
        return ''

class NameFilteredShader:
    """An excluded shader identified by a bounded name scan, not a decoded object."""
    def __init__(self,name,reason):
        self.name,self.reason=name,reason


def native_objects(path, *, shader_filter=None, selection_policy=None, include_compute=False, include_materials=True, schemas=None, on_node=None):
    if _stream_enabled() and (schemas is None or isinstance(schemas, SchemaRegistry)):
        yield from _native_rows(path, shader_filter, include_compute, include_materials, schemas, on_node, selection_policy)
        return
    if selection_policy is not None:
        from selection import selection_reason
        shader_filter = lambda name: selection_reason(name, **selection_policy)
    with input_files(path,diagnostics=True) as (_,files):
        for filename,flag,data in files:
            if on_node is not None:on_node(filename,flag,len(data))
            if not flag&4:continue
            try: index=SerializedFile(data) if schemas is None else SerializedFile(data,schemas)
            except ValueError as ex:
                yield filename,0,0,'',None,None,str(ex)
                continue
            progress=os.getenv('SR_PROGRESS')
            total=sum(row[2]==48 for row in index.objects.values()) if progress else 0
            current=0
            for pid,(offset,size,cl,tr) in index.objects.items():
                if total and cl==48:
                    current+=1
                    print('SR_READ',current,total,flush=True)
                if not (cl==48 or (include_materials and cl==21) or (include_compute and cl==72)):continue
                try:
                    if cl==48 and shader_filter is not None and tr is not None and size<=MAX_BLOCK:
                        # Name-only scans never materialize the huge shader variant tree.
                        rr=Reader(Span(index.data,offset,size),index.endian)
                        name=object_name(rr,tr,cl,max_steps=min(MAX_SHADER_NAME_SCAN,max(100000,size)),strict=True)
                        reason=shader_filter(name) if name else None
                        if reason:
                            yield filename,pid,cl,index.unity,index.platform,NameFilteredShader(name,reason),None
                            continue
                    yield filename,pid,cl,index.unity,index.platform,index.read(pid),None
                except Exception as ex:
                    yield filename,pid,cl,index.unity,index.platform,None,str(ex)

@contextmanager
def legacy_files(path,kind):
    r=Reader(Path(path).read_bytes())
    if r.cstring()!=kind:raise ValueError('legacy signature changed')
    version=r.u32();engine=r.cstring();unity=r.cstring()
    if not 1<=version<=5:raise ValueError(f'{kind} v{version} is unsupported')
    if version>=4:r.skip(20)
    r.u32()
    header=r.u32()
    r.u32()
    levels=r.count(1024)
    if not levels:raise ValueError('invalid legacy level count')
    r.skip(8*(levels-1))
    packed,expanded=r.u32(),r.u32()
    if version>=2:
        declared=r.u32()
        if declared!=len(r.data):raise ValueError('legacy bundle size mismatch')
    if version>=3:r.u32()
    if not (r.pos<=header<=len(r.data) and 0<packed<=len(r.data)-header and 0<expanded<=MAX_BLOCK):
        raise ValueError('legacy bundle extent outside fallback limit')
    payload=r.data[header:header+packed]
    if kind=='UnityWeb':
        if len(payload)<13:raise ValueError('truncated legacy LZMA header')
        size=int.from_bytes(payload[5:13],'little')
        if size not in (expanded,0xffffffffffffffff):raise ValueError('legacy LZMA size mismatch')
        payload=decompress(payload[:5]+payload[13:],expanded,1)
    directory=Reader(payload)
    entries=[(directory.cstring(),directory.u32(),directory.u32()) for _ in range(directory.count(50000))]
    result=[]
    for name,offset,size in entries:
        if offset<directory.pos or offset+size>len(payload):raise ValueError('legacy directory entry outside data')
        data=Span(payload,offset,size)
        flag=4 if sniff_header(data[:48],size)=='SerializedFile' else 0
        result.append((name,flag,data))
    yield dict(format=kind,version=version,engine=engine,unity=unity,compression=[1 if kind=='UnityWeb' else 0]),result

@contextmanager
def fallback_files(path):
    kind=sniff(path)
    if not 0<Path(path).stat().st_size<=MAX_BLOCK:
        raise ValueError('UnityPy fallback input exceeds 256 MiB')
    if _stream_enabled():
        with _native_stream(path, limit=MAX_BLOCK, legacy=True) as (info, files, _):
            yield info, files
        return
    if kind=='UnityFS':
        with bundle_index(path,memory_limit=MAX_BLOCK) as files:yield files
    elif kind in ('UnityRaw','UnityWeb'):
        with legacy_files(path,kind) as files:yield files
    else:
        with input_files(path) as files:yield files

def unitypy_serialized(name,data):
    try:
        import UnityPy
    except ImportError as ex:
        raise ValueError('UnityPy is optional and is not installed for this Python interpreter') from ex
    if sniff_header(data[:48],len(data))!='SerializedFile':
        raise ValueError('UnityPy fallback accepts only bounded serialized file entries')
    version=struct.unpack('>I',data[8:12])[0]
    if version in (17,21,22):
        SerializedFile(data)
    elif struct.unpack('>I',data[:4])[0]>32*1024**2:
        raise ValueError('UnityPy fallback metadata exceeds 32 MiB for this revision')
    # Pass bytes rather than a path and parse this file only. Never resolve external pointers.
    env=UnityPy.Environment()
    asset=env.load_file(data[:len(data)],name=name)
    if not isinstance(getattr(asset,'objects',None),dict):
        raise ValueError('UnityPy did not recognize the serialized file')
    return asset

def unitypy_value(obj, *, name_only=False):
    """Use UnityPy's schema with the same bounded decoder as the native path."""
    data=obj.reader.view
    start,size=obj.byte_start,obj.byte_size
    if start<0 or size>MAX_BLOCK or start+size>len(data):
        raise ValueError('UnityPy object extent outside decode limit')
    remaining=MAX_TREE_NODES

    def convert(node,depth=0):
        nonlocal remaining
        remaining-=1
        if remaining<0 or depth>MAX_VALUE_DEPTH:raise ValueError('UnityPy schema budget exceeded')
        return (node.m_Type,node.m_Name,node.m_ByteSize,node.m_MetaFlag or 0,
                [convert(child,depth+1) for child in node.m_Children])

    tree=convert(obj._get_typetree_node())
    reader=Reader(Span(data,start,size),obj.reader.endian)
    if name_only:return object_name(reader,tree,int(obj.type.value))
    result=_whole_value(reader,tree)
    if reader.pos!=size:raise ValueError(f'UnityPy schema consumed {reader.pos}/{size} bytes')
    return result

def unitypy_objects(path, *, include_compute=False, include_materials=True, on_node=None):
    with fallback_files(path) as (_,files):
        for name,flag,data in files:
            if on_node is not None:on_node(name,flag,len(data))
            if not flag&4:continue
            try:asset=unitypy_serialized(name,data)
            except Exception as ex:
                yield name,0,0,'',None,None,str(ex)
                continue
            for obj in asset.objects.values():
                cl=int(obj.type.value)
                if not (cl==48 or (include_materials and cl==21) or (include_compute and cl==72)):continue
                try:
                    yield name,obj.path_id,cl,str(asset.unity_version),str(asset.target_platform),unitypy_value(obj),None
                except Exception as ex:
                    yield name,obj.path_id,cl,str(asset.unity_version),str(asset.target_platform),None,str(ex)
