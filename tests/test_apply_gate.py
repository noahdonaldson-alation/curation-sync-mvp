"""Overwrite gate (SPEC §6), write-safety rules, and run_apply orchestration."""

import logging
from pathlib import Path

import pytest

from curation_sync.apply import (
    ApplyOptions,
    UnsafeWrite,
    batches,
    build_payload,
    overwrite_gate,
    run_apply,
    select_writes,
)
from curation_sync.compare import build_plan
from curation_sync.errors import AlationError, OverwriteNotAcknowledged
from curation_sync.models import Cls, ColumnRecord, ObjectInfo, PlanItem

SRC = ObjectInfo(id=1, key="9.S.VW_T", name="VW_T", schema="S", ds_id=9)
TGT = ObjectInfo(id=2, key="9.S.T_T", name="T_T", schema="S", ds_id=9)
LONG = "<p>" + "x" * 150 + " END-OF-LONG-TEXT</p>"


def s(name, desc):
    return ColumnRecord(name=name, key=f"{SRC.key}.{name}", description=desc)


def t(name, desc=None):
    return ColumnRecord(name=name, key=f"{TGT.key}.{name}", description=desc)


def make_plan(n_over=2, n_copy=2):
    src = [s(f"c{i}", f"copy {i}") for i in range(n_copy)]
    tgt = [t(f"c{i}") for i in range(n_copy)]
    src += [s(f"o{i}", LONG) for i in range(n_over)]
    tgt += [t(f"o{i}", "old text") for i in range(n_over)]
    src += [s("empty", None), s("gone", "x")]
    tgt += [t("empty", "keep"), t("extra", "keep")]
    return build_plan(src, tgt)


class Never:
    """A prompt that fails the test if a person would be asked."""

    def __call__(self, text):
        raise AssertionError("prompt must not be shown")


def answer(value):
    return lambda text: value


def gate(plan, allow=True, confirm=None, tty=True, prompt=None, out=None):
    return overwrite_gate(plan, allow, confirm, tty, prompt or Never(), out or (lambda _: None))


# -- gate: allowed paths ---------------------------------------------------------------

def test_no_allow_overwrite_means_no_gate_and_overwrites_skipped():
    plan = make_plan()
    assert gate(plan, allow=False) is None
    assert {i.cls for i in select_writes(plan, None)} == {Cls.COPY}


def test_tty_exact_answer_acknowledges_fresh_count():
    ack = gate(make_plan(n_over=2), prompt=answer("OVERWRITE 2"))
    assert ack is not None and ack.count == 2 and ack.user
    assert {i.cls for i in select_writes(make_plan(), ack)} == {Cls.COPY, Cls.OVERWRITE}


def test_non_tty_with_matching_confirm():
    assert gate(make_plan(n_over=1), confirm="OVERWRITE 1", tty=False).count == 1


def test_confirm_on_tty_skips_prompt():
    assert gate(make_plan(n_over=1), confirm="OVERWRITE 1", tty=True).count == 1


def test_allow_overwrite_with_nothing_to_overwrite_needs_no_prompt():
    assert gate(make_plan(n_over=0), prompt=Never()) is None


# -- gate: every bypass we could think of ------------------------------------------------

@pytest.mark.parametrize("typed", [
    "OVERWRITE 3",       # wrong (stale/larger) count
    "OVERWRITE 1",       # wrong (smaller) count
    "overwrite 2",       # wrong case
    "Overwrite 2",
    "OVERWRITE 2 ",      # trailing space
    " OVERWRITE 2",      # leading space
    "OVERWRITE  2",      # double space
    "OVERWRITE 02",      # zero-padded
    "OVERWRITE 2.0",
    "OVERWRITE",         # no count
    "2",
    "",                  # just Enter
    "y",
    "yes",
    "OVERWRITE 2\n",
    "OVERWRITE\t2",
])
def test_anything_but_the_exact_string_aborts(typed):
    with pytest.raises(OverwriteNotAcknowledged):
        gate(make_plan(n_over=2), prompt=answer(typed))


@pytest.mark.parametrize("exc", [EOFError, KeyboardInterrupt])
def test_eof_or_ctrl_c_at_prompt_aborts(exc):
    def prompt(text):
        raise exc()
    with pytest.raises(OverwriteNotAcknowledged):
        gate(make_plan(), prompt=prompt)


def test_non_tty_without_confirm_aborts():
    with pytest.raises(OverwriteNotAcknowledged, match="no TTY"):
        gate(make_plan(), tty=False)


