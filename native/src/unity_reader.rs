//! Bounded UnityFS directory, SerializedFile metadata and TypeTree decoding.
//! Offsets are relative to the supplied slice. No input survives the call.
#[path = "bundle.rs"]
mod bundle;
#[path = "objects.rs"]
mod objects;
use std::{
    collections::{HashMap, HashSet},
    io::Write,
    slice,
};
const MIB: usize = 1 << 20;
const BLOCK: usize = 256 * MIB;
const OUTPUT: usize = 64 * MIB;

struct Cursor<'a> {
    data: &'a [u8],
    pos: usize,
    le: bool,
}
impl<'a> Cursor<'a> {
    fn new(data: &'a [u8], le: bool) -> Self {
        Self { data, pos: 0, le }
    }
    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let end = self.pos.checked_add(n)?;
        let bytes = self.data.get(self.pos..end)?;
        self.pos = end;
        Some(bytes)
    }
    fn align(&mut self) -> Option<()> {
        self.take((4 - self.pos % 4) % 4)?;
        Some(())
    }
    fn byte(&mut self) -> Option<u8> {
        Some(self.take(1)?[0])
    }
    fn u16(&mut self) -> Option<u16> {
        let b = self.take(2)?.try_into().ok()?;
        Some(if self.le {
            u16::from_le_bytes(b)
        } else {
            u16::from_be_bytes(b)
        })
    }
    fn u32(&mut self) -> Option<u32> {
        let b = self.take(4)?.try_into().ok()?;
        Some(if self.le {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        })
    }
    fn u64(&mut self) -> Option<u64> {
        let b = self.take(8)?.try_into().ok()?;
        Some(if self.le {
            u64::from_le_bytes(b)
        } else {
            u64::from_be_bytes(b)
        })
    }
    fn count(&mut self, max: usize) -> Option<usize> {
        let n = self.u32()? as usize;
        (n <= max).then_some(n)
    }
    fn string(&mut self) -> Option<&'a [u8]> {
        let n = self.data[self.pos..]
            .iter()
            .take(65536)
            .position(|&b| b == 0)?;
        Some(&self.take(n + 1)?[..n])
    }
}
fn word(out: &mut Vec<u8>, n: usize) {
    out.extend((n as u32).to_le_bytes())
}
fn blob(out: &mut Vec<u8>, s: &[u8]) {
    word(out, s.len());
    out.extend(s)
}

fn directory(data: &[u8], mut args: Cursor) -> Option<Vec<u8>> {
    let mut pos = args.u64()?;
    let end = args.u64()?;
    let limit = args.u64()?;
    let mut r = Cursor::new(data, false);
    r.take(16)?;
    let mut out = Vec::new();
    let mut expanded = 0u64;
    let blocks = r.count(100_000)?;
    word(&mut out, blocks);
    for _ in 0..blocks {
        let u = r.u32()?;
        let c = r.u32()?;
        let mode = r.u16()?;
        let cap = if mode & 63 == 1 {
            1u32 << 31
        } else {
            BLOCK as u32
        };
        if u == 0 || c == 0 || u.max(c) > cap {
            return None;
        }
        expanded += u as u64;
        out.extend(u.to_le_bytes());
        out.extend(c.to_le_bytes());
        out.extend(mode.to_le_bytes());
        out.extend(pos.to_le_bytes());
        out.extend(expanded.to_le_bytes());
        pos = pos.checked_add(c as u64)?;
        if pos > end || expanded > limit {
            return None;
        }
    }
    let nodes = r.count(50_000)?;
    word(&mut out, nodes);
    for _ in 0..nodes {
        let offset = r.u64()?;
        let size = r.u64()?;
        if offset.checked_add(size)? > expanded {
            return None;
        }
        out.extend(offset.to_le_bytes());
        out.extend(size.to_le_bytes());
        out.extend(r.u32()?.to_le_bytes());
        blob(&mut out, r.string()?);
    }
    Some(out)
}

