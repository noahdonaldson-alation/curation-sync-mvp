import logging
from pathlib import Path

import pytest

from curation_sync.logging_setup import ALWAYS, FILE_ONLY, REDACTED, setup_logging

SECRET = "tok-SECRET-123456"


def emit(verbosity: int, log_file: Path) -> list[str]:
    logger = setup_logging(verbosity, log_file, "run12345", [SECRET], console=False)
    logger.info("start compare", extra=ALWAYS)
    child = logging.getLogger("curation_sync.alation_client")
    child.info("GET /x -> 200")
    child.debug("per-column detail")
    child.warning("watch out")
    logger.info("end exit=0", extra=ALWAYS)
    for h in logger.handlers:
        h.flush()
    return log_file.read_text().splitlines()


def test_default_only_two_info_lines_plus_warnings(tmp_path: Path):
    lines = emit(0, tmp_path / "x.log")
    assert len(lines) == 3
    assert [ln.split(" | ")[1] for ln in lines] == ["INFO", "WARNING", "INFO"]
    assert all(" | run12345 | " in ln for ln in lines)


def test_v_adds_info(tmp_path: Path):
    lines = emit(1, tmp_path / "x.log")
    assert any("GET /x -> 200" in ln for ln in lines)
    assert not any("per-column" in ln for ln in lines)


def test_vv_adds_debug(tmp_path: Path):
    lines = emit(2, tmp_path / "x.log")
    assert any("per-column" in ln for ln in lines)


def test_token_redacted_in_message_args_and_traceback(tmp_path: Path):
    log_file = tmp_path / "x.log"
    logger = setup_logging(0, log_file, "r", [SECRET], console=False)
    logger.warning("token is %s", SECRET)
    try:
        raise RuntimeError(f"boom {SECRET}")
    except RuntimeError:
        logger.exception("failed")
    text = log_file.read_text()
    assert SECRET not in text
    assert text.count(REDACTED) >= 2
    assert "Traceback" in text


def test_console_quiet_by_default_and_no_tracebacks(tmp_path: Path, capsys: pytest.CaptureFixture):
    logger = setup_logging(0, tmp_path / "x.log", "r", [SECRET])
    logger.info("start", extra=ALWAYS)
    logger.info("detail")
    try:
        raise ValueError("bad")
    except ValueError:
        logger.exception("tb only in file", extra=FILE_ONLY)
        logger.error("one-line error %s", SECRET)
    err = capsys.readouterr().err
    assert "start" not in err and "detail" not in err
    assert "tb only in file" not in err and "Traceback" not in err
    assert "one-line error" in err and SECRET not in err
