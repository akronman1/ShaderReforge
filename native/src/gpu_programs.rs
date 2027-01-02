//! Serialized program tables and payload identification.
#[path = "segments.rs"]
pub(crate) mod segments;
use crate::transform::{Input, ResultBytes};
const MAX: usize = 32 << 20;
fn put(out: &mut Vec<u8>, n: usize) {
    out.extend((n as u32).to_le_bytes())
}

pub fn table(bytes: &[u8]) -> ResultBytes {
    let mut p = Input(bytes);
    let wide = p.u32()? != 0;
    let count = p.u32()?;
    if !(1..=4096).contains(&count) {
        return Err(());
    }
    let sizes = (0..count).map(|_| p.u32()).collect::<Result<Vec<_>, _>>()?;
    let n = p.u32()?;
    let end = 4 + n * if wide { 12 } else { 8 };
    if n > 131072 || end > sizes[0] {
        return Err(());
    }
    let mut out = Vec::with_capacity(n * 12);
    for _ in 0..n {
        let off = p.u32()?;
        let len = p.u32()?;
        let seg = if wide { p.u32()? } else { 0 };
        if len > MAX || off + len > *sizes.get(seg).ok_or(())? || seg == 0 && off < end {
            return Err(());
        }
        for v in [off, len, seg] {
            put(&mut out, v)
        }
    }
    if !p.0.is_empty() {
        return Err(());
    }
    Ok(out)
}

