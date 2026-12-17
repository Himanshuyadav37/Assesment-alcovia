from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from src.auth import ToolError, accessible_student_ids, authorize_student, validate_caller
from src.store import DataStore, parse_iso_datetime

STOP_WORDS = {
    "a", "an", "and", "are", "be", "can", "do", "does", "for", "from",
    "how", "i", "in", "is", "it", "my", "of", "on", "or", "the", "there",
    "to", "what", "when", "where", "which", "who", "will", "with",
}

MIN_RESCHEDULE_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3

TOKEN_ALIASES = {
    "programme": "program",
    "programmes": "program",
    "cancelled": "cancel",
    "rescheduling": "reschedul",
    "reschedule": "reschedul",
    "timings": "time",
    "fees": "fee",
}


def _normalize_name(name: str) -> str:
    return " ".join(name.split())


def _project_student(student: dict[str, Any]) -> dict[str, Any]:
    return {
        "student_id": student["student_id"],
        "name": _normalize_name(student["name"]),
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def _project_session(session: dict[str, Any]) -> dict[str, Any]:
    summary = session.get("summary_for_family")
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary if summary else None,
    }


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    tokens: set[str] = set()
    for word in words:
        if word in STOP_WORDS:
            continue
        word = TOKEN_ALIASES.get(word, word)
        tokens.add(word)
        if len(word) > 4 and word.endswith("ing"):
            tokens.add(word[:-3])
        elif len(word) > 3 and word.endswith("es"):
            tokens.add(word[:-2])
        elif len(word) > 3 and word.endswith("s"):
            tokens.add(word[:-1])
    return tokens


def validate_tool_args(tool_name: str, args: dict[str, Any]) -> None:
    """Validate tool arguments against the declared JSON schema for tool_name."""
    spec = next((s for s in TOOL_SPECS if s["name"] == tool_name), None)
    if spec is None:
        return
    schema = spec["parameters"]
    properties = schema["properties"]
    required = set(schema.get("required", []))

    for key in args:
        if key not in properties:
            raise ToolError("invalid_request", f"Unknown parameter '{key}' for tool '{tool_name}'.")

    for req in required:
        if req not in args or args[req] is None:
            raise ToolError("invalid_request", f"Missing required parameter '{req}' for tool '{tool_name}'.")

    for key, val in args.items():
        prop = properties[key]
        if prop.get("type") == "string":
            if not isinstance(val, str):
                raise ToolError("invalid_request", f"Parameter '{key}' must be a string.")
        if "enum" in prop and val not in prop["enum"]:
            allowed = ", ".join(prop["enum"])
            raise ToolError("invalid_request", f"Parameter '{key}' must be one of: {allowed}.")


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolError("invalid_request", f"'{field}' must be a non-empty string.")
    return value.strip()


