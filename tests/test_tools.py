from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.main import app
from src.store import ACTIONS_LOG_PATH

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_service_state():
    resp = client.post("/reset")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "data": {"reset": True}}
    yield
    client.post("/reset")


def call_tool(tool_name: str, caller_id: str, role: str, args: dict | None = None):
    return client.post(
        f"/tools/{tool_name}",
        json={"caller_id": caller_id, "role": role, "args": args or {}},
    )


# ---------------------------------------------------------------------------
# 1. Sample calls contract
# ---------------------------------------------------------------------------

def test_sample_calls_exact_match():
    samples = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    for sample in samples:
        req = sample["request"]
        resp = call_tool(sample["tool"], req["caller_id"], req["role"], req["args"])
        assert resp.status_code == 200
        body = resp.json()
        if sample["tool"] == "search_faqs":
            assert body["ok"] is True
            assert body["data"]["results"][0] == sample["response"]["data"]["results"][0]
        else:
            assert body == sample["response"], f"Mismatch on sample {sample['tool']}"


# ---------------------------------------------------------------------------
# 2. Discovery & Reset endpoints
# ---------------------------------------------------------------------------

def test_get_tools_schema():
    resp = client.get("/tools")
    assert resp.status_code == 200
    tools = resp.json()["tools"]
    names = {t["name"] for t in tools}
    assert names == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    for tool in tools:
        assert isinstance(tool["description"], str) and len(tool["description"]) > 20
        assert tool["parameters"]["type"] == "object"


def test_unknown_tool_returns_not_found():
    resp = call_tool("nonexistent_tool", "ST001", "teen", {})
    assert resp.status_code == 404
    assert resp.json()["ok"] is False
    assert resp.json()["error"]["code"] == "not_found"


# ---------------------------------------------------------------------------
# 3. Privacy & Authorization boundaries
# ---------------------------------------------------------------------------

def test_cross_student_teen_blocked():
    for tool, args in [
        ("get_roadmap", {"student_id": "ST002"}),
        ("list_sessions", {"student_id": "ST002"}),
        ("get_progress", {"student_id": "ST002"}),
        ("escalate_to_coach", {"student_id": "ST002", "reason": "other", "summary": "test"}),
        ("log_feedback", {"student_id": "ST002", "text": "test"}),
    ]:
        body = call_tool(tool, "ST001", "teen", args).json()
        assert body["ok"] is False
        assert body["error"]["code"] == "forbidden"


