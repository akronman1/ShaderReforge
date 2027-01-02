//! Native object stream. Only the current file's plans and pending object
//! extents survive between calls. Decoded values are borrowed by the host
//! only during its synchronous callback.
use super::{
    blob,
    bundle::{self, Bundle, Node},
    decode, serialized, word, Cursor, BLOCK, MIB,
};
use crate::{
    export::need,
    pipeline::{err, R},
};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, VecDeque},
    panic::{catch_unwind, AssertUnwindSafe},
    path::Path,
    slice,
};

struct Tree {
    kind: String,
    name: String,
    size: i32,
    flags: u32,
    children: Vec<Tree>,
}
impl Tree {
    fn embedded(r: &mut Cursor, common: &V, wanted: bool) -> Option<Option<Self>> {
        let n = r.count(100_000)?;
        let mut rows = Cursor::new(r.take(n * 17)?, true);
        let count = r.count(200_000)?;
        let mut local = Vec::new();
        for _ in 0..count {
            local.push(bundle::string(r).ok()?)
        }
        if !wanted || n == 0 {
            return Some(None);
        }
        let lookup = |id: u32| {
            if id >> 31 == 0 {
                return local.get(id as usize).cloned();
            }
            let key = (id & 0x7fff_ffff).to_string();
            Some(
                common[&key]
                    .as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| format!("common_{key}")),
            )
        };
        let mut stack: Vec<Self> = vec![];
        let mut remaining = 32 * MIB;
        for _ in 0..n {
            let depth = rows.byte()? as usize;
            while stack.len() > depth {
                let child = stack.pop()?;
                stack.last_mut()?.children.push(child)
            }
            let kind = lookup(rows.u32()?)?;
            let name = lookup(rows.u32()?)?;
            remaining = remaining.checked_sub(kind.len() + name.len())?;
            stack.push(Self {
                kind,
                name,
                size: rows.u32()? as i32,
                flags: rows.u32()?,
                children: vec![],
            });
        }
        while stack.len() > 1 {
            let child = stack.pop()?;
            stack.last_mut()?.children.push(child)
        }
        Some(stack.pop())
    }
    fn cached(v: &V, depth: usize, remaining: &mut usize) -> Option<Self> {
        *remaining = remaining.checked_sub(1)?;
        if depth > 96 || v.as_array()?.len() != 5 {
            return None;
        }
        if v[0].as_str()?.chars().count() > 4096 || v[1].as_str()?.chars().count() > 4096 {
            return None;
        }
        Some(Self {
            kind: v[0].as_str()?.into(),
            name: v[1].as_str()?.into(),
            size: v[2].as_i64()?.try_into().ok()?,
            flags: v[3].as_i64()? as u32,
            children: v[4]
                .as_array()?
                .iter()
                .map(|c| Self::cached(c, depth + 1, remaining))
                .collect::<Option<_>>()?,
        })
    }
    fn emit(&self, plan: &mut Vec<u8>, count: &mut usize, property: bool) -> Option<()> {
        let mut nested: &[Tree] = &[];
        let mut flags = self.flags;
        let op = match self.kind.as_str() {
            "string" => {
                flags |= 0x4000;
                b's'
            }
            "TypelessData" => {
                flags |= 0x4000;
                b'p'
            }
            "bool" | "char" | "UInt8" => b'B',
            "SInt8" => b'b',
            "short" | "SInt16" => b'h',
            "UInt16" | "unsigned short" => b'H',
            "int" | "SInt32" => b'i',
            "unsigned int" | "UInt32" => b'I',
            "long long" | "SInt64" => b'q',
            "unsigned long long" | "UInt64" => b'Q',
            "float" => b'f',
            "double" => b'd',
            kind if kind == "Array" || self.children.first().is_some_and(|c| c.kind == "Array") => {
                let a = if kind == "Array" {
                    self
                } else {
                    &self.children[0]
                };
                flags |= a.flags;
                let elem = a.children.get(1)?;
                if matches!(elem.kind.as_str(), "UInt8" | "char") && elem.flags & 0x4000 == 0 {
                    b'p'
                } else {
                    nested = std::slice::from_ref(elem);
                    b'a'
                }
            }
            _ if !self.children.is_empty() => {
                nested = &self.children;
                b'o'
            }
            _ if self.size >= 0 => b'x',
            _ => return None,
        };
        let mut bits = ((flags & 0x4000) != 0) as u8;
        if self.name == "m_Type" {
            if matches!(op, b'd' | b'f') {
                return None;
            }
            bits |= 2
        }
        if property && op == b'f' && self.name == "m_DefValue[0]" {
            bits |= 4
        }
        *count += 1;
        plan.extend([op, bits]);
        plan.extend(self.size.to_le_bytes());
        let mark = plan.len();
        word(plan, 0);
        blob(plan, &serde_json::to_vec(&self.name).ok()?);
        if plan.len() > 8 * MIB || *count > 200000 {
            return None;
        }
        let property = op == b'o' && nested.iter().any(|c| c.name == "m_DefTexture");
        for c in nested {
            c.emit(plan, count, property)?
        }
        plan[mark..mark + 4].copy_from_slice(&(*count as u32).to_le_bytes());
        Some(())
    }
}