def list_students(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    allowed = accessible_student_ids(caller_id, role, store)
    if "name" in args:
        needle = _normalize_name(_require_non_empty_str(args["name"], "name")).lower()
    else:
        needle = ""
    students = []
    for sid in sorted(allowed):
        student = store.students[sid]
        if needle:
            normalized = _normalize_name(student["name"]).lower()
            if needle not in normalized:
                continue
        students.append(_project_student(student))
    return {"students": students}


def get_roadmap(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    student = authorize_student(caller_id, role, args.get("student_id"), store)
    sid = student["student_id"]
    roadmap = store.roadmaps.get(sid)
    if roadmap is None:
        raise ToolError("not_found", f"No roadmap is available yet for student '{sid}'.")
    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }


def list_sessions(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    student = authorize_student(caller_id, role, args.get("student_id"), store)
    sid = student["student_id"]
    status_filter = args.get("status")
    if status_filter is not None and status_filter not in ("upcoming", "past"):
        raise ToolError("invalid_request", "'status' must be 'upcoming', 'past', or omitted.")

    matched: list[tuple[Any, dict[str, Any]]] = []
    for sess in store.sessions.values():
        if sess["student_id"] != sid:
            continue
        start_dt = parse_iso_datetime(sess["start"])
        if status_filter == "upcoming":
            if start_dt <= store.now or sess["status"] != "scheduled":
                continue
        elif status_filter == "past":
            if start_dt >= store.now:
                continue
        matched.append((start_dt, sess))

    matched.sort(key=lambda item: item[0])
    return {"sessions": [_project_session(sess) for _, sess in matched]}


def _parse_iso_date(value: Any, field: str) -> date:
    if not isinstance(value, str) or len(value.strip()) != 10:
        raise ToolError("invalid_request", f"'{field}' must be a valid YYYY-MM-DD date.")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError("invalid_request", f"'{field}' must be a valid YYYY-MM-DD date.") from exc


def get_progress(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    student = authorize_student(caller_id, role, args.get("student_id"), store)
    sid = student["student_id"]

    from_raw = args.get("from")
    to_raw = args.get("to")
    from_date = _parse_iso_date(from_raw, "from") if from_raw is not None else None
    to_date = _parse_iso_date(to_raw, "to") if to_raw is not None else None

    if from_date and to_date and from_date > to_date:
        raise ToolError("invalid_request", "'from' date cannot be after 'to' date.")

    entries = []
    for entry in store.progress_logs:
        if entry["student_id"] != sid:
            continue
        entry_date = date.fromisoformat(entry["date"])
        if from_date and entry_date < from_date:
            continue
        if to_date and entry_date > to_date:
            continue
        entries.append({
            "log_id": entry["log_id"],
            "student_id": entry["student_id"],
            "date": entry["date"],
            "text": entry["text"],
        })

    entries.sort(key=lambda e: e["date"])
    return {"entries": entries}


def search_faqs(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    validate_caller(caller_id, role, store)
    query = _require_non_empty_str(args.get("query"), "query")

    # Keep only the most recently updated FAQ when questions are duplicated/superseded.
    latest_by_question: dict[str, dict[str, Any]] = {}
    for faq in store.faqs:
        if role != "coach" and faq.get("audience") == "internal":
            continue
        q_key = _normalize_name(faq["question"]).lower()
        existing = latest_by_question.get(q_key)
        if existing is None or faq["updated_at"] > existing["updated_at"]:
            latest_by_question[q_key] = faq

    query_tokens = _tokenize(query)
    query_lower = query.lower()
    scored: list[tuple[int, str, dict[str, Any]]] = []

    for faq in latest_by_question.values():
        q_lower = faq["question"].lower()
        a_lower = faq["answer"].lower()
        q_tokens = _tokenize(faq["question"])
        a_tokens = _tokenize(faq["answer"])
        c_tokens = _tokenize(faq.get("category", ""))

        score = 0
        if query_lower in q_lower:
            score += 10
        elif query_lower in a_lower:
            score += 4

        score += 3 * len(query_tokens & q_tokens)
        score += len(query_tokens & a_tokens)
        score += len(query_tokens & c_tokens)

        if score > 0:
            scored.append((score, faq["updated_at"], faq))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    results = [
        {
            "faq_id": faq["faq_id"],
            "question": faq["question"],
            "answer": faq["answer"],
            "updated_at": faq["updated_at"],
        }
        for _, _, faq in scored
    ]
    return {"results": results}


def reschedule_session(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    validate_caller(caller_id, role, store)
    session_id = _require_non_empty_str(args.get("session_id"), "session_id")
    new_dt_raw = _require_non_empty_str(args.get("new_datetime"), "new_datetime")

    session = store.sessions.get(session_id)
    if session is None:
        raise ToolError("not_found", f"Session '{session_id}' does not exist.")

    student = authorize_student(caller_id, role, session["student_id"], store)
    if student["status"] != "active":
        raise ToolError(
            "invalid_request",
            f"Cannot reschedule session for student '{student['student_id']}' while status is '{student['status']}'.",
        )

    if "T" not in new_dt_raw and " " not in new_dt_raw:
        raise ToolError("invalid_request", "'new_datetime' must include both date and time (ISO 8601 datetime with timezone).")

    try:
        new_dt = parse_iso_datetime(new_dt_raw)
    except ValueError as exc:
        raise ToolError("invalid_request", "'new_datetime' must be a valid ISO 8601 datetime with timezone.") from exc

    if new_dt.tzinfo is None:
        raise ToolError(
            "needs_clarification",
            "Please provide 'new_datetime' with an explicit timezone offset (e.g., +05:30).",
        )

    if session["status"] != "scheduled":
        raise ToolError("invalid_request", f"Only 'scheduled' sessions can be rescheduled (current status: '{session['status']}').")

    old_start = parse_iso_datetime(session["start"])
    if old_start < store.now:
        raise ToolError("invalid_request", f"Session '{session_id}' is already in the past and cannot be rescheduled.")

    if old_start - store.now < MIN_RESCHEDULE_NOTICE:
        raise ToolError("invalid_request", "Sessions cannot be rescheduled with less than 12 hours' notice.")

    if new_dt - store.now < MIN_RESCHEDULE_NOTICE:
        raise ToolError("invalid_request", "New session time must be at least 12 hours from the current time.")

    new_dt_local = new_dt.astimezone(store.now.tzinfo)
    new_end_local = new_dt_local + timedelta(minutes=session["duration_min"])
    for year in (new_dt_local.year - 1, new_dt_local.year):
        break_start = datetime(year, 12, 30, 0, 0, 0, tzinfo=store.now.tzinfo)
        break_end = datetime(year + 1, 1, 4, 0, 0, 0, tzinfo=store.now.tzinfo)
        if new_dt_local < break_end and break_start < new_end_local:
            raise ToolError("invalid_request", "No sessions can be scheduled during the winter break (30 December to 3 January).")

    month_key = (student["student_id"], store.now.strftime("%Y-%m"))
    if store.reschedule_counts.get(month_key, 0) >= MAX_RESCHEDULES_PER_MONTH:
        raise ToolError("invalid_request", f"Student '{student['student_id']}' has reached the monthly limit of {MAX_RESCHEDULES_PER_MONTH} reschedules.")

    new_end = new_dt + timedelta(minutes=session["duration_min"])
    for other in store.sessions.values():
        if other["session_id"] == session_id or other["status"] != "scheduled":
            continue
        if other["student_id"] != session["student_id"] and other["mentor_id"] != session["mentor_id"]:
            continue
        other_start = parse_iso_datetime(other["start"])
        other_end = other_start + timedelta(minutes=other["duration_min"])
        if new_dt < other_end and other_start < new_end:
            raise ToolError("invalid_request", f"Requested time conflicts with existing session '{other['session_id']}'.")

    previous_start = session["start"]
    store.append_action_log({
        "action": "reschedule_session",
        "timestamp": store.now.isoformat(),
        "caller_id": caller_id,
        "role": role,
        "session_id": session_id,
        "student_id": session["student_id"],
        "previous_start": previous_start,
        "new_start": new_dt_raw,
    })
    session["start"] = new_dt_raw
    store.reschedule_counts[month_key] = store.reschedule_counts.get(month_key, 0) + 1
    return {"session": _project_session(session)}


def escalate_to_coach(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    student = authorize_student(caller_id, role, args.get("student_id"), store)
    reason = _require_non_empty_str(args.get("reason"), "reason")
    summary = _require_non_empty_str(args.get("summary"), "summary")

    task_id = store.next_task_id()
    coach_id = student["coach_id"]
    store.append_action_log({
        "action": "escalate_to_coach",
        "timestamp": store.now.isoformat(),
        "caller_id": caller_id,
        "role": role,
        "task_id": task_id,
        "student_id": student["student_id"],
        "coach_id": coach_id,
        "reason": reason,
        "summary": summary,
    })
    return {
        "task": {
            "task_id": task_id,
            "student_id": student["student_id"],
            "coach_id": coach_id,
            "reason": reason,
        }
    }


def log_feedback(caller_id: str, role: str, args: dict[str, Any], store: DataStore) -> dict[str, Any]:
    student = authorize_student(caller_id, role, args.get("student_id"), store)
    text = _require_non_empty_str(args.get("text"), "text")

    feedback_id = store.next_feedback_id()
    store.append_action_log({
        "action": "log_feedback",
        "timestamp": store.now.isoformat(),
        "caller_id": caller_id,
        "role": role,
        "feedback_id": feedback_id,
        "student_id": student["student_id"],
        "text": text,
    })
    return {
        "feedback": {
            "feedback_id": feedback_id,
            "student_id": student["student_id"],
        }
    }


TOOL_HANDLERS = {
    "list_students": list_students,
    "get_roadmap": get_roadmap,
    "list_sessions": list_sessions,
    "get_progress": get_progress,
    "search_faqs": search_faqs,
    "reschedule_session": reschedule_session,
    "escalate_to_coach": escalate_to_coach,
    "log_feedback": log_feedback,
}

TOOL_SPECS = [
    {
        "name": "list_students",
        "description": (
            "List the students the caller (teen, parent, or coach) is authorized to act for: self for a teen, "
            "linked children for a parent, or assigned students for a coach. "
            "No arguments are required; optionally pass 'name' to filter by a case-insensitive substring. "
            "Call this first when a caller refers to a student by name or when you need a student_id. "
            "Errors: 'forbidden' for an unknown caller_id; 'invalid_request' for an invalid role or blank 'name'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional full or partial student name to filter by (case-insensitive, non-blank).",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Retrieve the personal roadmap (goals and milestones with status and due dates) for an authorized student. "
            "Callable by the student, their linked parent(s), or their assigned coach. Requires 'student_id'. "
            "Call this when asked about goals, milestones, or what is left on a student's roadmap. "
            "Errors: 'forbidden' if caller is not linked to the student; 'not_found' if the student does not exist or has no roadmap yet."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST001').",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for an authorized student, sorted earliest first (read-only; excludes internal notes). "
            "Callable by the student, their linked parent(s), or their assigned coach. Requires 'student_id'. "
            "Use status='upcoming' for strictly future scheduled sessions, status='past' for sessions before now, "
            "or omit 'status' to return all sessions (including cancelled ones). "
            "Errors: 'forbidden' if unauthorized; 'not_found' if student does not exist; 'invalid_request' for invalid 'status'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming' or 'past'. Omit to return all sessions.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Fetch dated coach progress entries for an authorized student, sorted earliest first. "
            "Callable by the student, their linked parent(s), or their assigned coach. Requires 'student_id'; "
            "'from' and 'to' are optional inclusive YYYY-MM-DD dates. "
            "Errors: 'forbidden' if unauthorized; 'not_found' if student does not exist; 'invalid_request' if dates are invalid or 'from' > 'to'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST012').",
                },
                "from": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive start date in YYYY-MM-DD format.",
                },
                "to": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive end date in YYYY-MM-DD format.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia program FAQs using a natural-language query. Callable by any valid teen, parent, or coach. "
            "Requires 'query'. Returns the latest policy entries visible to the caller's role "
            "(internal coach-only FAQs are hidden from teens and parents), or an empty list if nothing matches. "
            "Errors: 'forbidden' for unknown caller_id; 'invalid_request' for blank 'query'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The question or keywords to search for.",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an upcoming scheduled session to a new date and time and record the action in the audit log "
            "(does not send any external message or notification). "
            "Callable by the student, their linked parent(s), or their assigned coach. Requires 'session_id' and 'new_datetime'. "
            "Enforces: active student, 'scheduled' future session, >=12h notice from now for both existing and new times, "
            "no overlap with winter break (30 Dec to 3 Jan IST), max 3 reschedules per student per month, and no student/mentor slot overlap. "
            "Errors: 'forbidden' if unauthorized; 'not_found' if session does not exist; "
            "'needs_clarification' if 'new_datetime' has a time but lacks a timezone offset; "
            "'invalid_request' for date-only values, invalid format, or policy violations."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "The session ID to reschedule (e.g. 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "format": "date-time",
                    "description": "New start time as ISO 8601 datetime with timezone offset (e.g. '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Record a follow-up task for the student's assigned coach in the action log "
            "(does not send any external message or email). "
            "Callable by the student, their linked parent(s), or their assigned coach. Requires 'student_id', 'reason', and 'summary'. "
            "Call this for mentor changes, unresolved scheduling issues, or sensitive concerns. "
            "Errors: 'forbidden' if unauthorized; 'not_found' if student does not exist; 'invalid_request' if fields are blank."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short category or reason code (e.g. 'mentor_change', 'schedule_conflict', 'wellbeing').",
                },
                "summary": {
                    "type": "string",
                    "description": "Concise summary of the request or issue for the coach.",
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback or a complaint about a session, workshop, or program experience in the action log "
            "(does not send any external message). "
            "Callable by the student, their linked parent(s), or their assigned coach. Requires 'student_id' and 'text'. "
            "Errors: 'forbidden' if unauthorized; 'not_found' if student does not exist; 'invalid_request' if 'text' is blank."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "The feedback or complaint text.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]