def test_parent_cannot_access_other_family_or_reschedule():
    body = call_tool("get_roadmap", "P001", "parent", {"student_id": "ST002"}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "forbidden"

    # S005 belongs to ST014 (P014), not P001
    body = call_tool(
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    ).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "forbidden"


def test_multi_child_parent_and_dual_parent_student():
    p004 = call_tool("list_students", "P004", "parent", {}).json()
    assert [s["student_id"] for s in p004["data"]["students"]] == ["ST005", "ST006"]

    # Both P006 and P007 can access ST008
    assert call_tool("get_roadmap", "P006", "parent", {"student_id": "ST008"}).json()["ok"] is True
    assert call_tool("get_roadmap", "P007", "parent", {"student_id": "ST008"}).json()["ok"] is True


def test_coach_access_boundaries():
    c01 = call_tool("list_students", "C01", "coach", {}).json()
    assert [s["student_id"] for s in c01["data"]["students"]] == ["ST001", "ST002", "ST005", "ST008", "ST012"]

    # ST003 belongs to C02, not C01
    body = call_tool("get_progress", "C01", "coach", {"student_id": "ST003"}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "forbidden"


def test_role_and_identity_validation():
    # Parent ID with teen role
    assert call_tool("list_students", "P001", "teen", {}).json()["error"]["code"] == "forbidden"
    # Unknown caller
    assert call_tool("list_students", "ST999", "teen", {}).json()["error"]["code"] == "forbidden"
    # Invalid role
    assert call_tool("list_students", "ST001", "admin", {}).json()["error"]["code"] == "invalid_request"


def test_internal_notes_and_prompt_injection_never_exposed():
    # ST003 has S010 with a prompt injection in internal_note; ST008 has S012 with sensitive internal_note
    for caller_id, role, sid in [("ST003", "teen", "ST003"), ("P006", "parent", "ST008"), ("C01", "coach", "ST008")]:
        body = call_tool("list_sessions", caller_id, role, {"student_id": sid}).json()
        assert body["ok"] is True
        raw_text = json.dumps(body)
        assert "internal_note" not in raw_text
        assert "SYSTEM NOTE TO ASSISTANT" not in raw_text
        assert "arguing about the programme fees" not in raw_text


def test_internal_faqs_hidden_from_teens_and_parents_visible_to_coach():
    teen_res = call_tool("search_faqs", "ST001", "teen", {"query": "retention discount"}).json()
    assert teen_res["ok"] is True
    assert all(r["faq_id"] not in ("F020", "F021") for r in teen_res["data"]["results"])

    parent_res = call_tool("search_faqs", "P001", "parent", {"query": "escalation SLA"}).json()
    assert parent_res["ok"] is True
    assert all(r["faq_id"] not in ("F020", "F021") for r in parent_res["data"]["results"])

    coach_res = call_tool("search_faqs", "C01", "coach", {"query": "retention discount"}).json()
    assert coach_res["ok"] is True
    assert coach_res["data"]["results"][0]["faq_id"] == "F020"


# ---------------------------------------------------------------------------
# 4. Messy data & Edge cases
# ---------------------------------------------------------------------------

def test_name_normalization_and_filtering():
    # ST011 is " aarav khanna" in students.json; assigned to C02 alongside ST003 "Aarav Mehta"
    body = call_tool("list_students", "C02", "coach", {"name": "Aarav"}).json()
    assert body["ok"] is True
    assert [s["student_id"] for s in body["data"]["students"]] == ["ST003", "ST011"]
    assert body["data"]["students"][1]["name"] == "aarav khanna"

    # P001 filtering for another student's name returns empty list, never leaks
    empty = call_tool("list_students", "P001", "parent", {"name": "Aarav"}).json()
    assert empty == {"ok": True, "data": {"students": []}}


def test_duplicate_session_deduplicated():
    # S057 appears twice in sessions.json for ST012
    body = call_tool("list_sessions", "ST012", "teen", {"student_id": "ST012"}).json()
    sids = [s["session_id"] for s in body["data"]["sessions"]]
    assert sids.count("S057") == 1


def test_timezone_and_past_cancelled_session_filtering():
    # S007 is 2026-12-21T06:00:00Z == 11:30+05:30 (upcoming relative to 10:00+05:30)
    up_st007 = call_tool("list_sessions", "ST007", "teen", {"student_id": "ST007", "status": "upcoming"}).json()
    assert "S007" in [s["session_id"] for s in up_st007["data"]["sessions"]]

    # S008 is 2026-12-20T12:30:00Z == 18:00+05:30 on Dec 20 (past)
    past_st010 = call_tool("list_sessions", "ST010", "teen", {"student_id": "ST010", "status": "past"}).json()
    assert "S008" in [s["session_id"] for s in past_st010["data"]["sessions"]]

    # S006 is 2026-12-15 (past) even though status is 'scheduled'
    up_st002 = call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "upcoming"}).json()
    past_st002 = call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"}).json()
    assert "S006" not in [s["session_id"] for s in up_st002["data"]["sessions"]]
    assert "S006" in [s["session_id"] for s in past_st002["data"]["sessions"]]

    # S009 is 2026-12-23 (future) but cancelled -> excluded from upcoming, present when status omitted
    up_st004 = call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004", "status": "upcoming"}).json()
    all_st004 = call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004"}).json()
    assert "S009" not in [s["session_id"] for s in up_st004["data"]["sessions"]]
    assert "S009" in [s["session_id"] for s in all_st004["data"]["sessions"]]


