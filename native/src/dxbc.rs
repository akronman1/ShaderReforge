use crate::transform::{Input, ResultBytes};

/// Emit a packed offset/opcode/length table followed by space-separated
/// lowercase hex words. Keep Python's token IR lossless, including custom data.
pub fn instructions(bytes: &[u8]) -> ResultBytes {
    let mut stream = Input(bytes);
    let _version = stream.u32()?;
    let n = stream.u32()?;
    if n > 1_000_000 || n * 4 != bytes.len() {
        return Err(());
    }
    let mut rows = Vec::new();
    let mut offset = 2;
    while offset < n {
        if rows.len() >= 100_000 * 12 {
            return Err(());
        }
        let token = stream.u32()?;
        let opcode = token & 0x7ff;
        let length = if opcode == 53 {
            Input(stream.0).u32()?
        } else {
            (token >> 24) & 127
        };
        if length == 0 || length > n - offset {
            return Err(());
        }
        stream.take(4 * (length - 1))?;
        for v in [offset, opcode, length] {
            rows.extend_from_slice(&(v as u32).to_le_bytes());
        }
        offset += length;
    }
    let mut out = Vec::with_capacity(4 + rows.len() + 9 * (n - 2));
    out.extend_from_slice(&(rows.len() as u32).to_le_bytes());
    out.extend_from_slice(&rows);
    const HEX: &[u8] = b"0123456789abcdef";
    for word in bytes[8..].as_chunks::<4>().0 {
        for &b in word.iter().rev() {
            out.push(HEX[(b >> 4) as usize]);
            out.push(HEX[(b & 15) as usize]);
        }
        out.push(b' ');
    }
    Ok(out)
}
