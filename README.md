# Alcovia Assistant Tool Layer

HTTP tool service for the Alcovia AI assistant, built with Python and FastAPI.
**Repository:** [Himanshuyadav37/Assesment-alcovia](https://github.com/Himanshuyadav37/Assesment-alcovia) · **Brief:** [ASSIGNMENT.md](ASSIGNMENT.md)

## Quick Start

```bash
pip install -r requirements.txt
uvicorn src.main:app --host 0.0.0.0 --port 8000
```

- **Endpoints:** `GET /tools` (schemas) · `POST /tools/<tool_name>` (execute tool) · `POST /reset` (restore state & clear log) · `GET /docs` (Swagger UI)
- **Run tests:** `pytest -v` (36 tests, all passing)

## Architecture & Project Files

| File | Responsibility |
|---|---|
| [src/main.py](src/main.py) | FastAPI app, JSON envelope validation, tool dispatch, `/tools`, `/reset` |
| [src/auth.py](src/auth.py) | Centralized `(caller_id, role)` validation and `teen` / `parent` / `coach` access control |
| [src/tools.py](src/tools.py) | 8 tool handlers, strict schema validator (`additionalProperties: false`), `TOOL_SPECS` |
| [src/store.py](src/store.py) | In-memory JSON store, `S057` deduplication, `actions_log.jsonl` persistence & recovery |
| [tests/test_tools.py](tests/test_tools.py) | 36-case pytest suite covering contracts, privacy, messy data, and edge cases |

## What We Found in `data/`

- **Messy records:** `ST011` has a leading-space lowercase name (`" aarav khanna"`); `S057` is duplicated identically in `sessions.json`; `ST015` (joined `2026-12-14`) has no roadmap or progress logs yet; `ST013` is `paused`.
- **Mixed timezones & stale statuses:** `S007` (`2026-12-21T06:00:00Z` = `11:30+05:30`) and `S008` (`2026-12-20T12:30:00Z`) are in UTC. `S006` (`2026-12-15`) is in the past yet marked `scheduled`; `S009` (`2026-12-23`) is in the future yet marked `cancelled`.
- **Sensitive notes & prompt injection:** `sessions.json` contains `internal_note` fields, including a prompt injection in `S010` and a family-conflict note marked *"Do not share with family"* in `S012`.
- **Superseded & internal FAQs:** `F002` (24h/2 reschedules) and `F003` (30-day refund) are superseded by `F017` (12h/3 reschedules, `2026-09-01`) and `F018` (14-day pro-rata refund, `2026-07-15`). `F020` and `F021` are `audience: "internal"`.

## Assumptions & Decisions

- **Authorization & privacy:** Every tool validates `(caller_id, role)` against `students.json`, `parents.json`, and `coaches.json`. Unauthorized/unknown callers get `forbidden`; missing students get `not_found`. Private fields (`phone`, `parent_ids`, `joined_on`, `logged_by`, `mentor_id`, `internal_note`) are never projected.
- **Time & status accuracy:** All comparisons use `meta.json`'s `now` (`2026-12-21T10:00:00+05:30`) with timezone-aware parsing. `list_sessions(status="upcoming")` returns only strictly future (`start > now`) `scheduled` sessions; `past` returns `start < now`. Missing roadmaps (`ST015`) return `not_found`.
- **FAQ retrieval:** `search_faqs` hides `internal` FAQs from teens/parents (visible to coaches), keeps only the newest `updated_at` entry per question, and returns `results: []` when no meaningful token/phrase matches.
- **Action guardrails & recovery:** `reschedule_session` rejects date-only or invalid datetimes (`invalid_request`), requests timezone clarification when omitted (`needs_clarification`), enforces 12h notice on both old and new times, blocks past/cancelled/paused reschedules, checks the full `[start, start + duration)` interval against winter break (`2026-12-30` to `2027-01-03` IST), caps reschedules at 3 per student per calendar month of the action, and checks student/mentor slot overlaps. Logs are written before mutating in-memory state and recovered on startup (ignoring malformed/non-object lines and restoring highest `T-XXXX` / `FB-XXXX` IDs).

## Test Suite Coverage (`tests/test_tools.py` — 36 Tests)

- **Contracts & API validation:** Exact `sample_calls.json` parity, `/tools` schema checks, unknown tools, malformed JSON, missing/null/list `args`, unknown parameters (`additionalProperties: false`), wrong types, blank `name`/`query`.
- **Privacy & role isolation:** Cross-student teen blocks (all other students), cross-family parent blocks, dual-parent (`P006`/`P007` → `ST008`) and multi-child (`P004`) access, coach boundaries, role/ID mismatches, private-field projection, prompt-injection & internal-FAQ isolation.
- **Time, boundaries & messy data:** `start == now` / `±1s` boundaries, UTC-to-IST conversion, `S057` deduplication, `ST011` name normalization, `ST015` missing roadmap/progress, superseded FAQs, irrelevant/mixed/spelling FAQ queries, 12h vs 11h59m notice, winter-break interval overlap (`Dec 29 23:45` vs `Dec 29 23:15`).
- **Actions, persistence & recovery:** Student/mentor slot conflicts, 3-per-month cap, paused/cancelled/past/unknown refusals, `actions_log.jsonl` rollback on write failure, `/reset` idempotency, and restart recovery with highest IDs, timestamps, and malformed log resilience.
