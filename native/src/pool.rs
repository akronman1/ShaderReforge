//! One private Rayon pool per stage, with a bounded number of outstanding
//! jobs. The coordinator alone owns the handle; tasks never borrow it.
use rayon::{ThreadPool, ThreadPoolBuilder};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::thread::{self, JoinHandle};

type Run = extern "C" fn(u32, u64);
pub struct Pool {
    executor: ThreadPool,
    threads: Vec<JoinHandle<()>>,
    permits: Receiver<()>,
    release: SyncSender<()>,
    run: Run,
}

fn join(threads: Vec<JoinHandle<()>>) {
    for thread in threads {
        let _ = thread.join();
    }
}

/// # Safety
/// Caller keeps run alive until sr_pool_close_v1 returns.
#[no_mangle]
pub unsafe extern "C" fn sr_pool_open_v1(count: u32, run: Run) -> *mut Pool {
    if !(2..=8).contains(&count) {
        return std::ptr::null_mut();
    }
    let count = count as usize;
    let mut threads = Vec::with_capacity(count);
    // Retain join handles. Dropping a Rayon pool alone does not synchronously
    // join the threads, which would race DLL unload and staging cleanup.
    let executor = ThreadPoolBuilder::new()
        .num_threads(count)
        .spawn_handler(|worker| {
            let handle = thread::Builder::new()
                .name(format!("ShaderReforge-{}", worker.index()))
                .stack_size(8 << 20)
                .spawn(move || worker.run())?;
            threads.push(handle);
            Ok(())
        })
        .build();
    let Ok(executor) = executor else {
        join(threads);
        return std::ptr::null_mut();
    };
    let (release, permits) = sync_channel(2 * count);
    for _ in 0..2 * count {
        let _ = release.send(());
    }
    Box::into_raw(Box::new(Pool {
        executor,
        threads,
        permits,
        release,
        run,
    }))
}

/// # Safety
/// Only the coordinator submits jobs, never concurrently with close.
#[no_mangle]
pub unsafe extern "C" fn sr_pool_submit_v1(pool: *const Pool, id: u64) -> i32 {
    let Some(pool) = pool.as_ref() else { return 0 };
    if pool.permits.recv().is_err() {
        return 0;
    }
    let release = pool.release.clone();
    let run = pool.run;
    pool.executor.spawn_fifo(move || {
        // A Rayon worker index belongs to this pool for its whole lifetime.
        let slot = rayon::current_thread_index().expect("private Rayon worker");
        run(slot as u32, id);
        let _ = release.send(());
    });
    1
}

type Complete = extern "C" fn(u32, u64, *const u8, usize);

/// # Safety
/// Same pool lifetime as submit. The caller keeps complete alive until close.
/// Input is copied before returning. Output is borrowed only during complete.
#[no_mangle]
pub unsafe extern "C" fn sr_pool_program_v1(
    pool: *const Pool,
    id: u64,
    data: *const u8,
    len: usize,
    complete: Complete,
) -> i32 {
    let Some(pool) = pool.as_ref() else { return 0 };
    if data.is_null() || len > 33 << 20 || pool.permits.recv().is_err() {
        return 0;
    }
    let packet = std::slice::from_raw_parts(data, len).to_vec();
    let release = pool.release.clone();
    pool.executor.spawn_fifo(move || {
        let slot = rayon::current_thread_index().expect("private Rayon worker") as u32;
        // No interpreter entry until the complete stage has been translated.
        let result = std::panic::catch_unwind(|| crate::program::program(&packet));
        drop(packet);
        match result {
            Ok(Ok(out)) => complete(slot, id, out.as_ptr(), out.len()),
            _ => complete(slot, id, std::ptr::null(), 0),
        }
        let _ = release.send(());
    });
    1
}

/// # Safety
/// Consume a live handle once, on the coordinator thread. Closing drains
/// accepted jobs before releasing the callback and the shared report.
#[no_mangle]
pub unsafe extern "C" fn sr_pool_close_v1(pool: *mut Pool) {
    if !pool.is_null() {
        let Pool {
            executor, threads, ..
        } = *Box::from_raw(pool);
        drop(executor);
        join(threads);
    }
}
