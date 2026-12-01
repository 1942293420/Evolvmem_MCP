"""Calendar bounds for history selection, matching the reader's displayed dates."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))
_DAY = re.compile(r'\d{4}-\d{2}-\d{2}')
_STAMP = re.compile(r'\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})?)?', re.I)


class HistoryDateRange:
    def __init__(self, date_from: str = '', date_to: str = '') -> None:
        self.start = self._bound(date_from)
        last = self._bound(date_to)
        try:
            self.stop = last + timedelta(days=1) if last else None
        except OverflowError as exc:
            raise ValueError('invalid_history_date_range') from exc
        if self.start and self.stop and self.start >= self.stop:
            raise ValueError('invalid_history_date_range')
        self.enabled = bool(self.start or self.stop)

    @staticmethod
    def _bound(value: str) -> datetime | None:
        if value in ('', None):
            return None
        if not isinstance(value, str) or not _DAY.fullmatch(value):
            raise ValueError('invalid_history_date_range')
        try:
            return datetime.fromisoformat(value).replace(tzinfo=BEIJING)
        except ValueError as exc:
            raise ValueError('invalid_history_date_range') from exc

    def includes(self, value: str) -> bool:
        if not self.enabled:
            return True
        if not isinstance(value, str) or not _STAMP.fullmatch(value.strip()):
            return False
        try:
            stamp = datetime.fromisoformat(value.strip().replace('z', '+00:00').replace('Z', '+00:00'))
            # A zone-less source is compared by its displayed local calendar date;
            # this does not infer or rewrite the source timezone.
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=BEIJING)
            return (self.start is None or stamp >= self.start) and (self.stop is None or stamp < self.stop)
        except (ValueError, OverflowError):
            return False
