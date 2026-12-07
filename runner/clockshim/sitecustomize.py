"""Replay clock and process table for Python detectors (SPEC.md section 5).

Python imports `sitecustomize` at startup from any folder on PYTHONPATH. When SFC_NOW is set:

- `time.time()`, `time.time_ns()`, `time.monotonic()` and `time.perf_counter()` read the frame's
  time, fixed for the whole call: the detector judges one snapshot at one moment;
- `time.sleep(s)` returns at once and does not move the clock, so a detector cannot cross a
  threshold while it looks at one frame. A loop that waits for time to pass never ends and runs
  into the runner's call limit, which counts as an error (SPEC.md section 5);
- `datetime.datetime.now()`, `utcnow()`, `today()` and `datetime.date.today()` follow the clock;
- when SFC_PROCS names a JSON file `{"alive": [pid, ...]}`, `os.kill(pid, 0)` answers from it
  (ProcessLookupError for a pid not listed), and any other signal raises PermissionError: replay
  never signals a real process.

Not covered: asyncio's event loop and threading timeouts, which wait on the OS. Detectors must not
wait in replay (SPEC.md section 5). If the detector's own Python already has a `sitecustomize`,
this one runs instead of it.
"""

import os

_raw = os.environ.get("SFC_NOW")
if _raw:
    import datetime as _dt
    import json as _json
    import time as _time

    _base = float(_raw)

    def _now() -> float:
        return _base

    def _sleep(seconds) -> None:
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")

    _time.time = _now
    _time.time_ns = lambda: int(round(_now() * 1_000_000_000))
    _time.monotonic = _now
    _time.monotonic_ns = lambda: int(round(_now() * 1_000_000_000))
    _time.perf_counter = _now
    _time.perf_counter_ns = lambda: int(round(_now() * 1_000_000_000))
    _time.sleep = _sleep

    _real_datetime = _dt.datetime
    _real_date = _dt.date

    class _ReplayDatetime(_real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(_now(), tz)

        @classmethod
        def utcnow(cls):
            return cls.fromtimestamp(_now(), _dt.timezone.utc).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.fromtimestamp(_now())

    class _ReplayDate(_real_date):
        @classmethod
        def today(cls):
            return cls.fromtimestamp(_now())

    _ReplayDatetime.__name__ = _ReplayDatetime.__qualname__ = "datetime"
    _ReplayDate.__name__ = _ReplayDate.__qualname__ = "date"
    _dt.datetime = _ReplayDatetime
    _dt.date = _ReplayDate

    _procs_path = os.environ.get("SFC_PROCS")
    if _procs_path:
        try:
            with open(_procs_path, encoding="utf-8") as _f:
                _alive = frozenset(int(p) for p in _json.load(_f).get("alive", []))
        except (OSError, ValueError, TypeError, AttributeError):
            _alive = frozenset()

        def _kill(pid, sig):
            if sig != 0:
                raise PermissionError(1, "replay never signals a process")
            if int(pid) not in _alive:
                raise ProcessLookupError(3, "No such process")

        os.kill = _kill