def test_stale_confirm_from_earlier_count_aborts():
    # Approved when there were 3 overwrites; the fresh plan has 2.
    with pytest.raises(OverwriteNotAcknowledged, match="OVERWRITE 2"):
        gate(make_plan(n_over=2), confirm="OVERWRITE 3", tty=False)


def test_stale_confirm_aborts_even_when_no_overwrites_remain():
    with pytest.raises(OverwriteNotAcknowledged):
        gate(make_plan(n_over=0), confirm="OVERWRITE 3", tty=False)


def test_confirm_without_allow_overwrite_is_refused():
    with pytest.raises(OverwriteNotAcknowledged, match="requires --allow-overwrite"):
        gate(make_plan(), allow=False, confirm="OVERWRITE 2")


def test_bad_confirm_on_tty_does_not_fall_back_to_prompt():
    with pytest.raises(OverwriteNotAcknowledged):
        gate(make_plan(n_over=2), confirm="OVERWRITE 9", tty=True, prompt=answer("OVERWRITE 2"))


def test_gate_shows_full_untruncated_old_and_new_text():
    shown = []
    gate(make_plan(n_over=1), prompt=answer("OVERWRITE 1"), out=shown.append)
    text = "\n".join(shown)
    assert "END-OF-LONG-TEXT" in text and "old text" in text
    assert f"{TGT.key}.o0" in text


def test_prompt_names_the_exact_string():
    seen = []
    with pytest.raises(OverwriteNotAcknowledged):
        gate(make_plan(n_over=2), prompt=lambda text: seen.append(text) or "no")
    assert "Type OVERWRITE 2 to overwrite 2" in seen[0]


def test_abort_logs_one_warning(caplog):
    with caplog.at_level(logging.INFO, logger="curation_sync"), \
            pytest.raises(OverwriteNotAcknowledged):
        gate(make_plan(), prompt=answer("nope"))
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_ack_logged_at_info_with_user(caplog):
    with caplog.at_level(logging.INFO, logger="curation_sync"):
        ack = gate(make_plan(n_over=1), prompt=answer("OVERWRITE 1"))
    assert ack.user in caplog.text and "1 column" in caplog.text


# -- payload safety ------------------------------------------------------------------------

@pytest.mark.parametrize("cls", [Cls.SOURCE_EMPTY, Cls.NO_TARGET, Cls.TARGET_ONLY,
                                 Cls.AMBIGUOUS, Cls.IDENTICAL])
def test_payload_refuses_non_writable_classes(cls):
    item = PlanItem(cls, s("a", "x"), t("a"))
    with pytest.raises(UnsafeWrite):
        build_payload([item], SRC, TGT)


@pytest.mark.parametrize("desc", [None, "", "   ", "\n\t"])
def test_payload_never_writes_empty(desc):
    with pytest.raises(UnsafeWrite, match="empty"):
        build_payload([PlanItem(Cls.COPY, s("a", desc), t("a"))], SRC, TGT)


def test_payload_never_writes_to_source_view():
    forged = PlanItem(Cls.COPY, s("a", "x"), ColumnRecord("a", f"{SRC.key}.a"))
    with pytest.raises(UnsafeWrite):
        build_payload([forged], SRC, TGT)


def test_payload_never_writes_outside_target_object():
    forged = PlanItem(Cls.COPY, s("a", "x"), ColumnRecord("a", "9.S.OTHER_TABLE.a"))
    with pytest.raises(UnsafeWrite):
        build_payload([forged], SRC, TGT)


def test_payload_text_is_verbatim():
    text = "  <p>a &amp; b</p>\r\n<ul><li>é 🚀</li></ul>  "
    assert build_payload([PlanItem(Cls.COPY, s("a", text), t("a"))], SRC, TGT) == [
        {"key": f"{TGT.key}.a", "description": text}]


def test_batches():
    rows = [{"key": str(i), "description": "d"} for i in range(5)]
    assert [len(b) for b in batches(rows, 2)] == [2, 2, 1]


# -- run_apply with a fake client ------------------------------------------------------------

