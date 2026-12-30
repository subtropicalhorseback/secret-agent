"""Model-call concurrency across all stages of a process (spec 5.5: 8 at once).
Amendment A2: the limit is per process; the brief and the Chile delivery are
separated by schedule (brief 05:45–06:30, Chile 09:00), not by shared accounting."""
import threading
from contextlib import contextmanager

MODEL_CALLS = threading.BoundedSemaphore(8)


@contextmanager
def model_slot():
    with MODEL_CALLS:
        yield


def pool_map(fn, items, max_workers=8):
    """ThreadPoolExecutor.map that carries the caller's context into each
    thread, so the call_logger trace ("<run_id>:<stage>") — and with it cost
    attribution — follows the model calls (contextvars aren't copied by
    default)."""
    import contextvars
    from concurrent.futures import ThreadPoolExecutor
    items = list(items)
    if not items:
        return []
    ctxs = [contextvars.copy_context() for _ in items]
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        return list(ex.map(lambda pair: pair[0].run(fn, pair[1]), zip(ctxs, items)))
