import json
from pathlib import Path

import pytest
import responses

from curation_sync.alation_client import COLUMN_PATH, TABLE_PATH
from curation_sync.cli import main
from tests.conftest import ACCESS_TOKEN, CLIENT_SECRET, TOKEN

BASE = "https://lab.example.test"
VIEW = {"id": 11, "key": "1.VIEW_SCHEMA.vw_member_summary", "name": "vw_member_summary",
        "ds_id": 1, "table_type": "VIEW"}
TABLE = {"id": 22, "key": "2.TABLE_SCHEMA.t_member_summary", "name": "t_member_summary",
         "ds_id": 2, "table_type": "TABLE"}


def col(table, name, desc=None):
    return {"id": f"{table['id']}-{name}", "key": f"{table['key']}.{name}", "name": name,
            "description": desc, "table_id": table["id"]}


def mock_tenant(source_cols, target_cols):
    """Register table lookups and columns; config page_size=2 so pages are chunked."""
    def tables(request):
        name = request.params["name"]
        return 200, {}, json.dumps([VIEW] if name == VIEW["name"] else [TABLE])

    responses.add_callback(responses.GET, BASE + TABLE_PATH, callback=tables)

    def columns(request):
        rows = source_cols if request.params["table_id"] == "11" else target_cols
        skip, limit = int(request.params["skip"]), int(request.params["limit"])
        return 200, {}, json.dumps(rows[skip: skip + limit])

    responses.add_callback(responses.GET, BASE + COLUMN_PATH, callback=columns)


def log_lines(project: Path) -> list[str]:
    return (project / "logs" / "curation_sync.log").read_text().splitlines()


@responses.activate
def test_check(project: Path, capsys):
    mock_tenant([col(VIEW, "a", "x"), col(VIEW, "b")], [col(TABLE, "a")])
    assert main(["check", "--env", "lab"], environ={}, base_dir=project) == 0
    out = capsys.readouterr().out
    assert "Environment: lab   https://lab.example.test" in out
    assert "Auth: OK" in out
    assert "columns: 2" in out and "with description: 1" in out
    assert "run_id:" in out


@responses.activate
def test_compare_default_output_and_logging(project: Path, capsys):
    mock_tenant(
        [col(VIEW, "copy_me", "desc"), col(VIEW, "same", "s"), col(VIEW, "diff", "new"),
         col(VIEW, "empty"), col(VIEW, "load_ts", "x")],
        [col(TABLE, "COPY_ME"), col(TABLE, "same", "s"), col(TABLE, "diff", "old"),
         col(TABLE, "empty"), col(TABLE, "etl_batch_id")],
    )
    assert main(["compare", "--env", "lab"], environ={}, base_dir=project) == 0
    out = capsys.readouterr().out
    assert "Matched: 4   To copy (fill empty): 1   Identical: 1   Would overwrite: 1" in out
    assert "PROBLEMS (4)" in out
    assert "OVERWRITE" in out and "NO_TARGET" in out and "TARGET_ONLY" in out
    assert "copy_me" not in out  # COPY rows hidden without -v
    assert "Run 'apply' to copy 1 description. Overwrites are skipped" in out

    lines = log_lines(project)
    assert len(lines) == 2  # exactly start + end at default verbosity
    assert "start command=compare env=lab" in lines[0]
    assert "end command=compare exit=0" in lines[1] and "copy=1" in lines[1]
    assert TOKEN not in "\n".join(lines) + out


@responses.activate
def test_compare_v_shows_copy_and_overwrite_text(project: Path, capsys):
    mock_tenant([col(VIEW, "a", "desc"), col(VIEW, "b", "new text")],
                [col(TABLE, "a"), col(TABLE, "b", "old text")])
    assert main(["compare", "--env", "lab", "-v"], environ={}, base_dir=project) == 0
    out = capsys.readouterr().out
    assert "COPY (1)" in out and "source: new text" in out and "target: old text" in out
    assert any("GET /integration/v2/column/ -> 200" in ln for ln in log_lines(project))


@responses.activate
def test_compare_vv_logs_debug_without_token(project: Path, capsys):
    mock_tenant([col(VIEW, "a", "desc")], [col(TABLE, "a")])
    assert main(["compare", "--env", "lab", "-vv"], environ={}, base_dir=project) == 0
    text = "\n".join(log_lines(project))
    assert "| DEBUG |" in text and "response body" in text
    assert TOKEN not in text + capsys.readouterr().err


def test_config_error_exit_2(project: Path, capsys):
    assert main(["compare", "--env", "nope"], environ={}, base_dir=project) == 2
    err = capsys.readouterr().err
    assert ".env.nope" in err and "run_id:" in err and "Traceback" not in err
    assert "Traceback" in (project / "logs" / "curation_sync.log").read_text()


@responses.activate
def test_auth_error_exit_3(project: Path, capsys):
    responses.get(BASE + TABLE_PATH, status=401)
    assert main(["check", "--env", "lab"], environ={}, base_dir=project) == 3
    err = capsys.readouterr().err
    assert "check ALATION_API_TOKEN" in err and TOKEN not in err


@responses.activate
def test_missing_object_exit_3(project: Path, capsys):
    responses.get(BASE + TABLE_PATH, json=[])
    assert main(["compare", "--env", "lab"], environ={}, base_dir=project) == 3
    assert "1.VIEW_SCHEMA.vw_member_summary" in capsys.readouterr().err


def test_apply_not_built_yet_writes_nothing(project: Path):
    with responses.RequestsMock() as rsps:  # any HTTP call would fail the test
        assert main(["apply", "--env", "lab"], environ={}, base_dir=project) == 1
        assert len(rsps.calls) == 0


def test_requires_subcommand():
    with pytest.raises(SystemExit):
        main([])


@responses.activate
def test_oauth_end_to_end_redacts_secrets(oauth_project: Path, capsys):
    responses.post(BASE + "/oauth/v2/token/",
                   json={"access_token": ACCESS_TOKEN, "expires_in": 3600})
    mock_tenant([col(VIEW, "a", "desc")], [col(TABLE, "a")])
    assert main(["check", "--env", "lab", "-vv"], environ={}, base_dir=oauth_project) == 0
    out = capsys.readouterr()
    assert "Auth: OK (oauth)" in out.out
    text = "\n".join(log_lines(oauth_project)) + out.out + out.err
    assert "auth=oauth" in text
    for secret in (CLIENT_SECRET, ACCESS_TOKEN):
        assert secret not in text