class FakeClient:
    def __init__(self, target_cols, backup_dir: Path, job_status="successful",
                 fail_batch=None, mutate=None):
        self.cols = {c.key: c for c in target_cols}
        self.backup_dir = backup_dir
        self.job_status = job_status
        self.fail_batch = fail_batch
        self.mutate = mutate or (lambda text: text)
        self.patches: list[list[dict]] = []
        self.backup_existed_at_first_patch = None

    def patch_column_descriptions(self, ds_id, items):
        if self.backup_existed_at_first_patch is None:
            self.backup_existed_at_first_patch = any(self.backup_dir.glob("*.json"))
        self.patches.append(items)
        n = len(self.patches)
        if self.fail_batch == n:
            raise AlationError("PATCH -> HTTP 500")
        if self.job_status != "failed":
            for row in items:
                old = self.cols[row["key"]]
                self.cols[row["key"]] = ColumnRecord(old.name, old.key,
                                                     self.mutate(row["description"]), old.id)
        return 100 + n

    def wait_for_job(self, job_id, timeout, poll):
        return {"status": self.job_status, "msg": "boom" if self.job_status == "failed" else ""}

    def list_columns(self, obj):
        return list(self.cols.values())


def opts(tmp_path, **kw):
    base = dict(allow_overwrite=False, dry_run=False, confirm=None, batch_size=200,
                backup_dir=tmp_path / "backups", job_timeout_seconds=5, job_poll_seconds=0)
    return ApplyOptions(**{**base, **kw})


def run(plan, client, o, tty=False, prompt=None):
    tgt_cols = list(client.cols.values())
    return run_apply(client, plan, SRC, TGT, tgt_cols, o, "run1", {"env": "lab"},
                     out=lambda _: None, prompt=prompt or Never(), is_tty=tty)


def fixture_plan_and_client(tmp_path, n_over=1, n_copy=3, **client_kw):
    plan = make_plan(n_over=n_over, n_copy=n_copy)
    tgt = [i.target for i in plan.items if i.target]
    return plan, FakeClient(tgt, tmp_path / "backups", **client_kw)


def test_dry_run_writes_nothing_not_even_backup(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path)
    result = run(plan, client, opts(tmp_path, dry_run=True))
    assert client.patches == [] and not (tmp_path / "backups").exists()
    assert len(result.planned) == 3 and result.written == []


def test_dry_run_still_enforces_the_gate(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path)
    with pytest.raises(OverwriteNotAcknowledged):
        run(plan, client, opts(tmp_path, dry_run=True, allow_overwrite=True))  # no TTY/confirm
    assert client.patches == []


def test_copy_only_by_default_backup_first_then_verify(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path)
    result = run(plan, client, opts(tmp_path))
    sent = [row["key"] for batch in client.patches for row in batch]
    assert sent == [f"{TGT.key}.c{i}" for i in range(3)]          # no OVERWRITE, no others
    assert client.backup_existed_at_first_patch is True
    assert sorted(result.written) == sorted(result.verified) == sorted(sent)
    assert result.failed == {} and result.backup_path.is_file()


def test_backup_holds_previous_target_values(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path)
    result = run(plan, client, opts(tmp_path))
    text = result.backup_path.read_text()
    assert result.backup_path.name == "run1_S.T_T.json"
    assert '"old text"' in text and '"keep"' in text and '"env": "lab"' in text


def test_acknowledged_overwrite_is_written(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path, n_over=1)
    result = run(plan, client, opts(tmp_path, allow_overwrite=True, confirm="OVERWRITE 1"))
    assert f"{TGT.key}.o0" in result.verified and result.ack.count == 1


def test_batching(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path, n_copy=5, n_over=0)
    run(plan, client, opts(tmp_path, batch_size=2))
    assert [len(b) for b in client.patches] == [2, 2, 1]


def test_failed_batch_is_recorded_and_later_batches_continue(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path, n_copy=5, n_over=0, fail_batch=2)
    result = run(plan, client, opts(tmp_path, batch_size=2))
    assert len(client.patches) == 3
    assert len(result.failed) == 2 and len(result.verified) == 3


def test_failed_job_marks_keys_failed(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path, job_status="failed")
    result = run(plan, client, opts(tmp_path))
    assert len(result.failed) == 3 and result.verified == []
    assert all("job" in reason for reason in result.failed.values())


def test_verify_catches_server_side_changes(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path, mutate=lambda text: f"<p>{text}</p>")
    result = run(plan, client, opts(tmp_path))
    assert result.verified == [] and len(result.failed) == 3
    assert all("differs" in reason for reason in result.failed.values())


def test_nothing_to_write_creates_no_backup(tmp_path):
    plan, client = fixture_plan_and_client(tmp_path, n_copy=0, n_over=1)
    result = run(plan, client, opts(tmp_path))
    assert result.planned == [] and client.patches == []
    assert not (tmp_path / "backups").exists()
