//! Range-based input. Keep two decoded blocks in memory and spool oversized
//! LZMA streams into anonymous files shared by all nodes of this bundle.
use super::{directory, Cursor, BLOCK, MIB};
use crate::{export::need, pipeline::*};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, HashSet, VecDeque},
    fs::File,
    io::{BufReader, Read, Seek, SeekFrom, Write},
    path::Path,
};
const MAX: usize = 2048 * MIB;
#[derive(Clone)]
pub(super) struct Node {
    pub name: String,
    pub flags: u32,
    pub start: usize,
    pub len: usize,
}
struct Block {
    start: usize,
    size: usize,
    offset: usize,
    packed: usize,
    mode: u16,
}
pub(super) struct Bundle {
    file: File,
    blocks: Vec<Block>,
    cache: VecDeque<(usize, Vec<u8>)>,
    spooled: HashMap<usize, File>,
    pub nodes: Vec<Node>,
    pub info: V,
    visited: HashSet<usize>,
    decoded: usize,
}
pub(super) fn raw(file: &mut File, offset: usize, size: usize) -> R<Vec<u8>> {
    file.seek(SeekFrom::Start(offset as u64)).map_err(err)?;
    let mut data = vec![0; size];
    file.read_exact(&mut data).map_err(err)?;
    Ok(data)
}
fn lzma(input: impl Read, packed: usize, size: usize, mut output: impl Write) -> R<()> {
    need(packed >= 5, "invalid LZMA header")?;
    let mut source = BufReader::with_capacity(MIB, input.take(packed as u64));
    let mut h = [0; 5];
    source.read_exact(&mut h).map_err(err)?;
    let dict = u32::from_le_bytes(h[1..].try_into().unwrap());
    need(
        h[0] < 225 && dict as usize <= BLOCK && h[0] % 9 + (h[0] / 9) % 5 <= 4,
        "invalid LZMA properties",
    )?;
    let mut decoder =
        lzma_rust2::LzmaReader::new_with_props(source, u64::MAX, h[0], dict, None).map_err(err)?;
    let mut buf = vec![0; size.min(MIB)];
    let mut left = size;
    while left > 0 {
        let len = left.min(buf.len());
        decoder.read_exact(&mut buf[..len]).map_err(err)?;
        output.write_all(&buf[..len]).map_err(err)?;
        left -= len;
    }
    match decoder.read(&mut [0u8; 1]) {
        Ok(0) => (),
        Err(e) if e.kind() == std::io::ErrorKind::UnexpectedEof => (),
        _ => return Err("LZMA output exceeds declared size".into()),
    }
    let (source, unused) = decoder.into_parts();
    need(
        unused.is_empty() && source.buffer().is_empty() && source.get_ref().limit() == 0,
        "trailing LZMA data",
    )
}
fn decompress(file: &mut File, offset: usize, packed: usize, size: usize, mode: u16) -> R<Vec<u8>> {
    match mode {
        0 => {
            need(packed == size, "uncompressed block size mismatch")?;
            raw(file, offset, size)
        }
        1 => {
            file.seek(SeekFrom::Start(offset as u64)).map_err(err)?;
            let mut data = Vec::with_capacity(size);
            lzma(file, packed, size, &mut data)?;
            Ok(data)
        }
        2 | 3 => {
            let src = raw(file, offset, packed)?;
            let mut data = vec![0; size];
            crate::decode(&src, &mut data).map_err(|_| "invalid LZ4 block")?;
            Ok(data)
        }
        _ => Err(format!("unsupported compression {mode}")),
    }
}
pub(super) fn string(c: &mut Cursor) -> R<String> {
    let len = c.u32().ok_or("short string length")? as usize;
    Ok(String::from_utf8_lossy(c.take(len).ok_or("truncated string")?).into_owned())
}
fn cstr(c: &mut Cursor) -> R<String> {
    Ok(String::from_utf8_lossy(c.string().ok_or("truncated string")?).into_owned())
}
pub(super) fn header(data: &[u8]) -> R<(u32, usize, usize)> {
    let mut c = Cursor::new(data, false);
    c.u32().ok_or("short header")?;
    let mut len = c.u32().ok_or("short header")? as usize;
    let version = c.u32().ok_or("short header")?;
    let mut start = c.u32().ok_or("short header")? as usize;
    need(
        c.byte().is_some_and(|b| b <= 1),
        "invalid serialized endian",
    )?;
    if version == 22 {
        c.take(7).ok_or("short header")?;
        len = c.u64().ok_or("short header")? as usize;
        start = c.u64().ok_or("short header")? as usize
    }
    Ok((version, len, start))
}
impl Bundle {
    pub fn open(path: &Path, limit: usize, legacy: bool) -> R<Self> {
        let file = File::open(path).map_err(err)?;
        let len = file.metadata().map_err(err)?.len() as usize;
        need(len > 0 && len <= MAX, "bundle size outside native limit")?;
        let mut b = Self {
            file,
            blocks: vec![],
            nodes: vec![],
            info: V::Null,
            cache: VecDeque::new(),
            spooled: HashMap::new(),
            visited: HashSet::new(),
            decoded: 0,
        };
        let bytes = raw(&mut b.file, 0, len.min(3 * 65536 + 64))?;
        if !bytes.starts_with(b"UnityFS\0") {
            if legacy && (bytes.starts_with(b"UnityWeb\0") || bytes.starts_with(b"UnityRaw\0")) {
                b.legacy(len)?;
                return Ok(b);
            }
            need(len <= limit, "serialized file size outside native limit")?;
            let (version, size, offset) = header(&bytes)?;
            need(
                (9..=22).contains(&version)
                    && size == len
                    && offset <= len
                    && offset >= if version == 22 { 48 } else { 20 },
                "unsupported native input; optional UnityPy may help",
            )?;
            b.info = json!({"format":"SerializedFile","version":version,"compression":[0]});
            b.nodes.push(Node {
                name: path
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into_owned(),
                flags: 4,
                start: 0,
                len,
            });
            return Ok(b);
        }
        let mut c = Cursor::new(&bytes, false);
        let sig = cstr(&mut c)?;
        let version = c.u32().ok_or("missing bundle version")?;
        need(
            (6..=8).contains(&version),
            format!("unsupported bundle {sig} v{version}"),
        )?;
        let (engine, unity) = (cstr(&mut c)?, cstr(&mut c)?);
        need(c.u64() == Some(len as u64), "bundle size mismatch")?;
        let cs = c.u32().ok_or("short bundle header")? as usize;
        let us = c.u32().ok_or("short bundle header")? as usize;
        let flags = c.u32().ok_or("short bundle header")?;
        let mut start = if version >= 7 {
            c.pos.next_multiple_of(16)
        } else {
            c.pos
        };
        need(
            cs > 0 && cs <= 32 * MIB && start + cs <= len && us > 0 && us <= 32 * MIB,
            "invalid bundle metadata extent",
        )?;
        let (at, end) = if flags & 128 != 0 {
            (len - cs, len - cs)
        } else {
            start += cs;
            (start - cs, len)
        };
        let info = decompress(&mut b.file, at, cs, us, (flags & 63) as u16)?;
        if flags & 512 != 0 {
            start = start.next_multiple_of(16)
        }
        let args: Vec<_> = [start, end, limit]
            .iter()
            .flat_map(|x| (*x as u64).to_le_bytes())
            .collect();
        let packet =
            directory(&info, Cursor::new(&args, true)).ok_or("invalid UnityFS directory")?;
        let mut r = Cursor::new(&packet, true);
        let mut base = 0;
        let mut modes = std::collections::BTreeSet::new();
        for _ in 0..r.u32().ok_or("missing blocks")? {
            let size = r.u32().ok_or("missing block size")? as usize;
            let packed = r.u32().ok_or("missing packed size")? as usize;
            let mode = r.u16().ok_or("missing block compression")? & 63;
            let offset = r.u64().ok_or("missing block position")? as usize;
            b.blocks.push(Block {
                size,
                packed,
                offset,
                mode,
                start: base,
            });
            base = r.u64().ok_or("missing block end")? as usize;
            modes.insert(mode);
        }
        let mut names = HashSet::new();
        for _ in 0..r.u32().ok_or("missing nodes")? {
            let start = r.u64().ok_or("missing node offset")? as usize;
            let len = r.u64().ok_or("missing node length")? as usize;
            let flags = r.u32().ok_or("missing flags")?;
            let name = string(&mut r)?;
            need(
                flags & 4 == 0 || names.insert(name.clone()),
                "duplicate serialized file identity",
            )?;
            b.nodes.push(Node {
                name,
                flags,
                start,
                len,
            })
        }
        b.info = json!({"format":sig,"version":version,"engine":engine,"unity":unity,"metadata_compression":flags&63,"compression":modes});
        Ok(b)
    }
    fn legacy(&mut self, len: usize) -> R<()> {
        need(len <= BLOCK, "legacy bundle outside fallback limit")?;
        let bytes = raw(&mut self.file, 0, len)?;
        let mut r = Cursor::new(&bytes, false);
        let kind = cstr(&mut r)?;
        let version = r.u32().ok_or("short legacy header")?;
        let (engine, unity) = (cstr(&mut r)?, cstr(&mut r)?);
        need((1..=5).contains(&version), "unsupported legacy version")?;
        if version >= 4 {
            r.take(20).ok_or("short legacy header")?;
        }
        r.u32().ok_or("short legacy header")?;
        let start = r.u32().ok_or("short legacy header")? as usize;
        r.u32().ok_or("short legacy header")?;
        let levels = r
            .count(1024)
            .filter(|n| *n > 0)
            .ok_or("invalid legacy level count")?;
        r.take(8 * (levels - 1)).ok_or("short levels")?;
        let packed = r.u32().ok_or("short legacy header")? as usize;
        let size = r.u32().ok_or("short legacy header")? as usize;
        if version >= 2 {
            need(r.u32() == Some(len as u32), "legacy bundle size mismatch")?
        }
        if version >= 3 {
            r.u32().ok_or("short legacy header")?;
        }
        need(
            start >= r.pos && packed > 0 && start + packed <= len && size > 0 && size <= BLOCK,
            "legacy bundle extent outside fallback limit",
        )?;
        let data = &bytes[start..start + packed];
        let web = kind == "UnityWeb";
        let payload = if web {
            need(packed >= 13, "truncated legacy LZMA header")?;
            let declared = u64::from_le_bytes(data[5..13].try_into().unwrap());
            need(
                declared == size as u64 || declared == u64::MAX,
                "legacy LZMA size mismatch",
            )?;
            let mut v = vec![];
            lzma((&data[..5]).chain(&data[13..]), packed - 8, size, &mut v)?;
            v
        } else {
            data.to_vec()
        };
        let mut dir = Cursor::new(&payload, false);
        for _ in 0..dir.count(50000).ok_or("invalid legacy directory")? {
            let name = cstr(&mut dir)?;
            let start = dir.u32().ok_or("missing legacy offset")? as usize;
            let len = dir.u32().ok_or("missing legacy length")? as usize;
            let slice = payload
                .get(start..start + len)
                .ok_or("legacy directory entry outside data")?;
            let flags = if header(slice).is_ok_and(|(v, n, o)| {
                (9..=22).contains(&v) && n == len && o <= n && o >= if v == 22 { 48 } else { 20 }
            }) {
                4
            } else {
                0
            };
            self.nodes.push(Node {
                name,
                start,
                len,
                flags,
            })
        }
        need(
            self.nodes.iter().all(|n| n.start >= dir.pos),
            "legacy directory entry outside data",
        )?;
        self.blocks.push(Block {
            start: 0,
            size: payload.len(),
            offset: start,
            packed,
            mode: 0,
        });
        self.cache.push_back((0, payload));
        self.info = json!({"format":kind,"version":version,"engine":engine,"unity":unity,"compression":[web as u8]});
        Ok(())
    }
    pub fn range(&mut self, mut at: usize, size: usize) -> R<Vec<u8>> {
        if self.blocks.is_empty() {
            return raw(&mut self.file, at, size);
        }
        let end = at.checked_add(size).ok_or("invalid range")?;
        let mut out = Vec::with_capacity(size);
        while at < end {
            let i = self
                .blocks
                .partition_point(|b| b.start <= at)
                .checked_sub(1)
                .ok_or("invalid block")?;
            let b = &self.blocks[i];
            let local = at - b.start;
            need(local < b.size, "range outside block")?;
            let take = (end - at).min(b.size - local);
            self.visited.insert(i);
            if b.mode == 1 && b.packed.max(b.size) > BLOCK {
                if let std::collections::hash_map::Entry::Vacant(slot) = self.spooled.entry(i) {
                    let mut f = tempfile::tempfile().map_err(err)?;
                    self.file
                        .seek(SeekFrom::Start(b.offset as u64))
                        .map_err(err)?;
                    lzma(&mut self.file, b.packed, b.size, &mut f)?;
                    slot.insert(f);
                    self.decoded += b.size;
                }
                out.extend(raw(self.spooled.get_mut(&i).unwrap(), local, take)?)
            } else {
                if let Some(pos) = self.cache.iter().position(|(j, _)| *j == i) {
                    let old = self.cache.remove(pos).unwrap();
                    self.cache.push_front(old)
                } else {
                    if self.cache.len() == 2 {
                        self.cache.pop_back();
                    }
                    let bytes = decompress(&mut self.file, b.offset, b.packed, b.size, b.mode)?;
                    self.decoded += b.size;
                    self.cache.push_front((i, bytes))
                }
                out.extend_from_slice(&self.cache[0].1[local..local + take])
            }
            at += take;
        }
        Ok(out)
    }
    pub fn stats(&self) -> String {
        format!("UnityFS selective read: {}/{} unique blocks; {}/{} uncompressed bytes touched; {} bytes decoded incl. cache misses",self.visited.len(),self.blocks.len(),self.visited.iter().map(|&i|self.blocks[i].size).sum::<usize>(),self.blocks.iter().map(|b|b.size).sum::<usize>(),self.decoded)
    }
}