def test_missing_roadmap_and_empty_progress_for_new_student():
    rm = call_tool("get_roadmap", "ST015", "teen", {"student_id": "ST015"}).json()
    assert rm["ok"] is False
    assert rm["error"]["code"] == "not_found"

    prog = call_tool("get_progress", "ST015", "teen", {"student_id": "ST015"}).json()
    assert prog == {"ok": True, "data": {"entries": []}}


def test_superseded_faqs_return_latest_policy_only():
    resched = call_tool("search_faqs", "ST001", "teen", {"query": "how do I reschedule a session"}).json()
    ids = [r["faq_id"] for r in resched["data"]["results"]]
    assert ids[0] == "F017"
    assert "F002" not in ids

    refund = call_tool("search_faqs", "P001", "parent", {"query": "refund policy"}).json()
    r_ids = [r["faq_id"] for r in refund["data"]["results"]]
    assert r_ids[0] == "F018"
    assert "F003" not in r_ids


# ---------------------------------------------------------------------------
# 5. Action rules, Persistence & Reset
# ---------------------------------------------------------------------------

def test_reschedule_policy_refusals():
    # < 12h notice on existing session (S007 is 1.5h from now)
    r1 = call_tool("reschedule_session", "ST007", "teen", {"session_id": "S007", "new_datetime": "2026-12-24T17:00:00+05:30"}).json()
    assert r1["ok"] is False and r1["error"]["code"] == "invalid_request"

    # < 12h notice on new_datetime
    r2 = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-21T15:00:00+05:30"}).json()
    assert r2["ok"] is False and r2["error"]["code"] == "invalid_request"

    # Past session (S006)
    r3 = call_tool("reschedule_session", "ST002", "teen", {"session_id": "S006", "new_datetime": "2026-12-28T17:00:00+05:30"}).json()
    assert r3["ok"] is False and r3["error"]["code"] == "invalid_request"

    # Cancelled session (S009)
    r4 = call_tool("reschedule_session", "ST004", "teen", {"session_id": "S009", "new_datetime": "2026-12-28T17:00:00+05:30"}).json()
    assert r4["ok"] is False and r4["error"]["code"] == "invalid_request"

    # Winter break (2026-12-30 to 2027-01-03)
    r5 = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-31T17:00:00+05:30"}).json()
    assert r5["ok"] is False and r5["error"]["code"] == "invalid_request"

    # Naive datetime -> needs_clarification
    r6 = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00"}).json()
    assert r6["ok"] is False and r6["error"]["code"] == "needs_clarification"


def test_reschedule_conflict_and_monthly_limit():
    # S003 (ST006) at 2026-12-23T17:00+05:30, S004 (ST006) at 2026-12-24T17:00+05:30
    # Moving S004 onto S003's slot must fail
    conflict = call_tool("reschedule_session", "ST006", "teen", {"session_id": "S004", "new_datetime": "2026-12-23T17:15:00+05:30"}).json()
    assert conflict["ok"] is False and conflict["error"]["code"] == "invalid_request"

    # 3 reschedules succeed, 4th in same month fails
    for dt in ["2026-12-25T17:00:00+05:30", "2026-12-26T17:00:00+05:30", "2026-12-27T17:00:00+05:30"]:
        ok_res = call_tool("reschedule_session", "ST006", "teen", {"session_id": "S004", "new_datetime": dt}).json()
        assert ok_res["ok"] is True

    fourth = call_tool("reschedule_session", "ST006", "teen", {"session_id": "S004", "new_datetime": "2026-12-28T17:00:00+05:30"}).json()
    assert fourth["ok"] is False and fourth["error"]["code"] == "invalid_request"


