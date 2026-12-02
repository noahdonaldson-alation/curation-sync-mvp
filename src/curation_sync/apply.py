"""apply: overwrite gate, backup, batched PATCH, job polling, verify (SPEC §5.3, §6).

Safety rules enforced here, independent of how the Plan was built:
- Only COPY items, plus OVERWRITE items when the overwrite was acknowledged.
- Never an empty or whitespace-only description; never a key outside the target
  object; never a key inside the source object.
- The backup is written before the first write. --dry-run writes nothing at all.
"""

from __future__ import annotations

import getpass
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from curation_sync.alation_client import JOB_FAILED, AlationClient
from curation_sync.compare import is_empty
from curation_sync.errors import AlationError, CurationSyncError, OverwriteNotAcknowledged
from curation_sync.models import Cls, ColumnRecord, ObjectInfo, Plan, PlanItem

log = logging.getLogger(__name__)

Prompt = Callable[[str], str]


class UnsafeWrite(CurationSyncError):
    """A write that breaks a safety rule. Indicates a bug; nothing is sent."""


@dataclass
class Acknowledgment:
    user: str
    when: str
    count: int

    def summary(self) -> str:
        return f"{self.user}@{self.when} count={self.count}"


@dataclass
class ApplyResult:
    planned: list[PlanItem]
    dry_run: bool
    ack: Acknowledgment | None = None
    backup_path: Path | None = None
    job_ids: list[int] = field(default_factory=list)
    written: list[str] = field(default_factory=list)          # keys sent in successful jobs
    verified: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)     # key -> reason


@dataclass
class ApplyOptions:
    allow_overwrite: bool
    dry_run: bool
    confirm: str | None
    batch_size: int
    backup_dir: Path
    job_timeout_seconds: float
    job_poll_seconds: float


def run_apply(
    client: AlationClient,
    plan: Plan,
    source: ObjectInfo,
    target: ObjectInfo,
    target_columns: list[ColumnRecord],
    opts: ApplyOptions,
    run_id: str,
    backup_meta: dict[str, Any],
    out: Callable[[str], None],
    prompt: Prompt,
    is_tty: bool,
) -> ApplyResult:
    """SPEC §5.3 steps 2-8. The caller has already run compare (step 1)."""
    ack = overwrite_gate(plan, opts.allow_overwrite, opts.confirm, is_tty, prompt, out)
    items = select_writes(plan, ack)
    payload = build_payload(items, source, target)  # safety checks run in dry-run too
    result = ApplyResult(planned=items, dry_run=opts.dry_run, ack=ack)
    if opts.dry_run or not payload:
        return result

    result.backup_path = write_backup(opts.backup_dir, run_id, target, target_columns,
                                      backup_meta)
    log.info("backup written: %s", result.backup_path)

    chunks = batches(payload, opts.batch_size)
    for n, chunk in enumerate(chunks, start=1):
        keys = [row["key"] for row in chunk]
        log.info("batch %d/%d: %d column(s)", n, len(chunks), len(chunk))
        try:
            job_id = client.patch_column_descriptions(target.ds_id, chunk)
            result.job_ids.append(job_id)
            log.info("batch %d/%d: job %d submitted", n, len(chunks), job_id)
            job = client.wait_for_job(job_id, opts.job_timeout_seconds, opts.job_poll_seconds)
        except AlationError as exc:
            log.error("batch %d/%d failed: %s", n, len(chunks), exc)
            result.failed.update({key: str(exc) for key in keys})
            continue
        status = str(job.get("status", "")).lower()
        log.info("batch %d/%d: job %d %s", n, len(chunks), job_id, status)
        if status == JOB_FAILED:
            msg = str(job.get("msg") or "job failed")[:200]
            log.error("job %d failed: %s", job_id, msg)
            result.failed.update({key: f"job {job_id} failed: {msg}" for key in keys})
        else:
            result.written.extend(keys)

    if result.written:
        verify([i for i in items if i.target and i.target.key in result.written],
               client.list_columns(target), result)
    return result


# -- overwrite gate (SPEC §6) ------------------------------------------------------

def expected_ack(count: int) -> str:
    return f"OVERWRITE {count}"


