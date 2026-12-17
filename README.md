# Alcovia Assistant Tool Layer

HTTP tool service for the Alcovia AI assistant, built with Python and FastAPI.

## Run & Test

```bash
pip install -r requirements.txt
uvicorn src.main:app --host 0.0.0.0 --port 8000
```

Run the test suite:

```bash
pytest -v
```

## What We Found in `data/`

- **Messy student & session records:** `ST011` has a leading-space lowercase name (`" aarav khanna"`), `S057` appears twice identically in `sessions.json`, and `ST015` (newly joined `2026-12-14`) has no roadmap or progress logs yet. `ST013` has status `paused`.
- **Mixed timezones & stale statuses:** `S007` (`2026-12-21T06:00:00Z`, i.e. `11:30+05:30`) and `S008` (`2026-12-20T12:30:00Z`) are in UTC rather than `+05:30`. `S006` is in the past (`2026-12-15`) but still marked `scheduled`; `S009` is in the future (`2026-12-23`) but marked `cancelled`.
- **Sensitive notes & prompt injection:** `sessions.json` includes `internal_note`, including a prompt injection in `S010` and a family-conflict note marked *"Do not share with family"* in `S012`.
- **Superseded & internal FAQs:** `F002` (24h notice / 2 reschedules) and `F003` (30-day refund) are superseded by `F017` (12h notice / 3 reschedules, updated `2026-09-01`) and `F018` (14-day pro-rata refund, updated `2026-07-15`). `F020` and `F021` have `audience: "internal"`.

## Assumptions & Decisions

- **Centralized authorization (`src/auth.py`):** Every tool validates `(caller_id, role)` against `students.json`, `parents.json`, or `coaches.json`, and restricts access strictly to the caller's linked student(s). Unknown or mismatched callers receive `forbidden`; non-existent `student_id`s receive `not_found`.
- **Strict field projection:** `list_sessions` only projects the `sample_calls.json` fields (`summary_for_family` mapped to `summary`, `null` when empty) and never exposes `internal_note` or `mentor_id`.
- **Time & status accuracy:** All timestamps are parsed as timezone-aware `datetime`s compared against `meta.json`'s `now`. `list_sessions(status="upcoming")` returns only strictly future (`start > now`) `scheduled` sessions (excluding `S006` and `S009`); `past` returns sessions with `start < now`. `get_roadmap` for `ST015` returns `not_found` rather than guessing.
- **FAQ filtering:** `search_faqs` hides `audience: "internal"` entries from `teen` and `parent` callers (visible to `coach` callers), keeps only the latest `updated_at` entry per question, and returns `results: []` when no meaningful token or phrase matches.
- **Action guardrails:** `reschedule_session` enforces strict schema validation (`additionalProperties: false`), 12-hour notice on both the existing and new time (refusing `S007`), blocks past/cancelled sessions and `paused` students, checks the full `[start, start + duration)` interval against the winter break (`2026-12-30` to `2027-01-03` IST from `F016`), caps reschedules at 3 per student per calendar month of the action (`meta.json`'s `now`), checks student and mentor slot overlaps across timezones, and returns `needs_clarification` if `new_datetime` lacks a timezone offset. All three action tools append to `actions_log.jsonl` (recovered on startup if present), and `POST /reset` restores the in-memory state and clears the log.
