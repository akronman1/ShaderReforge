//! Synchronous pipeline ABI. The host provides adapters for sibling modules
//! (Unity reader, validation and format-specific helpers), never a shell.
use serde_json::{json, Value as V};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Read,
    path::{Path, PathBuf},
};

pub(crate) type R<T> = Result<T, String>;
type Reply = unsafe extern "C" fn(*mut Vec<u8>, *const u8, usize);
type Host = extern "C" fn(*const u8, usize, *mut Vec<u8>, Reply) -> i32;
#[derive(Clone, Copy)]
pub(crate) struct Bridge(Host);
unsafe extern "C" fn receive(out: *mut Vec<u8>, ptr: *const u8, n: usize) {
    if !ptr.is_null() && n <= isize::MAX as usize {
        (*out).extend_from_slice(std::slice::from_raw_parts(ptr, n))
    }
}
impl Bridge {
    pub fn bytes(self, method: &str, args: &V) -> R<Vec<u8>> {
        let packet = serde_json::to_vec(&(method, args)).map_err(err)?;
        let mut data = Vec::new();
        if (self.0)(packet.as_ptr(), packet.len(), &mut data, receive) != 1 {
            return Err(String::from_utf8_lossy(&data).into_owned());
        }
        Ok(data)
    }
    pub fn call(self, method: &str, args: &V) -> R<V> {
        serde_json::from_slice(&self.bytes(method, args)?).map_err(err)
    }
}
pub(crate) fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}
pub(crate) fn path(v: &V) -> R<PathBuf> {
    let p = PathBuf::from(v.as_str().ok_or("missing path")?);
    if !p.is_absolute() {
        return Err("absolute path required".into());
    }
    Ok(p)
}
pub(crate) fn list(v: &V) -> &[V] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub(crate) fn text(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}
pub(crate) fn flag(v: &V) -> bool {
    v.as_bool() == Some(true)
}
pub(crate) fn push(v: &mut V, item: V) {
    v.as_array_mut().expect("pipeline list").push(item)
}
pub(crate) fn update(v: &mut V, other: V) {
    if let V::Object(m) = other {
        v.as_object_mut().expect("pipeline object").extend(m)
    }
}
pub(crate) fn merge(mut v: V, other: V) -> V {
    update(&mut v, other);
    v
}
pub(crate) fn read(p: &Path) -> R<V> {
    serde_json::from_slice(&fs::read(p).map_err(err)?).map_err(err)
}
pub(crate) fn write(p: &Path, v: &V) -> R<()> {
    let file = fs::File::create(p).map_err(err)?;
    let mut writer = std::io::BufWriter::new(file);
    serde_json::to_writer_pretty(&mut writer, v).map_err(err)?;
    std::io::Write::flush(&mut writer).map_err(err)
}
pub(crate) fn digest(b: &[u8]) -> String {
    format!("{:x}", Sha256::digest(b))
}
pub(crate) fn file_sha(p: &Path) -> R<String> {
    let mut f = fs::File::open(p).map_err(err)?;
    let mut hash = Sha256::new();
    let mut buf = vec![0; 1 << 20];
    loop {
        let n = f.read(&mut buf).map_err(err)?;
        if n == 0 {
            break;
        }
        hash.update(&buf[..n]);
    }
    Ok(format!("{:x}", hash.finalize()))
}
pub(crate) fn add(v: &mut V, key: &str, count: u64) {
    v[key] = json!(v[key].as_u64().unwrap_or(0) + count)
}
pub(crate) fn counts<'a>(items: impl Iterator<Item = &'a V>, key: &str) -> V {
    let mut m = json!({});
    for item in items {
        add(&mut m, item[key].as_str().unwrap_or("N/A"), 1)
    }
    m
}
pub(crate) fn workers(args: &V) -> R<usize> {
    let n = args["workers"].as_u64().unwrap_or(1);
    if !(1..=8).contains(&n) {
        return Err("workers must be between 1 and 8".into());
    }
    Ok(n as usize)
}
pub(crate) fn pool(args: &V) -> R<rayon::ThreadPool> {
    rayon::ThreadPoolBuilder::new()
        .num_threads(workers(args)?)
        .stack_size(12 << 20)
        .thread_name(|i| format!("ShaderReforge-{i}"))
        .build()
        .map_err(err)
}

/// # Safety
/// Caller keeps request and callbacks alive for this entire synchronous call.
/// Host replies must use the supplied receiver synchronously and exactly once.
#[no_mangle]
pub unsafe extern "C" fn sr_pipeline_v1(
    op: u32,
    ptr: *const u8,
    n: usize,
    host: Host,
    send: extern "C" fn(*const u8, usize) -> i32,
) -> i32 {
    if ptr.is_null() || n > 64 << 20 {
        return 0;
    }
    let input = std::slice::from_raw_parts(ptr, n);
    let result = std::panic::catch_unwind(|| -> R<V> {
        let args = serde_json::from_slice(input).map_err(err)?;
        match op {
            1 => crate::shader_decompiler::run(Bridge(host), args),
            2 => crate::export::run(Bridge(host), args),
            _ => Err("unknown pipeline".into()),
        }
    })
    .unwrap_or_else(|_| Err("native pipeline aborted".into()));
    let (status, reply) = match result {
        Ok(v) => (1, v),
        Err(e) => (-1, json!(e)),
    };
    let out = reply.to_string();
    if send(out.as_ptr(), out.len()) != 1 {
        0
    } else {
        status
    }
}
