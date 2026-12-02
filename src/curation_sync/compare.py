"""Pure comparison: source + target columns -> Plan. No network, no file I/O.

Rules (SPEC §5.2):
- Match by column name, case-insensitive; ``overrides`` maps renamed columns.
- A description is empty when it is None or whitespace-only. Non-empty text is
  never altered; equality ignores line-ending differences (CRLF/CR -> LF) only.

MVP syncs the column ``description`` field only. Titles / custom fields would
be added as further per-field classifications, not by changing matching.
"""

from __future__ import annotations

import html
import logging
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence

from curation_sync.models import Cls, ColumnRecord, Plan, PlanItem

log = logging.getLogger(__name__)


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def is_empty(text: str | None) -> bool:
    return text is None or text.strip() == ""


def descriptions_equal(a: str, b: str) -> bool:
    return normalize_newlines(a) == normalize_newlines(b)


_TAG = re.compile(r"<[^>]*>")
_SPACE = re.compile(r"\s+")
OVERWRITE_DIFFERENT = "target has a different description"
OVERWRITE_FORMAT_ONLY = "same visible text, HTML/formatting differs"


def visible_text(text: str) -> str:
    """Approximate rendered text: tags dropped, entities decoded, whitespace collapsed.

    Used only to annotate OVERWRITE items for the reviewer. Never used to decide
    a class or to produce text that gets written.
    """
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()


def classify_pair(source: ColumnRecord, target: ColumnRecord) -> PlanItem:
    if is_empty(source.description):
        return PlanItem(Cls.SOURCE_EMPTY, source, target, "source has no description")
    if is_empty(target.description):
        return PlanItem(Cls.COPY, source, target)
    assert source.description is not None and target.description is not None
    if descriptions_equal(source.description, target.description):
        return PlanItem(Cls.IDENTICAL, source, target)
    same_visible = visible_text(source.description) == visible_text(target.description)
    reason = OVERWRITE_FORMAT_ONLY if same_visible else OVERWRITE_DIFFERENT
    return PlanItem(Cls.OVERWRITE, source, target, reason)


def _index(columns: Sequence[ColumnRecord]) -> dict[str, list[ColumnRecord]]:
    idx: dict[str, list[ColumnRecord]] = defaultdict(list)
    for col in columns:
        idx[col.name.casefold()].append(col)
    return idx


def build_plan(
    source: Sequence[ColumnRecord],
    target: Sequence[ColumnRecord],
    overrides: Mapping[str, str] | None = None,
) -> Plan:
    overrides = overrides or {}
    overrides_cf = {k.casefold(): v for k, v in overrides.items()}
    src_idx = _index(source)
    tgt_idx = _index(target)
    warnings = [
        f"override source column {name!r} not found in source"
        for name in overrides
        if name.casefold() not in src_idx
    ]

    # Pass 1: resolve each source column to zero, one, or several target candidates.
    resolved: list[tuple[ColumnRecord, str | None, list[ColumnRecord]]] = []
    for col in source:
        override = overrides_cf.get(col.name.casefold())
        wanted = override or col.name
        resolved.append((col, override, tgt_idx.get(wanted.casefold(), [])))

    # Every target any source column points at is "claimed" (never TARGET_ONLY).
    claims: dict[int, int] = defaultdict(int)
    for _, _, candidates in resolved:
        for tgt in candidates:
            claims[id(tgt)] += 1

    # Pass 2: classify.
    items: list[PlanItem] = []
    for col, override, candidates in resolved:
        items.append(_classify(col, override, candidates, src_idx, claims))

    items.extend(
        PlanItem(Cls.TARGET_ONLY, None, tgt, "not in source")
        for tgt in target
        if claims[id(tgt)] == 0
    )

    for item in items:
        log.debug("%s %s %s", item.cls, item.name, item.reason)
    return Plan(items=items, source_count=len(source), target_count=len(target), warnings=warnings)


def _classify(
    col: ColumnRecord,
    override: str | None,
    candidates: list[ColumnRecord],
    src_idx: Mapping[str, list[ColumnRecord]],
    claims: Mapping[int, int],
) -> PlanItem:
    if not override and len(src_idx[col.name.casefold()]) > 1:
        return PlanItem(Cls.AMBIGUOUS, col, None, "multiple source columns differ only by case")
    if not candidates:
        reason = f"override target {override!r} not in target" if override else "not in target"
        return PlanItem(Cls.NO_TARGET, col, None, reason)
    if len(candidates) > 1:
        names = ", ".join(t.name for t in candidates)
        return PlanItem(Cls.AMBIGUOUS, col, None, f"several target columns match: {names}")
    target = candidates[0]
    if claims[id(target)] > 1:
        return PlanItem(Cls.AMBIGUOUS, col, target,
                        f"target {target.name!r} is matched by several source columns")
    return classify_pair(col, target)
