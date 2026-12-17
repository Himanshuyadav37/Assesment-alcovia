from __future__ import annotations

from typing import Any

from src.store import DataStore

VALID_ROLES = {"teen", "parent", "coach"}


class ToolError(Exception):
    """Domain error mapped directly to the tool response error envelope."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_caller(caller_id: Any, role: Any, store: DataStore) -> None:
    """Verify caller_id and role are valid and correspond to a known user."""
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise ToolError("invalid_request", "role must be one of 'teen', 'parent', or 'coach'.")
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError("invalid_request", "caller_id must be a non-empty string.")

    if role == "teen" and caller_id not in store.students:
        raise ToolError("forbidden", f"Unknown teen caller_id '{caller_id}'.")
    if role == "parent" and caller_id not in store.parents:
        raise ToolError("forbidden", f"Unknown parent caller_id '{caller_id}'.")
    if role == "coach" and caller_id not in store.coaches:
        raise ToolError("forbidden", f"Unknown coach caller_id '{caller_id}'.")


def accessible_student_ids(caller_id: str, role: str, store: DataStore) -> set[str]:
    """Return the exact set of student_ids the authenticated caller may access."""
    validate_caller(caller_id, role, store)
    if role == "teen":
        return {caller_id}
    if role == "parent":
        return set(store.parents[caller_id]["student_ids"])
    return set(store.coaches[caller_id]["student_ids"])


def authorize_student(caller_id: str, role: str, student_id: Any, store: DataStore) -> dict[str, Any]:
    """Authorize caller access to student_id and return the student record."""
    allowed = accessible_student_ids(caller_id, role, store)
    if not isinstance(student_id, str) or not student_id.strip():
        raise ToolError("invalid_request", "student_id must be a non-empty string.")
    if student_id not in store.students:
        raise ToolError("not_found", f"Student '{student_id}' does not exist.")
    if student_id not in allowed:
        raise ToolError("forbidden", f"Caller '{caller_id}' ({role}) is not authorized to access student '{student_id}'.")
    return store.students[student_id]
