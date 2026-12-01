"""Shared adapter result types."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class SyncResult:
    source: str
    status: str  # ok | partial | failed | skipped
    seen: int = 0
    written: int = 0
    unchanged: int = 0
    skipped: int = 0
    since: str | None = None
    until: str | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