pub fn unpack(bytes: &[u8]) -> ResultBytes {
    unpack_checked(bytes).map_err(|_| ())
}
pub(crate) fn unpack_checked(bytes: &[u8]) -> Result<Vec<u8>, String> {
    let mut p = Input(bytes);
    let version = p.u32().map_err(|_| "truncated program wrapper")?;
    if !(201509030..=209912310).contains(&version) {
        return Err(format!("unknown program header {}", version as i32));
    }
    let gpu = p.u32().map_err(|_| "truncated program wrapper")?;
    p.take(if version >= 201608170 { 16 } else { 12 })
        .map_err(|_| "truncated program wrapper")?;
    let mut out = Vec::new();
    put(&mut out, version);
    put(&mut out, gpu);
    let mut budget = 1usize << 20;
    for local in [false, true] {
        let count = if local && !(201806140..202012090).contains(&version) {
            0
        } else {
            p.u32().map_err(|_| "truncated program wrapper")?
        };
        if count > 8192 {
            return Err("invalid shader keyword count".into());
        }
        put(&mut out, count);
        for _ in 0..count {
            let len = p.u32().map_err(|_| "truncated program wrapper")?;
            if len > 1_000_000 {
                return Err("invalid shader keyword length".into());
            }
            budget = budget
                .checked_sub(len + 64)
                .ok_or("shader keyword budget exceeded")?;
            put(&mut out, len);
            out.extend(p.take(len).map_err(|_| "truncated shader keyword")?);
            p.take((4 - len % 4) % 4)
                .map_err(|_| "truncated program wrapper")?;
        }
    }
    let len = p.u32().map_err(|_| "truncated program wrapper")?;
    put(&mut out, bytes.len() - p.0.len());
    put(&mut out, len);
    p.take(len).map_err(|_| "truncated program wrapper")?;
    p.take((4 - len % 4) % 4)
        .map_err(|_| "truncated program wrapper")?;
    put(&mut out, p.0.len());
    Ok(out)
}
fn u32_at(s: &[u8], off: usize) -> Option<usize> {
    Some(u32::from_le_bytes(s.get(off..off + 4)?.try_into().ok()?) as usize)
}
fn dxil(s: &[u8]) -> Option<bool> {
    let start = 8 + u32_at(s, 16)?;
    let size = u32_at(s, 20)?;
    let end = 4 * u32_at(s, 4)?;
    Some(
        s.get(8..12)? == b"DXIL"
            && start >= 24
            && size >= 4
            && start + size <= end
            && end <= s.len()
            && s.get(start..start + 4)? == b"BC\xc0\xde",
    )
}
type Spans = Vec<(usize, usize)>;
pub(crate) fn chunk_spans(s: &[u8]) -> Option<(usize, Spans)> {
    if !s.starts_with(b"DXBC") {
        return None;
    }
    let size = u32_at(s, 24)?;
    let count = u32_at(s, 28)?;
    if size > MAX || size > s.len() || count > 4096 || 32 + 4 * count > size {
        return None;
    }
    let mut ranges = Vec::with_capacity(count);
    for i in 0..count {
        let off = u32_at(s, 32 + i * 4)?;
        if off < 32 + 4 * count {
            return None;
        }
        let len = u32_at(s, off + 4)?;
        let end = off + 8 + len;
        if end > size {
            return None;
        }
        ranges.push((off, end));
    }
    let mut ordered = ranges.clone();
    ordered.sort_unstable();
    if ordered.windows(2).any(|p| p[0].1 > p[1].0) {
        return None;
    }
    Some((size, ranges))
}
fn container(s: &[u8]) -> Option<(usize, usize)> {
    let (size, ranges) = chunk_spans(s)?;
    let (mut has_dxil, mut good_dxil, mut shader) = (false, false, false);
    for (off, end) in ranges {
        let len = end - off - 8;
        let chunk = &s[off + 8..end];
        match &s[off..off + 4] {
            b"DXIL" => {
                has_dxil = true;
                good_dxil |= dxil(chunk) == Some(true);
            }
            b"SHDR" | b"SHEX" => {
                shader |= len >= 8 && len.is_multiple_of(4) && u32_at(chunk, 4) == Some(len / 4)
            }
            _ => (),
        }
    }
    if has_dxil {
        good_dxil.then_some((2, size))
    } else {
        shader.then_some((1, size))
    }
}
fn spirv(s: &[u8]) -> bool {
    if s.len() < 24 || !s.len().is_multiple_of(4) {
        return false;
    }
    let le = match &s[..4] {
        b"\x03\x02\x23\x07" => true,
        b"\x07\x23\x02\x03" => false,
        _ => return false,
    };
    let read = |i: usize| {
        let v = u32::from_le_bytes(s[i..i + 4].try_into().unwrap());
        if le {
            v
        } else {
            v.swap_bytes()
        }
    };
    if read(4) & 0xffff00ff != 0x10000 || read(12) == 0 || read(16) != 0 {
        return false;
    }
    let mut pos = 20;
    for _ in 0..1_000_000 {
        let n = read(pos) >> 16;
        if n == 0 {
            return false;
        }
        pos += 4 * n as usize;
        if pos >= s.len() {
            return pos == s.len();
        }
    }
    false
}
fn smolv(s: &[u8]) -> bool {
    if s.len() <= 24 || !s.starts_with(b"LOMS") {
        return false;
    }
    let n = u32_at(s, 20).unwrap();
    u32_at(s, 4).unwrap() & 0xff0000 == 0x10000
        && u32_at(s, 12) != Some(0)
        && u32_at(s, 16) == Some(0)
        && (24..=MAX).contains(&n)
        && n.is_multiple_of(4)
}
fn vulkan(s: &[u8]) -> bool {
    let mut first = s.len();
    let mut spans = Vec::new();
    for i in (4..52).step_by(8) {
        if i + 8 > first {
            break;
        }
        let start = u32_at(s, i).unwrap();
        let len = u32_at(s, i + 4).unwrap();
        if start == 0 && len == 0 {
            continue;
        }
        if start < i + 8 || len <= 24 || start + len > s.len() || !smolv(&s[start..]) {
            return false;
        }
        first = first.min(start);
        spans.push((start, start + len));
    }
    spans.sort_unstable();
    !spans.is_empty() && spans.windows(2).all(|p| p[0].1 <= p[1].0)
}
fn metal(s: &[u8]) -> bool {
    if s.len() < 88 {
        return false;
    }
    let mut p = Input(&s[16..88]);
    let size = p.u64().unwrap();
    if !(88..=s.len() as u64).contains(&size) {
        return false;
    }
    (0..4).all(|_| {
        let start = p.u64().unwrap();
        let len = p.u64().unwrap();
        start == 0 && len == 0 || start >= 88 && start <= size && len <= size - start
    })
}
// Fast path for ASCII GLSL ES version directives.
fn es(line: &str) -> bool {
    let Some(rest) = line.trim_start().strip_prefix("#version") else {
        return false;
    };
    let version = rest.trim_start();
    if version.len() == rest.len() {
        return false;
    }
    let boundary = |s: &str| !s.starts_with(|c: char| c.is_ascii_alphanumeric() || c == '_');
    if version.strip_prefix("100").is_some_and(boundary) {
        return true;
    }
    let tail = version.trim_start_matches(|c: char| c.is_ascii_digit());
    tail.len() != version.len()
        && tail.len() != tail.trim_start().len()
        && tail.trim_start().strip_prefix("es").is_some_and(boundary)
}
pub(crate) fn identify(s: &[u8], gpu: usize) -> Option<(usize, usize, usize)> {
    for (pos, magic) in s[..s.len().min(64)].windows(4).enumerate() {
        if magic == b"DXBC" {
            if let Some((kind, len)) = container(&s[pos..]) {
                return Some((kind, pos, len));
            }
        }
    }
    if spirv(s) {
        return Some((3, 0, s.len()));
    }
    if smolv(s) || gpu == 25 && vulkan(s) {
        return Some((4, 0, s.len()));
    }
    let include = b"#include <metal_stdlib>";
    let is_metal = if s.starts_with(b"MTLB") {
        metal(s)
    } else {
        matches!(gpu, 23 | 24)
            && s[..s.len().min(65536)]
                .windows(include.len())
                .any(|x| x == include)
    };
    if is_metal {
        return Some((5, 0, s.len()));
    }
    let n = s.iter().rposition(|&b| b != 0).map_or(0, |i| i + 1);
    if let Ok(src) = std::str::from_utf8(&s[..n]) {
        if !src.contains('\0')
            && ["#version", "#ifdef VERTEX", "#ifdef FRAGMENT"]
                .iter()
                .any(|k| src.contains(k))
        {
            if !src.is_ascii() || src.contains(['\x0b', '\x1c', '\x1d', '\x1e', '\x1f']) {
                static ES: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
                    regex::Regex::new(r"(?m)^\s*#version\s+(?:100\b|\d+\s+es\b)").unwrap()
                });
                return Some((
                    if matches!(gpu, 2..=5) || ES.is_match(src) {
                        6
                    } else {
                        7
                    },
                    0,
                    n,
                ));
            }
            return Some((
                if matches!(gpu, 2..=5)
                    || src.match_indices("#version").any(|(i, _)| {
                        src[..i]
                            .bytes()
                            .rev()
                            .take_while(|&b| b != b'\n')
                            .all(|b| b.is_ascii_whitespace())
                            && es(&src[i..])
                    })
                {
                    6
                } else {
                    7
                },
                0,
                n,
            ));
        }
    }
    Some((0, 0, s.len()))
}
pub fn classify(bytes: &[u8]) -> ResultBytes {
    let mut p = Input(bytes);
    let gpu = p.u32()?;
    let (kind, start, len) = identify(p.0, gpu).ok_or(())?;
    let mut out = Vec::new();
    for value in [kind, start, len] {
        put(&mut out, value)
    }
    Ok(out)
}
