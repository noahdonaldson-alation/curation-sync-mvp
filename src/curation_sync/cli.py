"""Command-line entry point: argparse, exit codes, wiring (SPEC §5, §7)."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from curation_sync import report
from curation_sync.alation_client import AlationClient
from curation_sync.compare import build_plan
from curation_sync.config import Config, load_config
from curation_sync.errors import EXIT_OK, EXIT_UNEXPECTED, CurationSyncError
from curation_sync.logging_setup import ALWAYS, new_run_id, setup_logging
from curation_sync.models import Cls, Plan

DEFAULT_LOG_FILE = Path("logs/curation_sync.log")

log = logging.getLogger("curation_sync.cli")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env", metavar="NAME",
                        help="environment name: loads .env.NAME and config.NAME.toml")
    common.add_argument("--config", metavar="PATH", help="config TOML (overrides --env default)")
    common.add_argument("-v", "--verbose", action="count", default=0,
                        help="-v for INFO, -vv for DEBUG")
    common.add_argument("--log-file", metavar="PATH", help="log file path")

    parser = argparse.ArgumentParser(
        prog="curation_sync",
        description="Copy curated column descriptions from an Alation view to its table.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", parents=[common],
                   help="connectivity, auth, both objects exist, column counts")
    sub.add_parser("compare", parents=[common], help="read-only plan: problems + counts")
    apply_p = sub.add_parser("apply", parents=[common], help="compare, then write (build step 5)")
    apply_p.add_argument("--allow-overwrite", action="store_true")
    apply_p.add_argument("--dry-run", action="store_true")
    apply_p.add_argument("--confirm", metavar='"OVERWRITE N"')
    apply_p.add_argument("--include-table-description", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    base_dir: Path | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    base_dir = base_dir or Path.cwd()
    run_id = new_run_id()
    started = time.monotonic()
    summary: dict[str, Any] = {}

    cfg: Config | None = None
    try:
        cfg = load_config(args.config, args.env, environ, base_dir)
    except CurationSyncError as exc:
        log_file = _log_file(args, None, base_dir)
        setup_logging(args.verbose, log_file, run_id)
        return _fail(exc, exc.exit_code, run_id, log_file, args, started, summary)

    log_file = _log_file(args, cfg, base_dir)
    setup_logging(args.verbose, log_file, run_id, secrets=cfg.secrets)
    log.info("start command=%s env=%s auth=%s base_url=%s source=%d.%s target=%d.%s config=%s",
             args.command, cfg.env_name, cfg.auth_mode, cfg.base_url,
             cfg.source.ds_id, cfg.source.label, cfg.target.ds_id, cfg.target.label,
             cfg.config_path, extra=ALWAYS)
    try:
        handler = {"check": cmd_check, "compare": cmd_compare, "apply": cmd_apply}[args.command]
        handler(cfg, args, summary)
    except CurationSyncError as exc:
        return _fail(exc, exc.exit_code, run_id, log_file, args, started, summary)
    except Exception as exc:  # noqa: BLE001 - last-resort handler maps to exit 1
        return _fail(exc, EXIT_UNEXPECTED, run_id, log_file, args, started, summary)

    print(report.footer(run_id, log_file))
    _end(args, started, summary, EXIT_OK)
    return EXIT_OK


def cmd_check(cfg: Config, args: argparse.Namespace, summary: dict[str, Any]) -> None:
    client = AlationClient.from_config(cfg)
    src = client.find_object(cfg.source)
    tgt = client.find_object(cfg.target)
    src_cols = client.list_columns(src)
    tgt_cols = client.list_columns(tgt)
    summary.update(source_columns=len(src_cols), target_columns=len(tgt_cols))
    print(report.check(cfg, src, tgt, src_cols, tgt_cols))


def cmd_compare(cfg: Config, args: argparse.Namespace, summary: dict[str, Any]) -> Plan:
    client = AlationClient.from_config(cfg)
    src_cols = client.list_columns(client.find_object(cfg.source))
    tgt_cols = client.list_columns(client.find_object(cfg.target))
    plan = build_plan(src_cols, tgt_cols, cfg.overrides)
    counts = plan.counts()
    summary.update({cls.value.lower(): counts[cls] for cls in Cls})
    log.info("plan counts: %s", ", ".join(f"{c}={counts[c]}" for c in Cls))
    for warning in plan.warnings:
        log.warning(warning)
    print(report.compare(cfg, plan, args.verbose))
    return plan


def cmd_apply(cfg: Config, args: argparse.Namespace, summary: dict[str, Any]) -> None:
    raise CurationSyncError("apply is not built yet (SPEC §11 step 5, after the step-4 review)")


def _log_file(args: argparse.Namespace, cfg: Config | None, base_dir: Path) -> Path:
    if args.log_file:
        path = Path(args.log_file)
        return path if path.is_absolute() else base_dir / path
    return cfg.run.log_file if cfg else base_dir / DEFAULT_LOG_FILE


def _fail(exc: BaseException, code: int, run_id: str, log_file: Path,
          args: argparse.Namespace, started: float, summary: dict[str, Any]) -> int:
    # Traceback goes to the file; the console formatter drops it, leaving one line.
    log.error("%s", exc, exc_info=exc)
    print(report.footer(run_id, log_file), file=sys.stderr)
    _end(args, started, summary, code)
    return code


def _end(args: argparse.Namespace, started: float, summary: dict[str, Any], code: int) -> None:
    counts = " ".join(f"{k}={v}" for k, v in summary.items())
    log.info("end command=%s exit=%d duration=%.1fs %s", args.command, code,
             time.monotonic() - started, counts, extra=ALWAYS)
