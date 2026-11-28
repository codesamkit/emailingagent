---
name: valence-email-agent
description: Work on the Valence AI email agent (Gmail + Google Calendar) — ranks emails, summarizes them, and pre-drafts replies. Use when changing ingestion, classification, scoring, drafting, the API, or the Chrome extension in this repo.
---

# Valence email agent

Python + FastAPI + SQLite backend, a Gmail Chrome extension (`extension/`), and a React dashboard (`frontend/`). Claude does the classifying, summarizing and drafting.

## How a draft gets made

`ingestion` → no-reply check → importance score → summary → calendar context (scheduling emails only) → reply outline → full draft (`reply_draft`). The draft is prepared when the email **arrives**, not when it's opened. Outline-then-expand is an internal two-call chain (`drafting/outline.py`, `drafting/expand.py`); users only see the finished draft.

User-facing draft actions (extension panel → API):

| Action | Endpoint |
|---|---|
| Read the stored draft | `GET /api/emails/{id}` (`replyDraft`) |
| Rewrite in another tone (`professional`/`concise`/`direct`/`warm`) | `POST /api/emails/{id}/expand` `{tone}` |
| Save into Gmail's Drafts folder | `POST /api/emails/{id}/gmail-draft` `{draft?}` |

## Hard rules

- **Never draft for no-reply/automated senders.** Enforced in code (`drafting/outline.py:is_eligible`), not just prompts. Don't weaken it.
- **Never send mail or write to Calendar automatically.** Gmail drafts are created, never sent (`ingestion/drafts.py` has no send path). Calendar writes happen only on an explicit user click (or the opt-in `CALENDAR_AUTO_ADD`).
- **Don't invent facts in drafts** — unknowns become `[placeholders]`.
- `models/schema.py` and `interfaces/README.md` are a frozen shared contract. Changing them means flagging the other tracks.
- Reuse before writing: check for an existing helper first (DRY).

## Where things live

| Area | Folder |
|---|---|
| Gmail ingestion, OAuth, Gmail drafts | `ingestion/` |
| Calendar context + events | `calendaring/` |
| No-reply + categories | `classification/` |
| Importance scoring | `scoring/` |
| Summaries | `summarization/` |
| Outlines, drafts, reply effort | `drafting/` |
| Orchestration, persistence, refresh | `pipeline/` |
| HTTP API | `api/` |
| In-app chat agent | `agent/` |
| LLM provider routing | `llm/` |
| Chrome extension | `extension/` |
| Dashboard | `frontend/` (live) — `valence-frontend/` is an older copy |

Deeper docs: `COMMANDS.md` (runbook), `CONTEXT.md` (summary + schema), `ARCHITECTURE.md`, `PHASES.md`, `extension/README.md`.

## Run and test

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
set -a; source .env; set +a                      # .env is NOT auto-loaded
.venv/bin/python -m ingestion.cli auth           # Gmail OAuth (re-run after scope changes)
.venv/bin/python -m ingestion.cli ingest
.venv/bin/python -m pipeline.cli process
.venv/bin/uvicorn api.main:app --reload --port 8000
.venv/bin/pytest -q                              # always run after code changes
```

Load the extension unpacked from `extension/` in Chrome; point it at the backend in its options page.

## Gotchas

- Gmail scopes: `readonly`, `send`, `compose`. A token minted before `compose` was added triggers re-consent — run `ingestion.cli auth` once. The API returns a 503 telling you so.
- With `LLM_PROVIDER=ollama`, draft prose quality drops; `LLM_PROVIDER_OUTLINE` can route drafting to Anthropic independently.
- Large changes (new route + service + model, shared infra, >3 files): present a plan and get approval first (see `CLAUDE.md`).