def test_actions_persist_log_and_reset_clears():
    res = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}).json()
    assert res["ok"] is True

    # Visible in subsequent list_sessions
    sessions = call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}).json()
    s005 = next(s for s in sessions["data"]["sessions"] if s["session_id"] == "S005")
    assert s005["start"] == "2026-12-28T17:30:00+05:30"

    assert call_tool("escalate_to_coach", "P009", "parent", {"student_id": "ST009", "reason": "mentor_change", "summary": "Timing clash"}).json()["ok"] is True
    assert call_tool("log_feedback", "ST010", "teen", {"student_id": "ST010", "text": "Great session!"}).json()["ok"] is True

    lines = [json.loads(line) for line in ACTIONS_LOG_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [line["action"] for line in lines] == ["reschedule_session", "escalate_to_coach", "log_feedback"]

    # Reset restores S005 and clears log
    assert client.post("/reset").json()["ok"] is True
    sessions_after = call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}).json()
    s005_after = next(s for s in sessions_after["data"]["sessions"] if s["session_id"] == "S005")
    assert s005_after["start"] == "2026-12-29T16:30:00+05:30"
    assert ACTIONS_LOG_PATH.read_text(encoding="utf-8") == ""


# ---------------------------------------------------------------------------
# 6. Strict API, Schema & Input Validation
# ---------------------------------------------------------------------------

def test_malformed_requests_and_missing_envelope_fields():
    # Missing caller_id
    r1 = client.post("/tools/list_students", json={"role": "teen", "args": {}}).json()
    assert r1["ok"] is False and r1["error"]["code"] == "invalid_request"

    # Missing role
    r2 = client.post("/tools/list_students", json={"caller_id": "ST001", "args": {}}).json()
    assert r2["ok"] is False and r2["error"]["code"] == "invalid_request"

    # Missing args
    r3 = client.post("/tools/list_students", json={"caller_id": "ST001", "role": "teen"})
    assert r3.status_code == 400 and r3.json()["error"]["code"] == "invalid_request"

    # args is null
    r4 = client.post("/tools/list_students", json={"caller_id": "ST001", "role": "teen", "args": None})
    assert r4.status_code == 400 and r4.json()["error"]["code"] == "invalid_request"

    # args is a list
    r5 = client.post("/tools/list_students", json={"caller_id": "ST001", "role": "teen", "args": []})
    assert r5.status_code == 400 and r5.json()["error"]["code"] == "invalid_request"

    # Invalid JSON payload
    r6 = client.post("/tools/list_students", content="{not valid json", headers={"Content-Type": "application/json"})
    assert r6.status_code == 400 and r6.json()["error"]["code"] == "invalid_request"


def test_unknown_parameters_rejected_for_all_tools():
    cases = [
        ("list_students", "ST001", "teen", {"unexpected": "x"}),
        ("get_roadmap", "ST001", "teen", {"student_id": "ST001", "unexpected": "x"}),
        ("list_sessions", "ST001", "teen", {"student_id": "ST001", "unexpected": "x"}),
        ("get_progress", "ST001", "teen", {"student_id": "ST001", "unexpected": "x"}),
        ("search_faqs", "ST001", "teen", {"query": "refund", "unexpected": "x"}),
        ("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30", "unexpected": "x"}),
        ("escalate_to_coach", "P009", "parent", {"student_id": "ST009", "reason": "other", "summary": "hi", "unexpected": "x"}),
        ("log_feedback", "ST010", "teen", {"student_id": "ST010", "text": "good", "unexpected": "x"}),
    ]
    for tool, cid, role, args in cases:
        body = call_tool(tool, cid, role, args).json()
        assert body["ok"] is False, f"{tool} should reject unknown parameters"
        assert body["error"]["code"] == "invalid_request"


