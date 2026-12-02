from curation_sync.compare import build_plan, descriptions_equal, is_empty
from curation_sync.models import Cls, ColumnRecord


def col(name: str, desc: str | None = None, prefix: str = "1.S.T") -> ColumnRecord:
    return ColumnRecord(name=name, key=f"{prefix}.{name}", description=desc)


def src(name, desc=None):
    return col(name, desc, "1.VIEW_SCHEMA.v")


def tgt(name, desc=None):
    return col(name, desc, "2.TABLE_SCHEMA.t")


def classes(plan):
    return {(item.cls, item.name) for item in plan.items}


def test_copy_when_target_empty():
    plan = build_plan([src("a", "hello")], [tgt("a", None)])
    assert classes(plan) == {(Cls.COPY, "a")}


def test_copy_when_target_empty_string():
    plan = build_plan([src("a", "hello")], [tgt("a", "")])
    assert plan.items[0].cls is Cls.COPY


def test_identical():
    plan = build_plan([src("a", "same")], [tgt("a", "same")])
    assert plan.items[0].cls is Cls.IDENTICAL


def test_identical_after_crlf_normalization():
    plan = build_plan([src("a", "line1\r\nline2")], [tgt("a", "line1\nline2")])
    assert plan.items[0].cls is Cls.IDENTICAL


def test_trailing_whitespace_is_a_difference():
    # Only line endings are normalized; anything else counts as different text.
    plan = build_plan([src("a", "text ")], [tgt("a", "text")])
    assert plan.items[0].cls is Cls.OVERWRITE


def test_overwrite_when_different():
    plan = build_plan([src("a", "new")], [tgt("a", "old")])
    item = plan.items[0]
    assert item.cls is Cls.OVERWRITE
    assert item.source.description == "new" and item.target.description == "old"


def test_source_empty():
    plan = build_plan([src("a", None)], [tgt("a", "old")])
    assert plan.items[0].cls is Cls.SOURCE_EMPTY


def test_whitespace_only_source_is_empty():
    plan = build_plan([src("a", "  \n\t")], [tgt("a", None)])
    assert plan.items[0].cls is Cls.SOURCE_EMPTY


def test_whitespace_only_target_is_empty():
    plan = build_plan([src("a", "text")], [tgt("a", "   ")])
    assert plan.items[0].cls is Cls.COPY


def test_no_target_and_target_only():
    plan = build_plan([src("a", "x")], [tgt("b", None)])
    assert classes(plan) == {(Cls.NO_TARGET, "a"), (Cls.TARGET_ONLY, "b")}


def test_case_insensitive_match():
    plan = build_plan([src("Member_ID", "x")], [tgt("MEMBER_ID", None)])
    assert classes(plan) == {(Cls.COPY, "Member_ID")}
    assert plan.items[0].target.key == "2.TABLE_SCHEMA.t.MEMBER_ID"


def test_ambiguous_target_collision():
    plan = build_plan([src("id", "x")], [tgt("ID"), tgt("id")])
    assert [i.cls for i in plan.items] == [Cls.AMBIGUOUS]  # both targets claimed, not TARGET_ONLY


def test_ambiguous_source_collision():
    plan = build_plan([src("ID", "x"), src("id", "y")], [tgt("id")])
    assert [i.cls for i in plan.items] == [Cls.AMBIGUOUS, Cls.AMBIGUOUS]


def test_override_maps_renamed_column():
    plan = build_plan([src("mbr_id", "x")], [tgt("member_id")], overrides={"mbr_id": "member_id"})
    assert classes(plan) == {(Cls.COPY, "mbr_id")}


def test_override_is_case_insensitive():
    plan = build_plan([src("MBR_ID", "x")], [tgt("Member_Id")], overrides={"mbr_id": "MEMBER_ID"})
    assert plan.items[0].cls is Cls.COPY


def test_override_target_missing():
    plan = build_plan([src("mbr_id", "x")], [tgt("other")], overrides={"mbr_id": "member_id"})
    assert classes(plan) == {(Cls.NO_TARGET, "mbr_id"), (Cls.TARGET_ONLY, "other")}
    assert "override target" in plan.of(Cls.NO_TARGET)[0].reason


def test_override_source_missing_warns():
    plan = build_plan([src("a", "x")], [tgt("a")], overrides={"ghost": "a"})
    assert plan.warnings and "ghost" in plan.warnings[0]


def test_two_sources_claiming_one_target_are_ambiguous():
    plan = build_plan(
        [src("member_id", "x"), src("mbr_id", "y")],
        [tgt("member_id")],
        overrides={"mbr_id": "member_id"},
    )
    assert [i.cls for i in plan.items] == [Cls.AMBIGUOUS, Cls.AMBIGUOUS]


def test_no_target_beats_source_empty():
    plan = build_plan([src("a", None)], [])
    assert plan.items[0].cls is Cls.NO_TARGET


def test_counts_and_problem_order():
    plan = build_plan(
        [src("c", "x"), src("i", "s"), src("o", "new"), src("e", None), src("n", "x")],
        [tgt("c"), tgt("i", "s"), tgt("o", "old"), tgt("e"), tgt("only")],
    )
    counts = plan.counts()
    assert counts[Cls.COPY] == 1 and counts[Cls.IDENTICAL] == 1 and counts[Cls.OVERWRITE] == 1
    assert plan.matched == 4
    assert [p.cls for p in plan.problems()] == [
        Cls.OVERWRITE, Cls.SOURCE_EMPTY, Cls.NO_TARGET, Cls.TARGET_ONLY,
    ]
    assert (plan.source_count, plan.target_count) == (5, 5)


def test_description_text_is_never_modified():
    text = "  Leading space\r\nand <b>html</b>  "
    plan = build_plan([src("a", text)], [tgt("a")])
    assert plan.items[0].source.description == text


def test_helpers():
    assert is_empty(None) and is_empty("") and is_empty(" \n")
    assert not is_empty("x")
    assert descriptions_equal("a\r\nb\rc", "a\nb\nc")


# --- reviewer note: formatting-only differences ----------------------------------

PASTED = ("<div><div id=\"isPasted\" style='margin: 0px; font-family: Inter;'>"
          "<p>Member&nbsp;identifier &amp; key.</p></div></div>")


def test_formatting_only_difference_is_still_overwrite_with_note():
    plan = build_plan([src("a", "<p>Member identifier &amp; key.</p>")], [tgt("a", PASTED)])
    item = plan.items[0]
    assert item.cls is Cls.OVERWRITE  # never auto-resolved: exact copy only
    assert item.reason == "same visible text, HTML/formatting differs"


def test_real_text_difference_keeps_default_reason():
    plan = build_plan([src("a", "<p>Member identifier.</p>")],
                      [tgt("a", "<div><p>Member identifier. THIS IS OLD TEXT</p></div>")])
    assert plan.items[0].reason == "target has a different description"


def test_block_boundaries_count_as_whitespace():
    plan = build_plan([src("a", "<p>a</p><p>b</p>")], [tgt("a", "a b")])
    assert plan.items[0].reason == "same visible text, HTML/formatting differs"


def test_note_does_not_change_written_text():
    source_text = "<p>Member identifier &amp; key.</p>"
    plan = build_plan([src("a", source_text)], [tgt("a", PASTED)])
    assert plan.items[0].source.description == source_text


def test_visible_text():
    from curation_sync.compare import visible_text
    assert visible_text("<p>x&nbsp;&lt;y&gt;</p>\n<br/> z ") == "x <y> z"
