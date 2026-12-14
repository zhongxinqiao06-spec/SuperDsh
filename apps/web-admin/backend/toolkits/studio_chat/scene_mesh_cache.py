"""只在当前制作操作中复用静态网格，按模板和实例两种粒度共享同一存储上限。"""

import asyncio
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import get_ident

import numpy as np
from numpy.typing import NDArray

type _Pair = tuple[NDArray[np.float32], NDArray[np.float32]]
_MAX_ENTRIES = 768
_MAX_BYTES = 8 * 1024 * 1024


def _owner() -> tuple[int, int]:
    # 子协程与 to_thread 会继承 ContextVar 的引用，须额外核对当前执行者。
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return get_ident(), id(task)


class _MeshCache:
    """键为模板摘要，或模板摘要加变换。值不向 prepare_rest 的调用方直接暴露。"""

    def __init__(self) -> None:
        self.owner: tuple[int, int] | None = _owner()
        self.entries: OrderedDict[bytes, _Pair] = OrderedDict()
        self.size = 0

    def get(self, key: bytes) -> _Pair | None:
        value = self.entries.get(key)
        if value is not None:
            self.entries.move_to_end(key)
        return value

    def store(self, key: bytes, value: _Pair) -> None:
        cost = sum(a.nbytes for a in value) + len(key)
        if cost > _MAX_BYTES or key in self.entries:
            return
        while self.size + cost > _MAX_BYTES or len(self.entries) >= _MAX_ENTRIES:
            old_key, old = self.entries.popitem(last=False)
            self.size -= sum(a.nbytes for a in old) + len(old_key)
        self.entries[key] = value
        self.size += cost

    def close(self) -> None:
        self.owner = None
        self.entries.clear()
        self.size = 0


_CACHE: ContextVar[_MeshCache | None] = ContextVar("studio_chat_geometry_cache", default=None)


def current_cache() -> _MeshCache | None:
    """仅原线程、原任务且缓存未释放时可用，否则使用普通制网路径。"""
    cache = _CACHE.get()
    return cache if cache is not None and cache.owner == _owner() else None


@contextmanager
def geometry_cache() -> Iterator[None]:
    """在一次同步制作或复审内复用模板和静态变换。嵌套复用，最外层退出或失败即释放。"""
    if current_cache() is not None:
        yield
        return
    cache = _MeshCache()
    token = _CACHE.set(cache)
    try:
        yield
    finally:
        cache.close()
        _CACHE.reset(token)
