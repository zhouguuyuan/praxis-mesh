"""Aggregate Pi tool events without retaining paths, commands, arguments or output."""
from __future__ import annotations


class Activity:
    def __init__(self):
        self.calls = self.before_mutation = self.reads = self.measured = 0
        self.lines = self.repeated = self.duplicates = 0
        self.mutating = False

    def observe(self, event: dict) -> None:
        kind, name = event.get('type'), event.get('toolName')
        if kind == 'tool_execution_start':
            self.calls += 1
            self.mutating |= name in ('edit', 'write')
            if not self.mutating:
                self.before_mutation += 1
        if kind != 'tool_execution_end' or name != 'read' or event.get('isError') is not False:
            return
        self.reads += 1
        result = event.get('result')
        details = result.get('details') if isinstance(result, dict) else None
        data = details.get('leafRead') if isinstance(details, dict) else None
        if not isinstance(data, dict):
            return
        lines, repeated = data.get('lines'), data.get('repeated')
        if type(lines) is int and type(repeated) is int and 0 <= repeated <= lines <= 2000:
            self.measured += 1
            self.lines += lines
            self.repeated += repeated
            self.duplicates += int(lines > 0 and lines == repeated)

    def summary(self) -> dict:
        return {'calls': self.calls, 'before_first_write': self.before_mutation if self.mutating else None,
                'reads': self.reads, 'measured': self.measured, 'lines': self.lines,
                'repeated_lines': self.repeated, 'duplicate_reads': self.duplicates}
