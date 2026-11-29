"""单 worker 登录限流：限制来源和账号，内存容量不作为全站请求配额。"""

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from time import monotonic


class SourceBudget:
    def __init__(self, seconds: int, per_source: int, max_sources: int):
        self.seconds = seconds
        self.per_source = per_source
        self.max_sources = max_sources
        self.windows: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self.lock = Lock()

    def admit(self, source: str) -> bool:
        with self.lock:
            now = monotonic()
            start, count = self.windows.get(source, (now, 0))
            if now - start >= self.seconds:
                start, count = now, 0
            if count >= self.per_source:
                return False
            self.windows[source] = (start, count + 1)
            self.windows.move_to_end(source)
            if len(self.windows) > self.max_sources:
                self.windows.popitem(last=False)
            return True


@dataclass(frozen=True)
class Failures:
    count: int
    recorded_at: float
    retry_at: float


class AccountBackoff:
    """拒绝的请求不刷新截止时间；成功认证立即清除此前的退避。"""

    def __init__(self, max_accounts: int = 4096):
        self.max_accounts = max_accounts
        self.failures: OrderedDict[bytes, Failures] = OrderedDict()
        self.in_progress: set[bytes] = set()
        self.lock = Lock()

    def begin(self, key: bytes) -> bool:
        with self.lock:
            previous = self.failures.get(key)
            if key in self.in_progress or (previous and previous.retry_at > monotonic()):
                return False
            self.in_progress.add(key)
            return True

    def finish(self, key: bytes, *, failed: bool | None) -> None:
        with self.lock:
            self.in_progress.remove(key)
            if failed is None:
                return
            if not failed:
                self.failures.pop(key, None)
                return
            now = monotonic()
            previous = self.failures.get(key)
            count = 1
            if previous and now - previous.recorded_at < 300:
                count = min(previous.count + 1, 6)
            delay = 0 if count < 3 else 2 ** (count - 3)
            self.failures[key] = Failures(count, now, now + delay)
            self.failures.move_to_end(key)
            if len(self.failures) > self.max_accounts:
                self.failures.popitem(last=False)


login_attempts = SourceBudget(seconds=60, per_source=600, max_sources=4096)
account_backoff = AccountBackoff()
# 不存在的用户名不能挤掉真实账号的退避状态。
unknown_backoff = AccountBackoff(max_accounts=1024)