// Resolve local string offsets once per tree. Shared IDs keep their high bit
// and use the same common string dictionary as the Python reader.
fn tree(
    r: &mut Cursor,
    version: u32,
    nodes: &mut usize,
    strings: &mut usize,
    out: &mut Vec<u8>,
) -> Option<()> {
    let n = r.count(100_000)?;
    let size = r.count(10_000_000)?;
    *nodes = nodes.checked_sub(n)?;
    *strings = strings.checked_sub(size)?;
    let width = if version >= 19 { 32 } else { 24 };
    let mut rows = Cursor::new(r.take(n * width)?, r.le);
    let buf = r.take(size)?;
    let mut local = HashMap::new();
    let mut names = Vec::new();
    let mut depth = 0;
    word(out, n);
    for _ in 0..n {
        rows.take(2)?;
        let level = rows.byte()? as usize;
        if level > depth || level > 128 {
            return None;
        }
        depth = level + 1;
        out.push(level as u8);
        rows.byte()?;
        for _ in 0..2 {
            let id = rows.u32()?;
            if id >> 31 != 0 {
                out.extend(id.to_le_bytes());
                continue;
            }
            let index = local.len();
            if let std::collections::hash_map::Entry::Vacant(slot) = local.entry(id) {
                let s = buf.get(id as usize..)?;
                let len = s.iter().take(4096).position(|&b| b == 0)?;
                *strings = strings.checked_sub(4 * len)?;
                blob(&mut names, &s[..len]);
                slot.insert(index);
            }
            word(out, *local.get(&id)?);
        }
        out.extend(rows.u32()?.to_le_bytes());
        rows.take(4)?;
        out.extend(rows.u32()?.to_le_bytes());
        rows.take(width - 24)?;
    }
    word(out, local.len());
    out.extend(names);
    Some(())
}

fn serialized(data: &[u8], mut args: Cursor) -> Option<Vec<u8>> {
    let mut r = Cursor::new(data, false);
    let mut ms = r.u32()?;
    let mut size = r.u32()? as u64;
    let version = r.u32()?;
    let mut offset = r.u32()? as u64;
    let endian = r.byte()?;
    r.take(3)?;
    if version == 22 {
        ms = r.u32()?;
        size = r.u64()?;
        offset = r.u64()?;
        r.take(8)?;
    } else if !matches!(version, 17 | 21) {
        return None;
    }
    if size != args.u64()?
        || offset != data.len() as u64
        || offset > size
        || endian > 1
        || ms == 0
        || ms as usize > 128 * MIB
        || data.len() - r.pos > 128 * MIB
    {
        return None;
    }
    r.le = endian == 0;
    let mut out = Vec::new();
    out.push(endian);
    blob(&mut out, r.string()?);
    out.extend(r.u32()?.to_le_bytes());
    let embedded = r.byte()? != 0;
    out.push(embedded as u8);
    let types = r.count(100_000)?;
    word(&mut out, types);
    let mut nodes = 200_000;
    let mut strings = 32 * MIB;
    for _ in 0..types {
        let class = r.u32()?;
        out.extend(class.to_le_bytes());
        out.push(r.byte()?);
        out.extend(r.u16()?.to_le_bytes());
        if class == 114 {
            r.take(16)?;
        }
        out.extend(r.take(16)?);
        if embedded {
            tree(&mut r, version, &mut nodes, &mut strings, &mut out)?;
            if version >= 21 {
                let count = r.count(100_000)?;
                r.take(4 * count)?;
            }
        }
    }
    let count = r.count(500_000)?;
    let mut seen = HashSet::new();
    word(&mut out, count);
    for _ in 0..count {
        r.align()?;
        let pid = r.u64()?;
        let start = offset.checked_add(if version == 22 {
            r.u64()?
        } else {
            r.u32()? as u64
        })?;
        let len = r.u32()?;
        let index = r.u32()?;
        if index as usize >= types || start.checked_add(len as u64)? > size || !seen.insert(pid) {
            return None;
        }
        out.extend(pid.to_le_bytes());
        out.extend(start.to_le_bytes());
        out.extend(len.to_le_bytes());
        out.extend(index.to_le_bytes());
    }
    Some(out)
}

