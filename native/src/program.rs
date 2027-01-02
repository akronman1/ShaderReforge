//! Decode a complete DXBC stage inside a Rayon worker. Unsupported signature
//! layouts return to the reference reader, never a partial HLSL candidate.
use crate::transform::{Input, ResultBytes};

fn signature(chunk: &[u8], tag: &[u8], budget: &mut usize, out: &mut Vec<u8>) -> Option<()> {
    let extended = matches!(tag, b"ISG1" | b"OSG1");
    let stream = extended || tag == b"OSG5";
    let width = if extended {
        32
    } else if stream {
        28
    } else {
        24
    };
    let mut p = Input(chunk);
    let n = p.u32().ok()?;
    *budget = budget.checked_sub(n)?;
    if n > 10000 || 8 + width * n > chunk.len() {
        return None;
    }
    p.take(4).ok()?;
    out.extend((n as u32).to_le_bytes());
    for _ in 0..n {
        let stream_index = if stream { p.u32().ok()? } else { 0 };
        let off = p.u32().ok()?;
        if off < 8 + n * width {
            return None;
        }
        let name = chunk.get(off..)?;
        let name = &name[..name.iter().take(1024).position(|&b| b == 0)?];
        if !name.is_ascii() {
            return None;
        }
        let index = p.u32().ok()?;
        let system = p.u32().ok()?;
        let ty = p.u32().ok()?;
        let reg = p.u32().ok()?;
        let mask = p.u32().ok()? & 255;
        if extended && (stream_index != 0 || p.u32().ok()? != 0) {
            return None;
        }
        out.extend((name.len() as u32).to_le_bytes());
        out.extend(name);
        for v in [index, reg, ty, mask, system, stream_index] {
            out.extend((v as u32).to_le_bytes())
        }
    }
    Some(())
}

fn decode(bytes: &[u8]) -> Option<Vec<u8>> {
    let mut p = Input(bytes);
    let flags = p.take(4).ok()?;
    let n = p.u32().ok()?;
    if n > 65536 {
        return None;
    }
    let names = p.take(n).ok()?;
    let data = p.0;
    let (_, spans) = crate::gpu_programs::chunk_spans(data)?;
    let mut signatures = [None, None];
    let mut program = None;
    for (start, end) in spans {
        let tag = &data[start..start + 4];
        let body = &data[start + 8..end];
        let slot = match tag {
            b"SHDR" | b"SHEX" => {
                if program.replace(body).is_some() {
                    return None;
                }
                continue;
            }
            b"ISGN" | b"ISG1" => 0,
            b"OSGN" | b"OSG1" | b"OSG5" => 1,
            b"PCSG" | b"PSG1" | b"DXIL" => return None,
            _ => continue,
        };
        if signatures[slot].replace((tag, body)).is_some() {
            return None;
        }
    }
    let code = program?;
    let version = Input(code).u32().ok()?;
    let stage = match version >> 16 {
        0 => "ps",
        1 => "vs",
        2 => "gs",
        _ => return None,
    };
    if stage != "gs" && signatures[1]?.0 == b"OSG5" {
        return None;
    }
    let profile = format!("{}_{}_{}", stage, (version >> 4) & 15, version & 15);
    let mut header = Vec::new();
    header.extend(flags);
    header.extend((profile.len() as u32).to_le_bytes());
    header.extend(profile.as_bytes());
    let mut remaining = 16384;
    for sig in signatures {
        let (tag, body) = sig?;
        signature(body, tag, &mut remaining, &mut header)?;
    }
    let mut result = crate::lift2::binary_parts(&header, names, code).ok()?;
    result.extend((version as u32).to_le_bytes());
    Some(result)
}

pub fn program(bytes: &[u8]) -> ResultBytes {
    decode(bytes).ok_or(())
}
