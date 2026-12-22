"""一次只讀呼叫裡的快取（#112 裁定 5 (b)）：放在這條執行緒自己的，不換模組的函式；不在 scope 裡一律回 None。"""
import contextlib
import threading

_local = threading.local()


def table(kind):
    """在 scope 裡回這條執行緒 kind 那張表（dict）；不在裡面回 None。"""
    m = getattr(_local, "m", None)
    return None if m is None else m.setdefault(kind, {})


@contextlib.contextmanager
def scope():
    prev = getattr(_local, "m", None)
    _local.m = {} if prev is None else prev
    try:
        yield
    finally:
        _local.m = prev