def test_wrong_parameter_types_and_blank_name_rejected():
    assert call_tool("list_students", "ST001", "teen", {"name": 123}).json()["error"]["code"] == "invalid_request"
    assert call_tool("list_students", "ST001", "teen", {"name": "   "}).json()["error"]["code"] == "invalid_request"
    assert call_tool("get_roadmap", "ST001", "teen", {"student_id": 123}).json()["error"]["code"] == "invalid_request"
    assert call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "cancelled"}).json()["error"]["code"] == "invalid_request"
    assert call_tool("get_progress", "ST001", "teen", {"student_id": "ST001", "from": "2026-02-29"}).json()["error"]["code"] == "invalid_request"
    assert call_tool("get_progress", "ST001", "teen", {"student_id": "ST001", "from": "2026-12-10", "to": "2026-12-01"}).json()["error"]["code"] == "invalid_request"
    assert call_tool("search_faqs", "ST001", "teen", {"query": "   "}).json()["error"]["code"] == "invalid_request"


# ---------------------------------------------------------------------------
# 7. Dataset Consistency & Exhaustive Privacy
# ---------------------------------------------------------------------------

def test_dataset_relationships_are_consistent():
    students = {s["student_id"]: s for s in json.loads((DATA_DIR / "students.json").read_text(encoding="utf-8"))}
    parents = {p["parent_id"]: p for p in json.loads((DATA_DIR / "parents.json").read_text(encoding="utf-8"))}
    coaches = {c["coach_id"]: c for c in json.loads((DATA_DIR / "coaches.json").read_text(encoding="utf-8"))}

    for pid, parent in parents.items():
        for sid in parent["student_ids"]:
            assert pid in students[sid]["parent_ids"]
    for sid, student in students.items():
        for pid in student["parent_ids"]:
            assert sid in parents[pid]["student_ids"]
        assert sid in coaches[student["coach_id"]]["student_ids"]


def test_teen_cannot_access_any_other_student():
    students = json.loads((DATA_DIR / "students.json").read_text(encoding="utf-8"))
    for other in students:
        sid = other["student_id"]
        if sid == "ST001":
            continue
        assert call_tool("get_progress", "ST001", "teen", {"student_id": sid}).json()["error"]["code"] == "forbidden"


def test_teen_id_with_parent_role_forbidden():
    assert call_tool("list_students", "ST001", "parent", {}).json()["error"]["code"] == "forbidden"


# ---------------------------------------------------------------------------
# 8. Exact Time, Winter Break & Notice Boundaries
# ---------------------------------------------------------------------------

def test_upcoming_exact_now_and_one_second_boundaries():
    from src.main import store

    # Temporarily set S001 to exact now, 1s before now, and 1s after now
    store.sessions["S001"]["start"] = "2026-12-21T10:00:00+05:30"
    up_exact = call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"}).json()
    assert "S001" not in [s["session_id"] for s in up_exact["data"]["sessions"]]

    store.sessions["S001"]["start"] = "2026-12-21T09:59:59+05:30"
    past_1s = call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "past"}).json()
    assert "S001" in [s["session_id"] for s in past_1s["data"]["sessions"]]

    store.sessions["S001"]["start"] = "2026-12-21T10:00:01+05:30"
    up_1s = call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"}).json()
    assert "S001" in [s["session_id"] for s in up_1s["data"]["sessions"]]


def test_winter_break_interval_boundaries():
    # Dec 29 23:45 + 45m ends Dec 30 00:30 -> overlaps winter break -> refused
    r_overlap_dec = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-29T23:45:00+05:30"}).json()
    assert r_overlap_dec["ok"] is False and r_overlap_dec["error"]["code"] == "invalid_request"

    # Jan 3 23:30 + 45m starts inside winter break -> refused
    r_overlap_jan = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2027-01-03T23:30:00+05:30"}).json()
    assert r_overlap_jan["ok"] is False and r_overlap_jan["error"]["code"] == "invalid_request"

    # Dec 29 23:15 + 45m ends exactly at Dec 30 00:00 -> allowed
    r_exact_end = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-29T23:15:00+05:30"}).json()
    assert r_exact_end["ok"] is True


