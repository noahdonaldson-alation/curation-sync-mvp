"""Console output formatting. Returns strings; printing is the caller's job."""

from __future__ import annotations

from typing import TYPE_CHECKING

from curation_sync.compare import is_empty
from curation_sync.config import Config
from curation_sync.models import Cls, ColumnRecord, ObjectInfo, Plan, PlanItem

if TYPE_CHECKING:
    from curation_sync.apply import ApplyResult

TRUNCATE = 80


def header(cfg: Config) -> str:
    return f"Environment: {cfg.env_name}   {cfg.base_url}"


def footer(run_id: str, log_file: object) -> str:
    return f"run_id: {run_id}   log: {log_file}"


def check(cfg: Config, src: ObjectInfo, tgt: ObjectInfo,
          src_cols: list[ColumnRecord], tgt_cols: list[ColumnRecord]) -> str:
    def line(role: str, ref_label: str, info: ObjectInfo, cols: list[ColumnRecord]) -> str:
        described = sum(not is_empty(c.description) for c in cols)
        kind = info.table_type or "?"
        return (f"{role}: {ref_label:<30} type: {kind:<6} id: {info.id:<8} "
                f"columns: {len(cols):<5} with description: {described}")

    return "\n".join([
        header(cfg),
        f"Reachable: yes   Auth: OK ({cfg.auth_mode})",
        line("Source", cfg.source.label, src, src_cols),
        line("Target", cfg.target.label, tgt, tgt_cols),
    ])


def compare(cfg: Config, plan: Plan, verbosity: int = 0, for_apply: bool = False) -> str:
    counts = plan.counts()
    n_copy, n_over = counts[Cls.COPY], counts[Cls.OVERWRITE]
    width = max((len(item.name) for item in plan.items), default=10)
    lines = [
        header(cfg),
        f"Source: {cfg.source.label:<30} columns: {plan.source_count}",
        f"Target: {cfg.target.label:<30} columns: {plan.target_count}",
        f"Matched: {plan.matched}   To copy (fill empty): {n_copy}   "
        f"Identical: {counts[Cls.IDENTICAL]}   Would overwrite: {n_over}",
    ]
    for warning in plan.warnings:
        lines.append(f"WARNING: {warning}")

    problems = plan.problems()
    lines.append("")
    lines.append(f"PROBLEMS ({len(problems)})" if problems else "PROBLEMS: none")
    for item in problems:
        lines.append(_item_line(item, width))
        if item.cls is Cls.OVERWRITE and verbosity >= 1:
            lines.extend(_overwrite_detail(item, full=verbosity >= 2))

    if verbosity >= 1:
        for cls in (Cls.COPY, Cls.IDENTICAL):
            items = plan.of(cls)
            if items:
                lines.append("")
                lines.append(f"{cls} ({len(items)})")
                lines.extend(_item_line(item, width) for item in items)

    if for_apply:
        return "\n".join(lines)
    lines.append("")
    if n_copy:
        msg = f"Run 'apply' to copy {n_copy} description{'s' if n_copy != 1 else ''}."
    else:
        msg = "Nothing to copy."
    if n_over:
        msg += " Overwrites are skipped unless --allow-overwrite."
    lines.append(msg)
    return "\n".join(lines)


def _item_line(item: PlanItem, width: int) -> str:
    return f"  {item.cls.value:<13} {item.name:<{width}}  {item.reason}".rstrip()


def _overwrite_detail(item: PlanItem, full: bool) -> list[str]:
    assert item.source and item.target
    return [
        f"      source: {_show(item.source.description, full)}",
        f"      target: {_show(item.target.description, full)}",
    ]


def _show(text: str | None, full: bool) -> str:
    text = text or ""
    if full:
        return repr(text)
    one_line = text.replace("\r", " ").replace("\n", " ")
    return one_line if len(one_line) <= TRUNCATE else one_line[: TRUNCATE - 3] + "..."


def apply_result(plan: Plan, result: ApplyResult) -> str:
    n_over = len(plan.of(Cls.OVERWRITE))
    lines = [""]
    if n_over and result.ack is None:
        lines.append(f"Skipping {n_over} overwrite{'s' if n_over != 1 else ''} "
                     f"(use --allow-overwrite to include).")
    if result.ack:
        lines.append(f"Overwrite acknowledged: {result.ack.summary()}")
    if not result.planned:
        lines.append("Nothing to write.")
        return "\n".join(lines)

    width = max(len(item.name) for item in result.planned)
    if result.dry_run:
        lines.append(f"DRY RUN: would write {len(result.planned)} description(s):")
        lines += [f"  {item.cls.value:<10} {item.name:<{width}}  -> {item.target.key}"
                  for item in result.planned if item.target]
        lines.append("Nothing written. No backup created.")
        return "\n".join(lines)

    lines.append(f"Backup: {result.backup_path}")
    if result.job_ids:
        lines.append("Jobs: " + ", ".join(str(j) for j in result.job_ids))
    lines.append(f"Written: {len(result.written)}   Verified: {len(result.verified)}   "
                 f"Failed: {len(result.failed)}")
    for key, reason in result.failed.items():
        lines.append(f"  FAILED  {key}  {reason}")
    return "\n".join(lines)