struct Plan {
    bytes: Vec<u8>,
    offsets: Vec<usize>,
}
impl Plan {
    fn new(tree: Tree, le: bool) -> Option<Self> {
        let mut bytes = vec![(!le) as u8];
        let mut count = 0;
        tree.emit(&mut bytes, &mut count, false)?;
        let mut r = Cursor::new(&bytes, true);
        r.byte()?;
        let mut offsets = Vec::with_capacity(count);
        for _ in 0..count {
            offsets.push(r.pos);
            r.take(10)?;
            let n = r.u32()? as usize;
            r.take(n)?;
        }
        Some(Self { bytes, offsets })
    }
    fn field(&self, i: usize) -> Option<(u8, u8, usize, usize, &[u8])> {
        let mut r = Cursor::new(self.bytes.get(*self.offsets.get(i)?..)?, true);
        let head = (r.byte()?, r.byte()?, r.u32()? as usize, r.u32()? as usize);
        let n = r.u32()? as usize;
        Some((head.0, head.1, head.2, head.3, r.take(n)?))
    }
    fn skip(&self, r: &mut Cursor, i: usize, budget: &mut usize, depth: usize) -> Option<()> {
        if depth > 96 {
            return None;
        }
        *budget = budget.checked_sub(1)?;
        let (op, flags, size, end, _) = self.field(i)?;
        match op {
            b'p' | b's' => {
                let n = r.count(BLOCK)?;
                r.take(n)?;
            }
            b'a' => {
                let n = r.count(2_000_000)?;
                for _ in 0..n {
                    self.skip(r, i + 1, budget, depth + 1)?
                }
            }
            b'o' => {
                let mut j = i + 1;
                while j < end {
                    self.skip(r, j, budget, depth + 1)?;
                    j = self.field(j)?.3;
                }
            }
            _ => {
                let width = match op {
                    b'x' => size,
                    b'B' | b'b' => 1,
                    b'h' | b'H' => 2,
                    b'q' | b'Q' | b'd' => 8,
                    _ => 4,
                };
                r.take(width)?;
            }
        }
        if flags & 1 != 0 {
            r.align()?
        }
        Some(())
    }
    fn name(&self, data: &[u8]) -> Option<String> {
        let mut r = Cursor::new(data, self.bytes[0] == 0);
        let mut budget = data.len().clamp(100000, 5000000);
        let mut i = 1;
        let mut end = self.field(0)?.3;
        let mut parsed = false;
        let mut name = String::new();
        while i < end {
            let (op, _, _, next, key) = self.field(i)?;
            if !parsed && key == br#""m_ParsedForm""# {
                parsed = true;
                end = next;
                i += 1;
                continue;
            }
            if key == br#""m_Name""# && op == b's' {
                let n = r.count(4096)?;
                let value = String::from_utf8_lossy(r.take(n)?).into_owned();
                if parsed {
                    return Some(if value.is_empty() { name } else { value });
                }
                name = value;
                r.align()?;
            } else {
                self.skip(&mut r, i, &mut budget, 0)?
            }
            i = next;
        }
        Some(name)
    }
}

