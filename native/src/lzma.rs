//! Unity raw LZMA1 streams, including streams without an end marker.
use lzma_rust2::LzmaReader;
use std::io::{self, BufReader, Read};

type Pull = extern "C" fn(*mut u8, usize) -> usize;
type Push = extern "C" fn(*const u8, usize) -> i32;
const CHUNK: usize = 1024 * 1024;
struct Source {
    pull: Pull,
    remaining: usize,
}
impl Read for Source {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = buf.len().min(self.remaining);
        if n > 0 && (self.pull)(buf.as_mut_ptr(), n) != n {
            return Err(io::Error::other("short input"));
        }
        self.remaining -= n;
        Ok(n)
    }
}

fn expand(
    pull: Pull,
    push: Push,
    input: usize,
    mut output: usize,
    props: u8,
    dict: u32,
) -> io::Result<bool> {
    if input > 1 << 31
        || output > 1 << 31
        || dict > 1 << 28
        || props >= 225
        || props % 9 + (props / 9) % 5 > 4
    {
        return Ok(false);
    }
    let source = BufReader::with_capacity(
        CHUNK,
        Source {
            pull,
            remaining: input,
        },
    );
    let mut decoder = LzmaReader::new_with_props(source, u64::MAX, props, dict, None)?;
    let mut buf = vec![0; CHUNK];
    while output > 0 {
        let n = output.min(CHUNK);
        decoder.read_exact(&mut buf[..n])?;
        if push(buf.as_ptr(), n) != 1 {
            return Ok(false);
        }
        output -= n;
    }
    // Reject a longer stream and any trailing bytes. Unity can omit EOS.
    match decoder.read(&mut buf[..1]) {
        Ok(0) => {}
        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => {}
        _ => return Ok(false),
    }
    let (source, unused) = decoder.into_parts();
    Ok(unused.is_empty() && source.buffer().is_empty() && source.get_ref().remaining == 0)
}

#[no_mangle]
pub extern "C" fn sr_lzma_v1(
    pull: Pull,
    push: Push,
    input: usize,
    output: usize,
    props: u8,
    dict: u32,
) -> i32 {
    std::panic::catch_unwind(|| expand(pull, push, input, output, props, dict).unwrap_or(false))
        .unwrap_or(false) as i32
}
