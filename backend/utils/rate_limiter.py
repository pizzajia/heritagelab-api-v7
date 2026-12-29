"""登录接口的进程内滑动窗口限流（S6）。

为什么需要限流？
登录接口是暴力破解的主要目标。限制“同一 IP 每分钟最多 10 次”可以大幅提高
在线猜测密码的成本，同时不影响正常用户。

为什么不用 Redis？
项目是本地单机部署，不引入新依赖；这里用“进程内 + 线程锁”实现即可。
局限：多进程部署时每个进程各自计数（本期单进程，够用）。

滑动窗口是什么意思？
记录最近 60 秒内每次请求的时间点，只保留窗口内的记录；
窗口内数量达到上限就拒绝，旧记录自动滑出。
比“每分钟固定清零”的固定窗口更平滑，不会在整分钟边界被突然放行。
"""
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict


class SlidingWindowLimiter:
    """按 key（例如客户端 IP）计数的滑动窗口限流器。"""

    def __init__(self, limit: int = 10, window_seconds: float = 60,
                 clock: Callable[[], float] = None):
        self._limit = limit
        self._window = window_seconds
        # 可注入时钟，测试时用假时钟推进时间，不用真的等 60 秒
        self._clock = clock or time.monotonic
        self._hits: Dict[str, Deque[float]] = {}
        # 多线程并发访问时保护 _hits，避免同一时刻的计数竞争
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        """记录一次访问并返回是否放行（True=放行，False=超出限制）。"""
        with self._lock:
            now = self._clock()
            cutoff = now - self._window
            self._purge_locked(cutoff)

            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()

            if len(hits) >= self._limit:
                return False

            hits.append(now)
            return True

    def reset(self) -> None:
        """清空所有计数（测试或运维手动解除限制时使用）。"""
        with self._lock:
            self._hits.clear()

    def current_count(self, key: str) -> int:
        """查看某 key 当前窗口内的请求数（调试/测试用）。"""
        with self._lock:
            cutoff = self._clock() - self._window
            hits = self._hits.get(key)
            if not hits:
                return 0
            return sum(1 for ts in hits if ts > cutoff)

    def _purge_locked(self, cutoff: float) -> None:
        """清理所有过期记录，避免字典无限增长（调用方已持锁）。"""
        for key in list(self._hits.keys()):
            hits = self._hits[key]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                # 没有任何窗口内记录的 key 直接删掉
                del self._hits[key]