def overwrite_gate(
    plan: Plan,
    allow_overwrite: bool,
    confirm: str | None,
    is_tty: bool,
    prompt: Prompt,
    out: Callable[[str], None],
) -> Acknowledgment | None:
    """Return an Acknowledgment if overwrites may proceed, None if there are none to gate.

    Raises OverwriteNotAcknowledged on any mismatch. The expected string is built
    from the fresh plan of this run, so an approval for an older count never applies.
    """
    if confirm is not None and not allow_overwrite:
        log.warning("--confirm given without --allow-overwrite; nothing written")
        raise OverwriteNotAcknowledged("--confirm requires --allow-overwrite. Nothing written.")
    if not allow_overwrite:
        return None

    overwrites = plan.of(Cls.OVERWRITE)
    count = len(overwrites)
    expected = expected_ack(count)
    if count == 0 and confirm is None:
        return None

    if overwrites:
        out(format_overwrite_list(overwrites))
    if confirm is not None:
        answer: str | None = confirm
    elif is_tty:
        try:
            answer = prompt(
                f"Type {expected} to overwrite {count} existing target descriptions "
                f"(anything else aborts): "
            )
        except (EOFError, KeyboardInterrupt):
            answer = None
    else:
        answer = None

    if answer != expected:
        reason = ("no TTY and no --confirm" if answer is None and not is_tty and confirm is None
                  else f"expected {expected!r}")
        log.warning("overwrite not acknowledged (%s); nothing written", reason)
        raise OverwriteNotAcknowledged(f"overwrite not acknowledged: {reason}. Nothing written.")

    ack = Acknowledgment(user=_os_user(), when=_now(), count=count)
    log.info("overwrite acknowledged by %s at %s for %d column(s)", ack.user, ack.when, count)
    return ack


def format_overwrite_list(items: list[PlanItem]) -> str:
    """Full, untruncated old and new text for every overwrite."""
    lines = [f"OVERWRITES ({len(items)}) - full text"]
    for item in items:
        assert item.source and item.target
        lines += [
            f"  {item.name}  [{item.target.key}]  ({item.reason})",
            "    current target:",
            _indent(item.target.description or ""),
            "    new (from source):",
            _indent(item.source.description or ""),
        ]
    return "\n".join(lines)


# -- selection + safety --------------------------------------------------------------

def select_writes(plan: Plan, ack: Acknowledgment | None) -> list[PlanItem]:
    allowed = {Cls.COPY} | ({Cls.OVERWRITE} if ack is not None else set())
    return [item for item in plan.items if item.cls in allowed]


def build_payload(items: list[PlanItem], source: ObjectInfo, target: ObjectInfo
                  ) -> list[dict[str, str]]:
    target_prefix = f"{target.key}.".casefold()
    source_prefix = f"{source.key}.".casefold()
    payload = []
    for item in items:
        if item.source is None or item.target is None or item.cls not in (Cls.COPY,
                                                                           Cls.OVERWRITE):
            raise UnsafeWrite(f"refusing to write {item.cls} item {item.name!r}")
        key, text = item.target.key, item.source.description
        if text is None or is_empty(text):
            raise UnsafeWrite(f"refusing to write an empty description to {key}")
        if not key.casefold().startswith(target_prefix) or key.casefold().startswith(
                source_prefix):
            raise UnsafeWrite(f"refusing to write {key}: not a column of {target.key}")
        payload.append({"key": key, "description": text})  # verbatim, never altered
    return payload


def batches(payload: list[dict[str, str]], size: int) -> list[list[dict[str, str]]]:
    return [payload[i: i + size] for i in range(0, len(payload), size)]


# -- backup -----------------------------------------------------------------------------

def write_backup(backup_dir: Path, run_id: str, target: ObjectInfo,
                 columns: list[ColumnRecord], meta: dict[str, Any]) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"{run_id}_{target.schema}.{target.name}.json"
    body = {
        **meta,
        "run_id": run_id,
        "created_at": _now(),
        "target": {"ds_id": target.ds_id, "id": target.id, "key": target.key,
                   "schema": target.schema, "name": target.name},
        "columns": [{"key": c.key, "name": c.name, "id": c.id, "description": c.description}
                    for c in columns],
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


# -- verify -----------------------------------------------------------------------------

def verify(items: list[PlanItem], current: list[ColumnRecord], result: ApplyResult) -> None:
    """Byte-for-byte check of every written key against the fresh target read."""
    now = {c.key: c.description for c in current}
    for item in items:
        assert item.source and item.target
        key = item.target.key
        if key in result.failed:
            continue
        if key not in now:
            result.failed[key] = "column not found on re-read"
        elif now[key] == item.source.description:
            result.verified.append(key)
        else:
            result.failed[key] = "value after write differs from source"


# -- helpers ----------------------------------------------------------------------------

def _indent(text: str) -> str:
    return "\n".join(f"      {line}" for line in (text.splitlines() or [""]))


def _os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - username is informational only
        return "unknown"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
