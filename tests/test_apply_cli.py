"""End-to-end `apply` against a stateful mock tenant (no network)."""

import json
from pathlib import Path

import pytest
import responses

from curation_sync import cli
from curation_sync.alation_client import COLUMN_PATH, JOB_PATH, TABLE_PATH
from tests.conftest import TOKEN

BASE = "https://lab.example.test"
VIEW = {"id": 11, "key": "1.VIEW_SCHEMA.vw_member_summary", "name": "vw_member_summary",
        "ds_id": 1, "table_type": "VIEW"}
TABLE = {"id": 22, "key": "2.TABLE_SCHEMA.t_member_summary", "name": "t_member_summary",
         "ds_id": 2, "table_type": "TABLE"}


class Tenant:
    """In-memory Alation: tables, columns, PATCH -> job -> applied on first poll."""

    def __init__(self, source: dict, target: dict, job_status="successful"):
        self.cols = {11: self._rows(VIEW, source), 22: self._rows(TABLE, target)}
        self.job_status = job_status
        self.jobs: dict[int, list[dict]] = {}
        self.patches: list[dict] = []
        responses.add_callback(responses.GET, BASE + TABLE_PATH, callback=self.tables)
        responses.add_callback(responses.GET, BASE + COLUMN_PATH, callback=self.columns)
        responses.add_callback(responses.PATCH, BASE + COLUMN_PATH, callback=self.patch)
        responses.add_callback(responses.GET, BASE + JOB_PATH, callback=self.job)

    @staticmethod
    def _rows(table, cols):
        return [{"id": f"{table['id']}-{n}", "key": f"{table['key']}.{n}", "name": n,
                 "description": d, "table_id": table["id"]} for n, d in cols.items()]

    def desc(self, table_id, name):
        return next(r["description"] for r in self.cols[table_id] if r["name"] == name)

    def tables(self, req):
        return 200, {}, json.dumps([VIEW] if req.params["name"] == VIEW["name"] else [TABLE])

    def columns(self, req):
        rows = self.cols[int(req.params["table_id"])]
        skip, limit = int(req.params["skip"]), int(req.params["limit"])
        return 200, {}, json.dumps(rows[skip: skip + limit])

    def patch(self, req):
        body = json.loads(req.body)
        self.patches.append({"ds_id": req.params["ds_id"], "body": body})
        job_id = 500 + len(self.patches)
        self.jobs[job_id] = body
        return 202, {}, json.dumps({"job_id": job_id})

    def job(self, req):
        job_id = int(req.params["id"])
        if self.job_status == "successful":
            for item in self.jobs.pop(job_id, []):
                for rows in self.cols.values():
                    for row in rows:
                        if row["key"] == item["key"]:
                            row["description"] = item["description"]
        return 200, {}, json.dumps({"status": self.job_status, "msg": "x"})


SOURCE = {"claim_id": "<p>Claim id</p>", "member_id": "<p>Member</p>", "status": None,
          "name": "<p>Full name</p>"}
TARGET = {"claim_id": None, "member_id": "old text", "status": None, "first_name": None}


@pytest.fixture
def no_tty(monkeypatch):
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: False)
    monkeypatch.setattr(cli, "_prompt", lambda text: pytest.fail("must not prompt"))


def run(project, *extra):
    return cli.main(["apply", "--env", "lab", *extra], environ={}, base_dir=project)


def log_text(project: Path) -> str:
    return (project / "logs" / "curation_sync.log").read_text()


@responses.activate
def test_dry_run_writes_nothing(project, no_tty, capsys):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "DRY RUN: would write 1 description(s)" in out and "claim_id" in out
    assert "Skipping 1 overwrite" in out
    assert tenant.patches == [] and not (project / "backups").exists()


