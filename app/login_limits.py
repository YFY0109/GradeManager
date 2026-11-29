"""单 worker 的滑动窗口预算；全站预算同时限制来源表的大小。"""

from collections import Counter, deque
from threading import Lock
from time import monotonic


class SourceBudget:
    def __init__(self, seconds: int, per_source: int, total: int):
        self.seconds = seconds
        self.per_source = per_source
        self.total = total
        self.events: deque[tuple[float, str]] = deque()
        self.counts: Counter[str] = Counter()
        self.lock = Lock()

    def admit(self, source: str) -> bool:
        with self.lock:
            now = monotonic()
            while self.events and self.events[0][0] <= now - self.seconds:
                _, expired = self.events.popleft()
                self.counts[expired] -= 1
                if not self.counts[expired]:
                    del self.counts[expired]
            if len(self.events) >= self.total or self.counts[source] >= self.per_source:
                return False
            self.events.append((now, source))
            self.counts[source] += 1
            return True


login_attempts = SourceBudget(seconds=60, per_source=20, total=60)
failure_audits = SourceBudget(seconds=300, per_source=1, total=10)
