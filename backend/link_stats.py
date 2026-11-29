"""Link statistics from sequence numbers only.

Two ESP32 boards have independent clocks, so ``tx_time_us`` and ``rx_ts_us`` can
never be subtracted to get latency. Loss therefore comes from sequence numbers, and
a TX reboot (sequence restarting at zero) is detected and excluded from the loss
figure instead of appearing as a burst of thousands of lost packets.

Loss is tracked with a high-water mark and a missing counter, not with ``prev - 1``:
a frame that arrives out of order must reduce the missing count instead of being
booked as a loss on both sides of the swap.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

#: A backwards jump larger than this is a reboot, not reordering.
REBOOT_JUMP = 64
#: How many recent sequence numbers are remembered for duplicate/late detection.
RECENT_LIMIT = 4096


@dataclass(frozen=True)
class LinkSnapshot:
    pps: float
    loss_pct: float
    reboots: int
    received: int
    expected: int


class LinkTracker:
    """Windowed pps and loss with reboot awareness."""

    def __init__(self, window_s: float = 5.0) -> None:
        self._window_s = window_s
        self._samples: deque[tuple[float, int]] = deque(maxlen=20000)
        self._recent: set[int] = set()
        self._recent_order: deque[int] = deque()
        self._max_seq: int | None = None
        self._received = 0
        self._missing = 0
        self.reboots = 0

    def _remember(self, seq: int) -> None:
        self._recent.add(seq)
        self._recent_order.append(seq)
        if len(self._recent_order) > RECENT_LIMIT:
            self._recent.discard(self._recent_order.popleft())

    def _restart(self, seq: int) -> None:
        self._recent.clear()
        self._recent_order.clear()
        self._samples.clear()
        self._max_seq = seq
        self._received = 1
        self._missing = 0
        self._remember(seq)

    def observe(self, seq: int, now: float) -> None:
        """Record one received frame (only received frames are ever observed)."""
        self._samples.append((now, seq))

        if self._max_seq is None:
            self._restart(seq)
            return

        if seq == 0 or self._max_seq - seq > REBOOT_JUMP:
            # New stream: the TX rebooted. Never book this as loss.
            self.reboots += 1
            self._restart(seq)
            return

        if seq in self._recent:
            return  # duplicate delivery: not a new frame

        if seq > self._max_seq:
            gap = seq - self._max_seq - 1
            if gap > 0:
                self._missing += gap
            self._max_seq = seq
        else:
            # Late arrival fills a hole that was counted as missing.
            if self._missing > 0:
                self._missing -= 1
        self._received += 1
        self._remember(seq)

    def _prune(self, now: float) -> None:
        cutoff = now - self._window_s
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def pps(self, now: float) -> float:
        self._prune(now)
        if len(self._samples) < 2:
            return 0.0
        span = min(self._window_s, now - self._samples[0][0])
        if span <= 0:
            return 0.0
        return round(len(self._samples) / span, 1)

    def loss_pct(self) -> float:
        """Percentage of frames missing from the sequence, reboot-aware."""
        expected = self._missing + self._received
        if expected <= 0:
            return 0.0
        return round(100.0 * self._missing / expected, 2)

    def snapshot(self, now: float) -> LinkSnapshot:
        return LinkSnapshot(
            pps=self.pps(now),
            loss_pct=self.loss_pct(),
            reboots=self.reboots,
            received=self._received,
            expected=self._missing + self._received,
        )

    def reset(self) -> None:
        self._samples.clear()
        self._recent.clear()
        self._recent_order.clear()
        self._max_seq = None
        self._received = 0
        self._missing = 0
