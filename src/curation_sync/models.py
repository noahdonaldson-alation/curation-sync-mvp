from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum


class Cls(StrEnum):
    COPY = "COPY"
    IDENTICAL = "IDENTICAL"
    OVERWRITE = "OVERWRITE"
    SOURCE_EMPTY = "SOURCE_EMPTY"
    NO_TARGET = "NO_TARGET"
    TARGET_ONLY = "TARGET_ONLY"
    AMBIGUOUS = "AMBIGUOUS"


PROBLEM_CLASSES = (Cls.OVERWRITE, Cls.SOURCE_EMPTY, Cls.NO_TARGET, Cls.TARGET_ONLY, Cls.AMBIGUOUS)
MATCHED_CLASSES = (Cls.COPY, Cls.IDENTICAL, Cls.OVERWRITE, Cls.SOURCE_EMPTY)


@dataclass(frozen=True)
class ColumnRecord:
    """One column as read from Alation. ``key`` is taken verbatim from the API response."""

    name: str
    key: str
    description: str | None = None
    id: int | None = None


@dataclass(frozen=True)
class ObjectInfo:
    """A resolved table or view."""

    id: int
    key: str
    name: str
    schema: str
    ds_id: int
    table_type: str | None = None


@dataclass(frozen=True)
class PlanItem:
    cls: Cls
    source: ColumnRecord | None
    target: ColumnRecord | None
    reason: str = ""

    @property
    def name(self) -> str:
        col = self.source or self.target
        return col.name if col else ""


@dataclass
class Plan:
    items: list[PlanItem]
    source_count: int
    target_count: int
    warnings: list[str] = field(default_factory=list)

    def counts(self) -> Counter[Cls]:
        return Counter(item.cls for item in self.items)

    @property
    def matched(self) -> int:
        counts = self.counts()
        return sum(counts[c] for c in MATCHED_CLASSES)

    def of(self, cls: Cls) -> list[PlanItem]:
        return [item for item in self.items if item.cls is cls]

    def problems(self) -> list[PlanItem]:
        order = {c: i for i, c in enumerate(PROBLEM_CLASSES)}
        return sorted(
            (item for item in self.items if item.cls in order),
            key=lambda item: order[item.cls],
        )