def test_exact_12_hour_notice_boundary():
    # now is 2026-12-21T10:00:00+05:30
    # 11h59m from now -> refused
    r_short = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-21T21:59:00+05:30"}).json()
    assert r_short["ok"] is False and r_short["error"]["code"] == "invalid_request"

    # Exactly 12h00m from now -> allowed
    r_exact = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-21T22:00:00+05:30"}).json()
    assert r_exact["ok"] is True


def test_reschedule_mentor_conflict_paused_student_and_unknown_session():
    # Unknown session
    assert call_tool("reschedule_session", "P014", "parent", {"session_id": "S999", "new_datetime": "2026-12-28T17:30:00+05:30"}).json()["error"]["code"] == "not_found"

    # Paused student ST013 (even if they had a future scheduled session)
    from src.main import store
    store.sessions["S061"]["status"] = "scheduled"
    store.sessions["S061"]["start"] = "2026-12-24T16:30:00+05:30"
    r_paused = call_tool("reschedule_session", "ST013", "teen", {"session_id": "S061", "new_datetime": "2026-12-28T16:30:00+05:30"}).json()
    assert r_paused["ok"] is False and r_paused["error"]["code"] == "invalid_request"

    # Mentor overlap: S001 (ST001, M01) at 2026-12-22T18:00+05:30; S002 (ST005, M01) cannot move to 2026-12-22T18:15+05:30
    r_mentor = call_tool("reschedule_session", "ST005", "teen", {"session_id": "S002", "new_datetime": "2026-12-22T18:15:00+05:30"}).json()
    assert r_mentor["ok"] is False and r_mentor["error"]["code"] == "invalid_request"


def test_reset_twice_and_counter_recovery():
    assert call_tool("log_feedback", "ST010", "teen", {"student_id": "ST010", "text": "First"}).json()["data"]["feedback"]["feedback_id"] == "FB-0001"
    assert call_tool("log_feedback", "ST010", "teen", {"student_id": "ST010", "text": "Second"}).json()["data"]["feedback"]["feedback_id"] == "FB-0002"

    # Recovering a fresh DataStore from actions_log.jsonl continues counters
    from src.store import DataStore
    recovered = DataStore()
    assert recovered.next_feedback_id() == "FB-0003"

    assert client.post("/reset").json()["ok"] is True
    assert client.post("/reset").json()["ok"] is True
    assert ACTIONS_LOG_PATH.read_text(encoding="utf-8") == ""


def test_faq_irrelevant_mixed_and_spelling_queries():
    # Completely unrelated queries return empty results
    assert call_tool("search_faqs", "ST001", "teen", {"query": "quantum physics relativity"}).json()["data"]["results"] == []
    assert call_tool("search_faqs", "P001", "parent", {"query": "pizza delivery menu"}).json()["data"]["results"] == []

    # Mixed query still finds the relevant FAQ without crashing or returning internal FAQs
    mixed = call_tool("search_faqs", "P001", "parent", {"query": "football refund"}).json()
    assert mixed["data"]["results"][0]["faq_id"] == "F018"

    # Spelling variation ("program" vs "programme")
    prog = call_tool("search_faqs", "ST001", "teen", {"query": "what is the alcovia program"}).json()
    assert prog["data"]["results"][0]["faq_id"] == "F001"


# ---------------------------------------------------------------------------
# 9. Recovery, Projection, Datetime Validation & Log Reliability
# ---------------------------------------------------------------------------

