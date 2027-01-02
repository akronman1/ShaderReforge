"""Bounded native threads or process pools for CPU-heavy shader work on Windows."""
import os
from threading import Lock
from concurrent.futures import Future, ProcessPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context


def add_workers(parser):
    default=min(4,max(1,(os.cpu_count() or 2)//2))
    parser.add_argument('--workers',type=int,choices=range(1,9),
                        default=os.environ.get('SHADERREFORGE_WORKERS',str(default)),
                        help='Parallel jobs (1-8, default up to 4, 1 disables parallelism)')


class _RustPool:
    """Single producer. Rust owns scheduling and joins; Python owns job objects."""
    backend = 'rust'

    def __init__(self, count, initializer, initargs, api):
        from contextvars import Context
        from itertools import count as sequence
        self._ids = sequence()
        self._jobs = {}
        self._lock = Lock()
        self._contexts = [Context() for _ in range(count)]
        self._initializer = initializer
        self._args = initargs
        self._ready = [False] * count
        open_pool, self._submit, self._close, callback, self._program, complete = api
        # ctypes may attach a new Python thread state on each foreign call.
        # Keep a context per Rust slot instead of relying on threading.local.
        self._run = callback(self._execute)
        self._complete = complete(self._execute)
        self.native_programs = bool(self._program)
        self.handle = open_pool(count, self._run)

    def _invoke(self, slot, fn, args):
        if not self._ready[slot]:
            if self._initializer:
                self._initializer(*self._args)
            self._ready[slot] = True
        return fn(*args)

    def _execute(self, slot, job, ptr=None, size=0):
        with self._lock:
            future, fn, args = self._jobs.pop(job)
        if not future.set_running_or_notify_cancel():
            return
        try:
            if ptr:
                from ctypes import string_at
                args = (*args, string_at(ptr, size))
            result = self._contexts[slot].run(self._invoke, slot, fn, args)
        except BaseException as exc:
            future.set_exception(exc)
        else:
            future.set_result(result)

    def submit(self, fn, *args, packet=None):
        job = next(self._ids)
        future = Future()
        with self._lock:
            self._jobs[job] = future, fn, args
        # CDLL releases the GIL during backpressure. Do not hold _lock here.
        if packet is not None and self._program:
            accepted = self._program(self.handle, job, packet, len(packet), self._complete)
        else:
            accepted = self._submit(self.handle, job)
        if not accepted:
            with self._lock:
                self._jobs.pop(job)
            raise RuntimeError('Rust worker queue closed')
        return future

    def shutdown(self):
        with self._lock:
            queued = list(self._jobs.values())
        try:
            for future, _, _ in queued:
                future.cancel()
        finally:
            self._close(self.handle)
            self.handle = None
            self._run = None
            self._complete = None
            self._contexts.clear()


def _rust_api():
    import ctypes as c
    from unity_reader import _NATIVE
    if not _NATIVE:
        return None
    try:
        start = _NATIVE.sr_pool_open_v1
        submit = _NATIVE.sr_pool_submit_v1
        close = _NATIVE.sr_pool_close_v1
    except AttributeError:
        return None
    callback = c.CFUNCTYPE(None, c.c_uint32, c.c_uint64)
    start.argtypes = [c.c_uint32, callback]
    start.restype = c.c_void_p
    submit.argtypes = [c.c_void_p, c.c_uint64]
    submit.restype = c.c_int
    close.argtypes = [c.c_void_p]
    close.restype = None
    complete = c.CFUNCTYPE(None, c.c_uint32, c.c_uint64, c.c_void_p, c.c_size_t)
    program = getattr(_NATIVE, 'sr_pool_program_v1', None)
    if program:
        program.argtypes = [c.c_void_p, c.c_uint64, c.c_char_p, c.c_size_t, complete]
        program.restype = c.c_int
    return start, submit, close, callback, program, complete


@contextmanager
def worker_pool(count, initializer=None, initargs=()):
    if not 1 <= count <= 8:
        raise ValueError('workers must be between 1 and 8')
    if count == 1:
        yield None
        return
    mode = os.getenv('SHADERREFORGE_PARALLEL', 'auto').lower()
    if mode not in ('auto', 'rust', 'process'):
        raise ValueError('SHADERREFORGE_PARALLEL must be auto, rust or process')
    api = _rust_api() if mode != 'process' else None
    if api:
        pool = _RustPool(count, initializer, initargs, api)
        if pool.handle:
            try:
                if os.getenv('SR_PROGRESS'):
                    print('SR_POOL rust', count, flush=True)
                yield pool
            finally:
                pool.shutdown()
            return
    if mode == 'rust':
        raise RuntimeError('Rust pool unavailable. Check SHADERREFORGE_NATIVE and rebuild the DLL.')
    pool = ProcessPoolExecutor(count, mp_context=get_context('spawn'),
                               initializer=initializer, initargs=initargs)
    try:
        if os.getenv('SR_PROGRESS'):
            print('SR_POOL process', count, flush=True)
        yield pool
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def export_progress(total):
    """Count each completed file once, including callbacks arriving out of order."""
    lock=Lock()
    reported=set()

    def notify(key,future=None):
        if future is not None and (future.cancelled() or future.exception() or future.result() is None):
            return  # Failed workers propagate via result(). Dependencies finish in the parent.
        with lock:
            if key not in reported:
                reported.add(key)
                print('SR_EXPORT',len(reported),total,flush=True)
    return notify
