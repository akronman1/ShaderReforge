"""Bounded process pools for CPU-heavy shader work on Windows."""
import os
from threading import Lock
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context


def add_workers(parser):
    default=min(4,max(1,(os.cpu_count() or 2)//2))
    parser.add_argument('--workers',type=int,choices=range(1,9),
                        default=os.environ.get('SHADERREFORGE_WORKERS',str(default)),
                        help='Parallel jobs (1-8, default up to 4, 1 disables parallelism)')


@contextmanager
def worker_pool(count,initializer=None,initargs=()):
    if not 1<=count<=8:
        raise ValueError('workers must be between 1 and 8')
    if count==1:
        yield None
        return
    pool=ProcessPoolExecutor(count,mp_context=get_context('spawn'),
                             initializer=initializer,initargs=initargs)
    try:
        yield pool
    finally:
        # Never publish a directory or clean up a stage while writers are live.
        pool.shutdown(wait=True,cancel_futures=True)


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