// Preorder schema. end is the first row after this subtree, key is an
// already JSON-quoted field name. Both reader paths share the plan format.
struct Field<'a> {
    op: u8,
    flags: u8,
    size: usize,
    end: usize,
    key: &'a [u8],
}
struct Decoder<'a> {
    input: Cursor<'a>,
    fields: Vec<Field<'a>>,
    values: usize,
    heap: usize,
    payload: usize,
    json: Vec<u8>,
    refs: Vec<u8>,
}
impl Decoder<'_> {
    // Bare NaN is a reference token, never an actual number. Keep binary data,
    // text decoding and exact IEEE float representations in the original slice.
    fn reference(&mut self, op: u8, n: usize) -> Option<()> {
        self.refs.push(op);
        word(&mut self.refs, self.input.pos);
        word(&mut self.refs, n);
        self.input.take(n)?;
        self.json.extend(b"NaN");
        Some(())
    }
    fn value(&mut self, i: usize, depth: usize) -> Option<()> {
        if depth > 96 || self.json.len() + self.refs.len() > OUTPUT {
            return None;
        }
        self.values = self.values.checked_sub(1)?;
        self.heap = self.heap.checked_sub(40)?;
        let Field {
            op,
            flags,
            size,
            end,
            ..
        } = *self.fields.get(i)?;
        match op {
            b'B' => write!(self.json, "{}", self.input.byte()?).ok()?,
            b'b' => write!(self.json, "{}", self.input.byte()? as i8).ok()?,
            b'h' => write!(self.json, "{}", self.input.u16()? as i16).ok()?,
            b'H' => write!(self.json, "{}", self.input.u16()?).ok()?,
            b'i' => write!(self.json, "{}", self.input.u32()? as i32).ok()?,
            b'I' => write!(self.json, "{}", self.input.u32()?).ok()?,
            b'q' => write!(self.json, "{}", self.input.u64()? as i64).ok()?,
            b'Q' => write!(self.json, "{}", self.input.u64()?).ok()?,
            b'f' => self.reference(op, 4)?,
            b'd' => self.reference(op, 8)?,
            b's' | b'x' | b'p' => {
                let n = if op == b'x' {
                    size
                } else {
                    self.input
                        .count(if op == b's' { 64 * MIB } else { BLOCK })?
                };
                if op == b's' {
                    self.heap = self.heap.checked_sub(4 * n)?;
                }
                self.payload = self.payload.checked_sub(n)?;
                self.reference(op, n)?;
            }
            b'a' => {
                let n = self.input.count(self.values)?;
                self.heap = self.heap.checked_sub(64 + 16 * n)?;
                self.json.push(b'[');
                for j in 0..n {
                    if j > 0 {
                        self.json.push(b',')
                    }
                    let start = self.input.pos;
                    self.value(i + 1, depth + 1)?;
                    if self.input.pos == start && n > 1 {
                        return None;
                    }
                }
                self.json.push(b']');
            }
            b'o' => {
                self.heap = self.heap.checked_sub(64)?;
                self.json.push(b'{');
                let mut child = i + 1;
                let mut integer = false;
                while child < end {
                    self.heap = self.heap.checked_sub(72)?;
                    if child > i + 1 {
                        self.json.push(b',')
                    }
                    let field = self.fields.get(child)?;
                    let next = field.end;
                    let role = field.flags;
                    if integer && role & 4 != 0 {
                        self.heap = self.heap.checked_sub(72)?;
                        let bits = self.input.u32()? as i32;
                        self.input.pos -= 4;
                        write!(self.json, "\"integer_default_bits\":{bits},").ok()?;
                    }
                    self.json.extend(field.key);
                    self.json.push(b':');
                    let start = self.json.len();
                    self.value(child, depth + 1)?;
                    if role & 2 != 0 {
                        integer = &self.json[start..] == b"5";
                    }
                    child = next;
                }
                self.json.push(b'}');
            }
            _ => return None,
        }
        if flags & 1 != 0 {
            self.input.align()?;
        }
        Some(())
    }
}
fn decode(data: &[u8], mut plan: Cursor) -> Option<Vec<u8>> {
    let le = plan.byte()? == 0;
    let mut fields = Vec::new();
    while plan.pos < plan.data.len() {
        if fields.len() >= 200_000 {
            return None;
        }
        let op = plan.byte()?;
        let flags = plan.byte()?;
        let size = plan.u32()? as usize;
        let end = plan.count(200_000)?;
        let n = plan.count(65536)?;
        if end <= fields.len() {
            return None;
        }
        fields.push(Field {
            op,
            flags,
            size,
            end,
            key: plan.take(n)?,
        });
    }
    if fields.first()?.end != fields.len() {
        return None;
    }
    let mut d = Decoder {
        input: Cursor::new(data, le),
        fields,
        values: 1_000_000,
        heap: 96 * MIB,
        payload: BLOCK,
        json: vec![0; 4],
        refs: Vec::new(),
    };
    d.value(0, 0)?;
    if d.input.pos != data.len() || d.json.len() + d.refs.len() > OUTPUT {
        return None;
    }
    let end = d.json.len() as u32;
    d.json[..4].copy_from_slice(&end.to_le_bytes());
    d.json.extend(d.refs);
    Some(d.json)
}

/// # Safety
/// Both input buffers must remain readable for the call. The callback
/// must copy the returned packet before returning.
#[no_mangle]
pub unsafe extern "C" fn sr_unity_v1(
    op: u32,
    data: *const u8,
    n: usize,
    args: *const u8,
    m: usize,
    send: extern "C" fn(*const u8, usize) -> i32,
) -> i32 {
    if data.is_null() || args.is_null() || n > BLOCK || m > 8 * MIB {
        return 0;
    }
    std::panic::catch_unwind(|| {
        let data = slice::from_raw_parts(data, n);
        let args = Cursor::new(slice::from_raw_parts(args, m), true);
        let out = match op {
            1 if n <= 32 * MIB => directory(data, args),
            2 => serialized(data, args),
            3 => decode(data, args),
            4 if n <= OUTPUT => objects::registry(data),
            _ => None,
        }?;
        (out.len() <= OUTPUT).then(|| send(out.as_ptr(), out.len()))
    })
    .ok()
    .flatten()
    .unwrap_or(0)
}
