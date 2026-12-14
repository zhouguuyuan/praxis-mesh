"""Bounded binary diagnostics from controlled processes; caller owns start/deadline/process-group cleanup."""
from __future__ import annotations

import os
import selectors

DEFAULT_OUTPUT_LIMIT_BYTES = 8 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024


def validate_output_limit(value: int) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("output budget must be a positive integer number of bytes")
    return value


class BoundedLog:
    """Aggregate head/tail log budget without ownership of the binary sink or exposed direct-write descriptors."""

    def __init__(self, sink, limit_bytes=DEFAULT_OUTPUT_LIMIT_BYTES):
        self.limit_bytes = validate_output_limit(limit_bytes)
        self.sink = sink
        self.captured_bytes = 0
        self.observed_bytes = 0
        self.status = "INCOMPLETE"
        self.error = ""

    @property
    def failed(self):
        return self.status in ("OUTPUT_LIMIT", "CAPTURE_ERROR")

    def write(self, data):
        data = data.encode("utf-8") if isinstance(data, str) else data
        self.observed_bytes += len(data)
        if self.failed:
            return 0
        allowed = min(len(data), self.limit_bytes - self.captured_bytes)
        written = 0
        try:
            while written < allowed:
                n = self.sink.write(data[written:min(allowed, written + _CHUNK_BYTES)])
                if not isinstance(n, int) or n <= 0:
                    raise OSError("log sink made no write progress")
                written += n
                self.captured_bytes += n
            self.sink.flush()
        except (OSError, ValueError, TypeError) as exc:
            self.status, self.error = "CAPTURE_ERROR", f"{type(exc).__name__}: {exc}"
            return written
        if allowed < len(data):
            self.status, self.error = "OUTPUT_LIMIT", "cumulative log byte budget exceeded"
        return written

    def flush(self):
        try:
            self.sink.flush()
        except (OSError, ValueError) as exc:
            self.status, self.error = "CAPTURE_ERROR", f"{type(exc).__name__}: {exc}"

    def receipt(self):
        return {"budget_bytes": self.limit_bytes, "captured_bytes": self.captured_bytes,
                "observed_bytes": self.observed_bytes, "complete": not self.failed,
                "status": self.status if self.failed else "COMPLETE", "error": self.error}


class OutputCapture:
    """Pump at most four 64 KiB chunks per call; never start/terminate/wait on behalf of callers."""

    def __init__(self, proc, *, stdout_sink, stderr_sink=None,
                 limit_bytes=DEFAULT_OUTPUT_LIMIT_BYTES):
        self.limit_bytes = validate_output_limit(limit_bytes)
        self.captured_bytes = 0
        self.observed_bytes = 0
        self.status, self.error = "INCOMPLETE", ""
        self._selector = selectors.DefaultSelector()
        self._pipes = []
        self._closed = False
        self.streams = {}
        try:
            for name, pipe, sink in (("stdout", proc.stdout, stdout_sink),
                                     ("stderr", proc.stderr, stderr_sink)):
                if pipe is None:
                    continue
                self._pipes.append(pipe)
                if sink is None:
                    raise ValueError(f"{name} pipe requires a binary sink")
                os.set_blocking(pipe.fileno(), False)
                self.streams[name] = {"captured_bytes": 0, "observed_bytes": 0}
                self._selector.register(pipe, selectors.EVENT_READ, (name, sink))
            if not self._pipes:
                raise ValueError("capture requires stdout/stderr PIPE")
        except (OSError, ValueError, TypeError) as exc:
            self.status, self.error = "CAPTURE_ERROR", f"{type(exc).__name__}: {exc}"

    @property
    def done(self):
        return not self._closed and not self._selector.get_map()

    @property
    def failed(self):
        return self.status in ("OUTPUT_LIMIT", "CAPTURE_ERROR")

    def pump(self):
        if self.failed or self._closed:
            return
        try:
            for _ in range(2):
                ready = self._selector.select(0)
                if not ready:
                    break
                for key, _event in ready:
                    name, sink = key.data
                    try:
                        data = os.read(key.fd, _CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if not data:
                        self._selector.unregister(key.fileobj)
                        continue
                    self.observed_bytes += len(data)
                    self.streams[name]["observed_bytes"] += len(data)
                    kept = data[:max(0, self.limit_bytes - self.captured_bytes)]
                    written = 0
                    while written < len(kept):
                        n = sink.write(kept[written:])
                        if not isinstance(n, int) or n <= 0:
                            if isinstance(sink, BoundedLog) and sink.failed:
                                self.status, self.error = sink.status, sink.error
                                return
                            raise OSError("capture sink made no write progress")
                        written += n
                        self.captured_bytes += n
                        self.streams[name]["captured_bytes"] += n
                        if isinstance(sink, BoundedLog) and sink.failed:
                            self.status, self.error = sink.status, sink.error
                            return
                    sink.flush()
                    if isinstance(sink, BoundedLog) and sink.failed:
                        self.status, self.error = sink.status, sink.error
                        return
                    if len(kept) < len(data):
                        self.status, self.error = "OUTPUT_LIMIT", "stdout+stderr byte budget exceeded"
                        return
            if self.done:
                self.status = "COMPLETE"
        except (OSError, ValueError, TypeError) as exc:
            self.status, self.error = "CAPTURE_ERROR", f"{type(exc).__name__}: {exc}"

    def receipt(self):
        return {"budget_bytes": self.limit_bytes, "captured_bytes": self.captured_bytes,
                "observed_bytes": self.observed_bytes,
                "streams": {name: dict(row) for name, row in self.streams.items()},
                "complete": self.status == "COMPLETE", "status": self.status, "error": self.error}

    def close(self):
        if self._closed:
            return
        if not self.failed and self.status != "COMPLETE":
            self.status, self.error = "CAPTURE_ERROR", "capture closed before all stream EOFs"
        self._selector.close()
        for pipe in self._pipes:
            pipe.close()
        self._closed = True
