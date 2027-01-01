use crate::transform::{Input, ResultBytes};
use std::collections::HashMap;

fn word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

// Remove only the exact full-width matrix bitcast round trip emitted by the lifter.
fn matrix(s: &[u8]) -> Option<(&[u8], usize)> {
    let body = s.strip_prefix(b"asfloat(asuint(")?;
    let name = body.strip_prefix(b"transpose(")?;
    if name.first()?.is_ascii_digit() {
        return None;
    }
    let n = name.iter().take_while(|&&b| word(b)).count();
    let tail = name.get(n..)?;
    if n == 0
        || !tail.starts_with(b")[")
        || !matches!(tail.get(2)?, b'0'..=b'3')
        || !tail[3..].starts_with(b"]).xyzw)")
    {
        return None;
    }
    let len = body.len() - tail.len() + 4;
    Some((&body[..len], s.len() - body.len() + len + 7))
}

pub fn stage(bytes: &[u8]) -> ResultBytes {
    let mut packet = Input(bytes);
    let count = packet.u32()?;
    if count > 4096 {
        return Err(());
    }
    let mut names = HashMap::new();
    for _ in 0..count {
        let n = packet.u32()?;
        let key = packet.take(n)?;
        let m = packet.u32()?;
        let value = packet.take(m)?;
        if names.insert(key, value).is_some() {
            return Err(());
        }
    }
    let mut src = packet.0;
    let mut out = Vec::with_capacity(src.len());
    while !src.is_empty() {
        let is_word = word(src[0]);
        let n = src.iter().take_while(|&&b| word(b) == is_word).count();
        let token = &src[..n];
        if token == b"asfloat" {
            if let Some((row, used)) = matrix(src) {
                // If a matrix name itself needs renaming use the reference path.
                if names.contains_key(&row[10..row.len() - 4]) {
                    return Err(());
                }
                out.extend_from_slice(row);
                src = &src[used..];
                continue;
            }
        }
        let mut replacement = token;
        if is_word {
            if let Some(&name) = names.get(token) {
                replacement = name;
            } else if [b"facs_s", b"facs_t"].iter().any(|prefix| {
                token.starts_with(*prefix)
                    && token.len() > 6
                    && token[6..].iter().all(u8::is_ascii_digit)
            }) {
                return Err(());
            }
        }
        if out.len() + replacement.len() > 64 << 20 {
            return Err(());
        }
        out.extend_from_slice(replacement);
        src = &src[n..];
    }
    Ok(out)
}

/// Emit the keyword dispatcher in the original branch order. Python has
/// already chosen the fog snapshot aliases and ordered the dynamic keywords.
pub fn selectors(bytes: &[u8]) -> ResultBytes {
    let mut packet = Input(bytes);
    let count = packet.u32()?;
    let width = packet.u32()?;
    if count > 4096 || width > 64 {
        return Err(());
    }
    let mut names = Vec::new();
    for _ in 0..width {
        let n = packet.u32()?;
        names.push(packet.take(n)?);
    }
    let mut out = Vec::new();
    for i in 0..count {
        let bits = packet.u64()?;
        if i == 0 {
            out.extend_from_slice(b"#if ");
        } else {
            out.extend_from_slice(b"\n#elif ");
        }
        if names.is_empty() {
            out.push(b'1');
        }
        for (j, name) in names.iter().enumerate() {
            if out.len() + name.len() + 32 > 64 << 20 {
                return Err(());
            }
            if j > 0 {
                out.extend_from_slice(b" && ");
            }
            if bits & (1 << j) == 0 {
                out.push(b'!');
            }
            out.extend_from_slice(b"defined(");
            out.extend_from_slice(name);
            out.push(b')');
        }
    }
    if !packet.0.is_empty() {
        return Err(());
    }
    Ok(out)
}
