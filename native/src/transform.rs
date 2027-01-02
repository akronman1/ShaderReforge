use std::slice;

pub type ResultBytes = Result<Vec<u8>, ()>;
type SendBytes = extern "C" fn(*const u8, usize) -> i32;

pub struct Input<'a>(pub &'a [u8]);
impl<'a> Input<'a> {
    pub fn take(&mut self, n: usize) -> Result<&'a [u8], ()> {
        if n > self.0.len() {
            return Err(());
        }
        let (head, rest) = self.0.split_at(n);
        self.0 = rest;
        Ok(head)
    }
    pub fn u32(&mut self) -> Result<usize, ()> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()) as usize)
    }
    pub fn u64(&mut self) -> Result<u64, ()> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
}

/// # Safety
/// Caller keeps input readable for n bytes. The sink must copy its argument
/// synchronously and never retain the pointer.
#[no_mangle]
pub unsafe extern "C" fn sr_transform_v1(
    op: u32,
    src: *const u8,
    n: usize,
    send: SendBytes,
) -> i32 {
    if src.is_null() || n > 64 << 20 {
        return 0;
    }
    let input = slice::from_raw_parts(src, n);
    let result = std::panic::catch_unwind(|| match op {
        1 => crate::dxbc::instructions(input),
        2 => crate::variants::pairs(input, false),
        3 => crate::variants::pairs(input, true),
        4 => crate::hlsl::stage(input),
        5 => crate::hlsl::selectors(input),
        6 => crate::lift2::lift(input),
        7 => crate::lift2::operand(input),
        8 => crate::project_export::constants(input),
        9 => crate::project_export::buffers(input),
        10 => crate::project_export::variants(input),
        11 => crate::project_export::resources(input),
        12 => crate::lift2::binary_stage(input),
        13 => crate::gpu_programs::table(input),
        14 => crate::gpu_programs::unpack(input),
        15 => crate::gpu_programs::classify(input),
        16 => crate::lift2::gpu_extract::compute(input),
        17 => crate::modern_bindings::decode(input),
        18 => crate::modern_bindings::inventory(input),
        19 => crate::variants::groups(input),
        20 => crate::program::program(input),
        21 => crate::project_export::indexed_constants(input),
        _ => Err(()),
    });
    if let Ok(Ok(out)) = result {
        send(out.as_ptr(), out.len())
    } else {
        0
    }
}