struct Row {
    pid: i64,
    offset: usize,
    size: usize,
    index: usize,
}
struct Index {
    unity: String,
    platform: i32,
    le: bool,
    types: Vec<(i32, Result<Plan, &'static str>)>,
    rows: VecDeque<Row>,
    total: usize,
    current: usize,
}
fn wanted(cl: i32, options: &V) -> bool {
    cl == 48 || cl == 21 && options["materials"] == true || cl == 72 && options["compute"] == true
}
impl Index {
    fn parse(
        r: &mut Cursor,
        version: u32,
        node: &Node,
        options: &V,
        schemas: &HashMap<String, V>,
    ) -> Option<Self> {
        let le = r.byte()? == 0;
        let unity = bundle::string(r).ok()?;
        let platform = r.u32()? as i32;
        let embedded = r.byte()? != 0;
        let mut types = vec![];
        let mut remaining = 64 * MIB;
        for _ in 0..r.count(100000)? {
            let cl = r.u32()? as i32;
            let stripped = r.byte()?;
            let script = r.u16()? as i16;
            let digest = r.take(16)?;
            let target = wanted(cl, options);
            let mut tree = if embedded {
                Tree::embedded(r, &options["common"], target)?
            } else {
                None
            };
            if target && tree.is_none() && !schemas.is_empty() && digest.iter().any(|b| *b != 0) {
                let hash = digest
                    .iter()
                    .map(|b| format!("{b:02x}"))
                    .collect::<String>();
                let key = json!([
                    version,
                    unity,
                    platform,
                    if le { "<" } else { ">" },
                    cl,
                    stripped,
                    script,
                    hash
                ]);
                if let Some(raw) = schemas.get(&key.to_string()) {
                    tree = Some(Tree::cached(raw, 0, &mut 200000)?)
                }
            }
            let plan = match tree {
                Some(t) => Plan::new(t,le).ok_or("unsupported type tree field or decoding plan limit exceeded"),
                None => Err("stripped type tree; exact embedded schema unavailable; use --schema-cache or explicit UnityPy fallback"),
            };
            if let Ok(p) = &plan {
                remaining = remaining.checked_sub(p.bytes.len())?
            }
            types.push((cl, plan))
        }
        let mut rows = VecDeque::new();
        let mut total = 0;
        for _ in 0..r.count(500000)? {
            let pid = r.u64()? as i64;
            let offset = node.start.checked_add(r.u64()? as usize)?;
            let size = r.u32()? as usize;
            let index = r.u32()? as usize;
            let cl = types.get(index)?.0;
            if cl == 48 {
                total += 1
            }
            if wanted(cl, options) {
                rows.push_back(Row {
                    pid,
                    offset,
                    size,
                    index,
                })
            }
        }
        Some(Self {
            unity,
            platform,
            le,
            types,
            rows,
            total,
            current: 0,
        })
    }
}
struct Stream {
    bundle: Bundle,
    options: V,
    schemas: HashMap<String, V>,
    index: Option<Index>,
}
type Send = extern "C" fn(*const u8, usize) -> i32;
type Receive = extern "C" fn(*const u8, usize, *const u8, usize, *const u8, usize) -> i32;
fn send_bytes(send: Send, bytes: &[u8]) -> i32 {
    send(bytes.as_ptr(), bytes.len())
}
impl Stream {
    fn open(bytes: &[u8], send: Send) -> R<Self> {
        let mut options: V = serde_json::from_slice(bytes).map_err(err)?;
        let path = Path::new(options["path"].as_str().ok_or("missing source path")?);
        let limit = options["limit"].as_u64().ok_or("missing file limit")? as usize;
        need(limit <= 2048 * MIB, "invalid read limit")?;
        let bundle = Bundle::open(path, limit, options["legacy"] == true)?;
        let mut schemas = HashMap::new();
        if let V::Array(rows) = options["schemas"].take() {
            for mut row in rows {
                schemas.insert(row[0].to_string(), row[1].take());
            }
        }
        let nodes: Vec<_> = bundle
            .nodes
            .iter()
            .map(|n| (&n.name, n.flags, n.len))
            .collect();
        let header = serde_json::to_vec(&(&bundle.info, nodes)).map_err(err)?;
        need(send_bytes(send, &header) == 1, "directory callback failed")?;
        Ok(Self {
            bundle,
            options,
            schemas,
            index: None,
        })
    }
    fn select(&mut self, i: usize) -> R<()> {
        self.index = None;
        let node = self
            .bundle
            .nodes
            .get(i)
            .ok_or("invalid file index")?
            .clone();
        let head = self.bundle.range(node.start, node.len.min(48))?;
        let (version, size, start) = bundle::header(&head)?;
        need(
            matches!(version, 17 | 21 | 22),
            format!("unsupported serialized file version {version}"),
        )?;
        need(
            size == node.len && start <= size && start <= 128 * MIB + 48,
            "invalid serialized file extent",
        )?;
        let data = self.bundle.range(node.start, start)?;
        let packet = serialized(&data, Cursor::new(&(size as u64).to_le_bytes(), true))
            .ok_or("invalid serialized metadata")?;
        self.index = Some(
            Index::parse(
                &mut Cursor::new(&packet, true),
                version,
                &node,
                &self.options,
                &self.schemas,
            )
            .ok_or("invalid serialized type tree")?,
        );
        Ok(())
    }
    fn next(&mut self, filter: Send, receive: Receive) -> R<i32> {
        let index = self.index.as_mut().ok_or("missing serialized file")?;
        let Some(row) = index.rows.pop_front() else {
            return Ok(0);
        };
        let (cl, plan) = &index.types[row.index];
        if *cl == 48 {
            index.current += 1
        }
        let mut name = None;
        let mut exclusion = None;
        let mut data = Vec::new();
        let decoded = (|| -> R<Vec<u8>> {
            let plan = plan.as_ref().map_err(|e| (*e).to_owned())?;
            need(row.size <= BLOCK, "object size outside native limit")?;
            data = self.bundle.range(row.offset, row.size)?;
            if *cl == 48 && self.options["filter"] == true {
                if let Some(s) = plan.name(&data).filter(|s| !s.is_empty()) {
                    let policy = &self.options["selection"];
                    let skip = if policy.is_object() {
                        exclusion = crate::selection::reason(&s, policy);
                        exclusion.is_some()
                    } else {
                        // Custom filters supplied by standalone reader clients.
                        match send_bytes(filter, s.as_bytes()) {
                            1 => true,
                            0 => false,
                            _ => return Err("shader filter failed".into()),
                        }
                    };
                    if skip {
                        name = Some(s);
                        return Ok(vec![]);
                    }
                }
            }
            decode(&data, Cursor::new(&plan.bytes, true)).ok_or_else(|| {
                format!(
                    "invalid type tree or object size mismatch ({} bytes)",
                    row.size
                )
            })
        })();
        let (packet, error) = match decoded {
            Ok(p) => (p, None),
            Err(e) => (vec![], Some(e)),
        };
        let meta = serde_json::to_vec(&(
            row.pid,
            cl,
            &index.unity,
            index.platform,
            index.le,
            name,
            error,
            index.current,
            index.total,
            exclusion,
        ))
        .map_err(err)?;
        Ok(receive(
            meta.as_ptr(),
            meta.len(),
            packet.as_ptr(),
            packet.len(),
            data.as_ptr(),
            data.len(),
        ))
    }
}

// The handle is owned by a single context manager. No borrowed host buffers
// are retained, and the host serializes access through its reader lock.
#[no_mangle]
pub unsafe extern "C" fn sr_reader_open_v1(
    ptr: *const u8,
    len: usize,
    send: Send,
) -> *mut std::ffi::c_void {
    if ptr.is_null() || len > 128 * MIB {
        return std::ptr::null_mut();
    }
    match catch_unwind(|| Stream::open(slice::from_raw_parts(ptr, len), send)) {
        Ok(Ok(stream)) => Box::into_raw(Box::new(stream)).cast(),
        Ok(Err(e)) => {
            send_bytes(send, e.as_bytes());
            std::ptr::null_mut()
        }
        Err(_) => std::ptr::null_mut(),
    }
}
#[no_mangle]
pub unsafe extern "C" fn sr_reader_v1(
    handle: *mut std::ffi::c_void,
    op: u32,
    i: usize,
    at: usize,
    len: usize,
    send: Send,
    receive: Receive,
) -> i32 {
    if handle.is_null() {
        return -1;
    }
    let handle = handle.cast::<Stream>();
    match catch_unwind(AssertUnwindSafe(|| -> R<i32> {
        if op == 0 {
            drop(Box::from_raw(handle));
            return Ok(1);
        }
        let stream = &mut *handle;
        match op {
            1 => {
                let node = stream.bundle.nodes.get(i).ok_or("invalid file index")?;
                need(at <= node.len && len <= node.len - at, "invalid file range")?;
                let start = node.start + at;
                Ok(send_bytes(send, &stream.bundle.range(start, len)?))
            }
            2 => {
                stream.select(i)?;
                Ok(1)
            }
            3 => stream.next(send, receive),
            4 => Ok(send_bytes(send, stream.bundle.stats().as_bytes())),
            _ => Err("invalid reader operation".into()),
        }
    })) {
        Ok(Ok(n)) => n,
        Ok(Err(e)) => {
            if op != 3 {
                send_bytes(send, e.as_bytes());
            }
            -1
        }
        Err(_) => -1,
    }
}

// Validate a persisted registry once, retaining the first origin for each
// exact key. Conflicting entries can never supply a stripped type tree.
pub(super) fn registry(data: &[u8]) -> Option<Vec<u8>> {
    let mut doc: V = serde_json::from_slice(data).ok()?;
    if doc["version"] != 1 {
        return None;
    }
    let V::Array(rows) = doc["schemas"].take() else {
        return None;
    };
    if rows.len() > 4096 {
        return None;
    }
    let mut unique = serde_json::Map::new();
    for row in rows {
        let key = &row["key"];
        if key.as_array()?.len() != 8
            || !key[0].is_i64()
            || !key[1].is_string()
            || !key[2].is_i64()
            || !matches!(key[3].as_str()?, "<" | ">")
            || !matches!(key[4].as_i64()?, 21 | 48 | 72)
            || !key[5].is_i64()
            || !key[6].is_i64()
        {
            return None;
        }
        let hash = key[7].as_str()?;
        if hash.len() != 32
            || !hash
                .bytes()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        {
            return None;
        }
        if hash.bytes().all(|b| b == b'0') || row["tree"].is_null() {
            continue;
        }
        Tree::cached(&row["tree"], 0, &mut 200000)?;
        let id = key.to_string();
        if let Some(old) = unique.get(&id) {
            if old["tree"] != row["tree"] {
                return None;
            }
        } else {
            unique.insert(id, row);
        }
    }
    if let Some(conflicts) = doc.get("conflicts") {
        for key in conflicts.as_array()? {
            unique.shift_remove(&key.to_string());
        }
    }
    doc["schemas"] = V::Array(unique.into_iter().map(|(_, v)| v).collect());
    serde_json::to_vec(&doc).ok()
}