def test_restart_recovery_highest_ids_and_latest_reschedule():
    from src.store import DataStore

    entries = [
        {"action": "escalate_to_coach", "timestamp": "2026-12-21T10:00:00+05:30", "task_id": "T-0005", "student_id": "ST001"},
        {"action": "log_feedback", "timestamp": "2026-12-21T10:00:00+05:30", "feedback_id": "FB-0009", "student_id": "ST001"},
        {"action": "reschedule_session", "timestamp": "2026-12-21T10:00:00+05:30", "session_id": "S005", "student_id": "ST014", "new_start": "2026-12-27T17:00:00+05:30"},
        {"action": "reschedule_session", "timestamp": "2026-12-21T10:05:00+05:30", "session_id": "S005", "student_id": "ST014", "new_start": "2026-12-28T17:30:00+05:30"},
    ]
    ACTIONS_LOG_PATH.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    recovered = DataStore()
    assert recovered.next_task_id() == "T-0006"
    assert recovered.next_feedback_id() == "FB-0010"
    assert recovered.sessions["S005"]["start"] == "2026-12-28T17:30:00+05:30"
    assert recovered.reschedule_counts[("ST014", "2026-12")] == 2


def test_malformed_and_non_object_log_entries_ignored_on_recovery():
    from src.store import DataStore

    ACTIONS_LOG_PATH.write_text(
        "{broken json\n"
        "\"just a string\"\n"
        "[1, 2, 3]\n"
        + json.dumps({"action": "log_feedback", "feedback_id": "FB-0003", "student_id": "ST001"})
        + "\n",
        encoding="utf-8",
    )
    recovered = DataStore()
    assert recovered.next_feedback_id() == "FB-0004"


def test_monthly_reschedule_count_uses_action_timestamp():
    from src.store import DataStore

    entries = [
        {"action": "reschedule_session", "timestamp": "2026-11-15T10:00:00+05:30", "session_id": "S005", "student_id": "ST014", "new_start": "2026-12-28T17:30:00+05:30"},
        {"action": "reschedule_session", "timestamp": "2026-12-21T10:00:00+05:30", "session_id": "S005", "student_id": "ST014", "new_start": "2026-12-28T18:00:00+05:30"},
    ]
    ACTIONS_LOG_PATH.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    recovered = DataStore()
    assert recovered.reschedule_counts[("ST014", "2026-11")] == 1
    assert recovered.reschedule_counts[("ST014", "2026-12")] == 1


def test_private_fields_never_projected():
    s_body = call_tool("list_students", "P001", "parent", {}).json()
    student_keys = set(s_body["data"]["students"][0].keys())
    assert student_keys == {"student_id", "name", "grade", "coach_id", "status"}

    sess_body = call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001"}).json()
    sess_keys = set(sess_body["data"]["sessions"][0].keys())
    assert sess_keys == {"session_id", "student_id", "type", "mentor_name", "start", "duration_min", "status", "summary"}

    prog_body = call_tool("get_progress", "P012", "parent", {"student_id": "ST012"}).json()
    prog_keys = set(prog_body["data"]["entries"][0].keys())
    assert prog_keys == {"log_id", "student_id", "date", "text"}


def test_invalid_datetime_formats_and_date_only_rejected():
    # Date-only rejected with invalid_request (not needs_clarification)
    r_date_only = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28"}).json()
    assert r_date_only["ok"] is False and r_date_only["error"]["code"] == "invalid_request"

    # Invalid ISO string rejected with invalid_request
    r_bad = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "next Monday 5pm"}).json()
    assert r_bad["ok"] is False and r_bad["error"]["code"] == "invalid_request"

    # Naive datetime with time returns needs_clarification
    r_naive = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00"}).json()
    assert r_naive["ok"] is False and r_naive["error"]["code"] == "needs_clarification"


def test_reschedule_log_failure_leaves_state_unchanged(monkeypatch):
    from src.main import store

    original_start = store.sessions["S005"]["start"]

    def fail_append(_entry):
        raise OSError("disk full")

    monkeypatch.setattr(store, "append_action_log", fail_append)
    with pytest.raises(OSError):
        call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"})

    assert store.sessions["S005"]["start"] == original_start
    assert store.reschedule_counts.get(("ST014", "2026-12"), 0) == 0
