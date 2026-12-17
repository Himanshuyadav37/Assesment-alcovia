from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
ACTIONS_LOG_PATH = BASE_DIR / "actions_log.jsonl"


def parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO 8601 datetime string, supporting trailing 'Z'."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    return datetime.fromisoformat(normalized)


class DataStore:
    """In-memory store backed by the read-only JSON files in data/."""

    def __init__(self, data_dir: Path = DATA_DIR, actions_log_path: Path = ACTIONS_LOG_PATH) -> None:
        self.data_dir = data_dir
        self.actions_log_path = actions_log_path
        self._raw = self._load_raw_files()
        self.students: dict[str, dict[str, Any]] = {}
        self.parents: dict[str, dict[str, Any]] = {}
        self.coaches: dict[str, dict[str, Any]] = {}
        self.roadmaps: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.progress_logs: list[dict[str, Any]] = []
        self.faqs: list[dict[str, Any]] = []
        self.now: datetime = parse_iso_datetime(self._raw["meta"]["now"])
        self.reschedule_counts: dict[tuple[str, str], int] = {}
        self._task_counter = 0
        self._feedback_counter = 0
        self.reset(clear_log=False)
        self._recover_from_log()

    def _load_raw_files(self) -> dict[str, Any]:
        names = [
            "students",
            "parents",
            "coaches",
            "roadmaps",
            "sessions",
            "progress_logs",
            "faqs",
            "meta",
        ]
        raw: dict[str, Any] = {}
        for name in names:
            with (self.data_dir / f"{name}.json").open("r", encoding="utf-8") as f:
                raw[name] = json.load(f)
        return raw

    def reset(self, clear_log: bool = True) -> None:
        """Restore the original in-memory dataset and optionally clear actions_log.jsonl."""
        students_list = copy.deepcopy(self._raw["students"])
        self.students = {s["student_id"]: s for s in students_list}

        parents_list = copy.deepcopy(self._raw["parents"])
        self.parents = {p["parent_id"]: p for p in parents_list}

        coaches_list = copy.deepcopy(self._raw["coaches"])
        self.coaches = {c["coach_id"]: c for c in coaches_list}

        roadmaps_list = copy.deepcopy(self._raw["roadmaps"])
        self.roadmaps = {r["student_id"]: r for r in roadmaps_list}

        # Deduplicate sessions by session_id (e.g., S057 appears twice in sessions.json).
        sessions_list = copy.deepcopy(self._raw["sessions"])
        self.sessions = {}
        for sess in sessions_list:
            sid = sess["session_id"]
            if sid not in self.sessions:
                self.sessions[sid] = sess

        self.progress_logs = copy.deepcopy(self._raw["progress_logs"])
        self.faqs = copy.deepcopy(self._raw["faqs"])
        self.now = parse_iso_datetime(self._raw["meta"]["now"])
        self.reschedule_counts = {}
        self._task_counter = 0
        self._feedback_counter = 0

        if clear_log:
            self.actions_log_path.write_text("", encoding="utf-8")

    def next_task_id(self) -> str:
        self._task_counter += 1
        return f"T-{self._task_counter:04d}"

    def next_feedback_id(self) -> str:
        self._feedback_counter += 1
        return f"FB-{self._feedback_counter:04d}"

    def append_action_log(self, entry: dict[str, Any]) -> None:
        """Append a single action record as a JSON line to actions_log.jsonl."""
        with self.actions_log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def _parse_id_suffix(value: Any, prefix: str) -> int:
        if isinstance(value, str) and value.startswith(prefix):
            suffix = value[len(prefix):]
            if suffix.isdigit():
                return int(suffix)
        return 0

    def _recover_from_log(self) -> None:
        """Recover counters, monthly reschedule counts, and session times from actions_log.jsonl."""
        if not self.actions_log_path.exists():
            return
        for raw_line in self.actions_log_path.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            try:
                entry = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue

            action = entry.get("action")
            if action == "reschedule_session":
                sid = entry.get("session_id")
                if sid in self.sessions and isinstance(entry.get("new_start"), str):
                    self.sessions[sid]["start"] = entry["new_start"]
                st_id = entry.get("student_id")
                if isinstance(st_id, str) and st_id:
                    month = self.now.strftime("%Y-%m")
                    ts = entry.get("timestamp")
                    if isinstance(ts, str):
                        try:
                            month = parse_iso_datetime(ts).astimezone(self.now.tzinfo).strftime("%Y-%m")
                        except ValueError:
                            pass
                    key = (st_id, month)
                    self.reschedule_counts[key] = self.reschedule_counts.get(key, 0) + 1
            elif action == "escalate_to_coach":
                num = self._parse_id_suffix(entry.get("task_id"), "T-")
                self._task_counter = max(self._task_counter, num)
            elif action == "log_feedback":
                num = self._parse_id_suffix(entry.get("feedback_id"), "FB-")
                self._feedback_counter = max(self._feedback_counter, num)
