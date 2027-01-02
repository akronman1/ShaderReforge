//! Windows x64 compute routines and file-based analysis/export pipelines.
mod assemble;
mod binding_map;
mod dependency_graph;
mod dxbc;
mod export;
mod gpu_programs;
mod hlsl;
mod lift2;
mod links;
mod lzma;
mod modern_bindings;
mod pipeline;
mod pool;
mod program;
mod project_export;
mod reconstruct;
mod render;
mod sampler_research;
mod selection;
mod shader_decompiler;
mod stage;
mod switch_lowering;
mod transform;
mod unity_reader;
mod variant_export;
mod variants;
use std::slice;

type Checked<T> = Result<T, ()>;

fn length(src: &mut &[u8], mut n: usize) -> Checked<usize> {
    if n == 15 {
        loop {
            let (&b, tail) = src.split_first().ok_or(())?;
            *src = tail;
            n = n.checked_add(b as usize).ok_or(())?;
            if b != 255 {
                break;
            }
        }
    }
    Ok(n)
}

fn decode(mut src: &[u8], dst: &mut [u8]) -> Checked<()> {
    let mut pos = 0;
    while let Some((&token, tail)) = src.split_first() {
        src = tail;
        let n = length(&mut src, (token >> 4) as usize)?;
        if n > src.len() || n > dst.len() - pos {
            return Err(());
        }
        dst[pos..pos + n].copy_from_slice(&src[..n]);
        pos += n;
        src = &src[n..];
        if src.is_empty() {
            return (pos == dst.len()).then_some(()).ok_or(());
        }
        let offset = u16::from_le_bytes(src.get(..2).ok_or(())?.try_into().unwrap()) as usize;
        src = &src[2..];
        let mut count = length(&mut src, (token & 15) as usize)?
            .checked_add(4)
            .ok_or(())?;
        if offset == 0 || offset > pos || count > dst.len() - pos {
            return Err(());
        }
        let start = pos - offset;
        while count > 0 {
            let n = count.min(pos - start);
            dst.copy_within(start..start + n, pos);
            pos += n;
            count -= n;
        }
    }
    Err(())
}

/// # Safety
/// Caller provides disjoint readable input and writable output for the specified sizes.
#[no_mangle]
pub unsafe extern "C" fn sr_lz4_v1(src: *const u8, n: usize, dst: *mut u8, size: usize) -> i32 {
    if src.is_null() || dst.is_null() || n > 1 << 28 || size > 1 << 28 {
        return 0;
    }
    decode(
        slice::from_raw_parts(src, n),
        slice::from_raw_parts_mut(dst, size),
    )
    .is_ok() as i32
}

struct Scan<'a> {
    data: &'a [u8],
    // Preorder records: opcode, operand, first record after subtree, align.
    plan: &'a [[u32; 4]],
    pos: usize,
    left: u32,
}

impl Scan<'_> {
    fn advance(&mut self, n: usize) -> Checked<()> {
        if n > self.data.len() - self.pos {
            return Err(());
        }
        self.pos += n;
        Ok(())
    }
    fn count(&mut self, max: u32) -> Checked<usize> {
        let start = self.pos;
        self.advance(4)?;
        let n = u32::from_le_bytes(self.data[start..self.pos].try_into().unwrap());
        if n > max {
            return Err(());
        }
        Ok(n as usize)
    }
    fn visit(&mut self, i: usize, depth: usize) -> Checked<()> {
        if depth > 128 || self.left == 0 {
            return Err(());
        }
        self.left -= 1;
        let &[op, arg, end, align] = self.plan.get(i).ok_or(())?;
        match op {
            0 => self.advance(arg as usize)?,
            1 => {
                let n = self.count(1 << 28)?;
                self.advance(n)?;
            }
            2 => {
                let n = self.count(if arg & 1 == 1 { 1 << 28 } else { 2_000_000 })?;
                self.advance(n.checked_mul((arg >> 1) as usize).ok_or(())?)?;
            }
            3 => {
                let n = self.count(arg)?;
                for _ in 0..n {
                    self.visit(i + 1, depth + 1)?;
                }
            }
            4 => {
                let mut child = i + 1;
                while child < end as usize {
                    self.visit(child, depth + 1)?;
                    let next = self.plan[child][2] as usize;
                    if next <= child {
                        return Err(());
                    }
                    child = next;
                }
            }
            _ => return Err(()),
        }
        if align != 0 {
            self.advance((4 - self.pos % 4) % 4)?;
        }
        Ok(())
    }
}

/// # Safety
/// Input and aligned plan must be readable for their given lengths. Returns
/// remaining visits and byte position packed into a u64, or zero on failure.
#[no_mangle]
pub unsafe extern "C" fn sr_skip_v1(
    data: *const u8,
    n: usize,
    plan: *const [u32; 4],
    nodes: usize,
    pos: usize,
    left: u32,
) -> u64 {
    if data.is_null() || plan.is_null() || pos > n || n > 1 << 28 || nodes > 200_000 {
        return 0;
    }
    let mut scan = Scan {
        data: slice::from_raw_parts(data, n),
        plan: slice::from_raw_parts(plan, nodes),
        pos,
        left,
    };
    if scan.visit(0, 0).is_err() {
        return 0;
    }
    ((scan.left as u64) << 32) | scan.pos as u64
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overlap() {
        let mut dst = [0; 12];
        decode(b"\x25ab\x02\x00\x10!", &mut dst).unwrap();
        assert_eq!(&dst, b"abababababa!");
        for bad in [
            &b"\x00\x00\x00"[..],
            b"\xf0",
            b"\x10a\x01\x00",
            b"\x10a\x02\x00\x00",
        ] {
            assert!(decode(bad, &mut dst).is_err());
        }
    }
    #[test]
    fn aligned_array() {
        let plan = [[3, 2000000, 2, 1], [0, 1, 2, 0]];
        let mut s = Scan {
            data: &[2, 0, 0, 0, 1, 2, 0, 0],
            plan: &plan,
            pos: 0,
            left: 3,
        };
        s.visit(0, 0).unwrap();
        assert_eq!((s.pos, s.left), (8, 0));
        s.pos = 0;
        s.left = 2;
        assert!(s.visit(0, 0).is_err());
    }
}

#[cfg(test)]
mod pipeline_tests;