@responses.activate
def test_apply_copies_fill_empty_only_and_verifies(project, no_tty, capsys):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project) == 0
    out = capsys.readouterr().out
    assert "Written: 1   Verified: 1   Failed: 0" in out
    assert tenant.patches == [{"ds_id": "2", "body": [
        {"key": "2.TABLE_SCHEMA.t_member_summary.claim_id", "description": "<p>Claim id</p>"}]}]
    assert tenant.desc(22, "member_id") == "old text"           # overwrite skipped
    assert tenant.desc(11, "claim_id") == "<p>Claim id</p>"     # source untouched
    backups = list((project / "backups").glob("*.json"))
    assert len(backups) == 1 and '"old text"' in backups[0].read_text()


@responses.activate
def test_rerun_is_idempotent(project, no_tty, capsys):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project) == 0
    capsys.readouterr()
    assert run(project) == 0
    assert "Nothing to write." in capsys.readouterr().out
    assert len(tenant.patches) == 1


@responses.activate
def test_overwrite_without_ack_non_tty_exits_4_and_writes_nothing(project, no_tty, capsys):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project, "--allow-overwrite") == 4
    assert tenant.patches == [] and not (project / "backups").exists()
    assert "overwrite not acknowledged" in capsys.readouterr().err
    lines = log_text(project).splitlines()
    assert [ln.split(" | ")[1] for ln in lines] == ["INFO", "WARNING", "INFO"]  # start, abort, end
    assert "exit=4" in lines[-1]


@responses.activate
def test_overwrite_with_wrong_count_exits_4(project, no_tty):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project, "--allow-overwrite", "--confirm", "OVERWRITE 2") == 4
    assert tenant.patches == []


@responses.activate
def test_overwrite_with_exact_confirm(project, no_tty, capsys):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project, "--allow-overwrite", "--confirm", "OVERWRITE 1") == 0
    out = capsys.readouterr().out
    assert "Written: 2   Verified: 2" in out and "Overwrite acknowledged" in out
    assert tenant.desc(22, "member_id") == "<p>Member</p>"
    assert "overwrite_ack=" in log_text(project)


@responses.activate
def test_interactive_prompt_exact_answer(project, monkeypatch, capsys):
    tenant = Tenant(SOURCE, TARGET)
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli, "_prompt", lambda text: "OVERWRITE 1")
    assert run(project, "--allow-overwrite") == 0
    assert "current target:" in capsys.readouterr().out
    assert len(tenant.patches) == 1 and len(tenant.patches[0]["body"]) == 2


@responses.activate
def test_interactive_prompt_wrong_answer(project, monkeypatch):
    tenant = Tenant(SOURCE, TARGET)
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli, "_prompt", lambda text: "overwrite 1")
    assert run(project, "--allow-overwrite") == 4
    assert tenant.patches == []


@responses.activate
def test_confirm_without_allow_overwrite_exits_4(project, no_tty):
    tenant = Tenant(SOURCE, TARGET)
    assert run(project, "--confirm", "OVERWRITE 1") == 4
    assert tenant.patches == []


@responses.activate
def test_failed_job_exits_3_and_points_to_backup(project, no_tty, capsys):
    Tenant(SOURCE, TARGET, job_status="failed")
    assert run(project) == 3
    captured = capsys.readouterr()
    assert "FAILED  2.TABLE_SCHEMA.t_member_summary.claim_id" in captured.out
    assert "backup of previous values" in captured.err and "backups" in captured.err


def test_include_table_description_not_implemented(project, no_tty):
    with responses.RequestsMock() as rsps:
        assert run(project, "--include-table-description") == 2
        assert len(rsps.calls) == 0


@responses.activate
def test_default_logging_apply_two_info_lines_no_secrets(project, no_tty, capsys):
    Tenant(SOURCE, TARGET)
    assert run(project) == 0
    lines = log_text(project).splitlines()
    assert len(lines) == 2 and "written=1 verified=1 failed=0" in lines[1]
    assert TOKEN not in log_text(project) + capsys.readouterr().out
