# NILE commitments service

A small HTTP service that turns a meeting note into a commitment the user has confirmed.
Every value points to the exact characters of a note it came from, and nothing is real until the
user confirms it. Retries, racing edits, corrections, revocation and other users' requests are
handled by database transactions and constraints.

## Requirements

Python 3.11 or newer. No other services, no network access at run time, no API keys.

## Setup, run, test

Run these from the repository folder.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --port 8000
```

In a second PowerShell window:

```powershell
.\.venv\Scripts\python.exe scripts/demo.py
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
```

**macOS / Linux** (checked on Linux; not run on macOS)

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:create_app --factory --port 8000
```

In a second terminal:

```bash
.venv/bin/python scripts/demo.py
.venv/bin/python -m pytest
.venv/bin/python -m ruff check .
```

Data is stored in `nile.db` in the current folder. Set the `NILE_DB` environment variable to use
another file.

**Do not add `--workers` on Windows.** Uvicorn's workers share one listening socket there, and a
worker can block inside `accept()` and stall its requests until another connection arrives. To
run two processes, start two servers on two ports with the same `NILE_DB`; the race tests do that.

## The example note

`I promised Priya the roadmap by 24 December. We may discuss pricing next week.`

| Step | Result |
|---|---|
| `POST /notes` | The text is stored unchanged and gets an id. |
| `POST /notes/{id}/extract` | One candidate: promisor `I` (0–1, stored as `self`), recipient `Priya` (11–16), item `roadmap` (21–28), due date `24 December` (32–43). The second sentence (45–78) is listed as not a commitment: `hedged`. |
| `POST /candidates/{id}/confirm` with `Idempotency-Key` | One commitment and one task. |
| `GET /brief` | One line: "You promised Priya: roadmap", with a source for every field. |

Spans are Python string positions (Unicode code points), start included and end excluded, so
`text[start:end]` is exactly the quote. `scripts/demo.py` runs this story, then corrects the date,
tries a stale edit and revokes the note.

**How to write a correction.** Post a later note that starts with `Correction:` or `Update:`, for
example `Correction: Priya's roadmap is now due 28 December.` The words `is due`, `due date is` and
`moved to` also work, as do `item is now ...` and `recipient is now ...`. Extract it, then send its
`candidate_id` and the field name to `POST /commitments/{id}/corrections`. Corrections written in
other ways are not recognised; use `PATCH` for those.

## Endpoints

Every request needs an `X-User-Id` header (401 without it). There is no login: the header is
trusted, as the assignment asks for no auth. Errors look like
`{"error": {"code": "...", "message": "..."}}`.

| Endpoint | Success | Errors |
|---|---|---|
| `POST /notes` `{"text", "noted_on"?}` | 201 | 422 |
| `GET /notes/{id}` | 200 | 404 |
| `POST /notes/{id}/extract` | 200 | 404, 409 |
| `POST /candidates/{id}/confirm` | 201; 200 with `Idempotency-Replayed: true` | 400, 404, 409, 422 |
| `GET /commitments/{id}` | 200 with `ETag` | 404 |
| `PATCH /commitments/{id}` `{"due_date": "2026-12-28"}` with `If-Match` | 200 with `ETag` | 400, 404, 409, **412**, 422, 428 |
| `POST /commitments/{id}/corrections` `{"candidate_id", "field"}` with `If-Match` | 200 with `ETag` | as PATCH |
| `GET /brief?date=YYYY-MM-DD` | 200 | 422 |
| `POST /notes/{id}/revoke` | 200, also when repeated | 404 |
| `GET /changes?after=<cursor>&limit=` | 200 | 400 bad cursor, 422 bad limit |

`GET /commitments/{id}` and `GET /notes/{id}` are two small additions the assignment does not
list: one is needed to read a version for `If-Match`, the other to check a source. Every endpoint
answers 503 with `Retry-After` if the database stays locked for 10 seconds.

## Invariants and their tests

| Invariant | Test |
|---|---|
| 1. Extraction never creates a commitment | `test_extraction.py::test_extraction_never_confirms`, `test_provenance.py::test_brief_is_empty_until_something_is_confirmed` |
| 2. One confirm, one commitment; conflicting body is 409 | `test_confirm_race.py::test_same_key_race`, `test_confirm.py::test_same_key_with_a_different_body_is_409` |
| 3. Every claim has a source | `test_provenance.py::test_brief_line_names_the_source_of_every_fact` |
| 4. Honest status | `test_provenance.py::test_drafting_or_sending_is_never_reported_as_done`, `test_provenance.py::test_unknown_field_has_no_source_in_the_brief` |
| 5. Revoke really hides | `test_revoke.py::test_revoking_the_original_removes_the_line_though_a_correction_lives` |
| 6. A correction supersedes one field | `test_provenance.py::test_correction_replaces_one_field` |
| 7. No lost updates; stale write is 412 | `test_stale_write.py::test_stale_version_is_412_and_changes_nothing`, `::test_parallel_edits_of_one_version_have_one_winner` |
| 8. Notes are untrusted input | `test_untrusted_notes.py::test_hostile_note_changes_no_state` |
| 9. Cross-user isolation | `test_isolation.py::test_other_users_record_looks_exactly_like_a_missing_one`, `::test_every_record_lookup_is_scoped_to_its_user` |

## Optional open-weight model (stretch)

Extraction uses hand-written rules by default. To also ask a local open-weight model (for example
Qwen, Gemma or Llama) through [Ollama](https://ollama.com), set two variables before starting the
server. PowerShell: `$env:EXTRACTOR="ollama"; $env:OLLAMA_MODEL="qwen3"`. Bash:
`EXTRACTOR=ollama OLLAMA_MODEL=qwen3 <start command>`.

The model may only suggest quotes. The code finds each quote in the note, computes the span and
parses the date, and drops anything that is not there. It can add a candidate only for a sentence
the rules could not read, never for one they call hedged, negated, a question or conditional. Any
failure falls back to the rules. The address is fixed to `127.0.0.1`, and model names containing
`cloud` are refused. **This path has been tested only against a fake model server**
(`tests/test_model_extraction.py`), not a real Ollama.

## Change feed (stretch)

`GET /changes` returns the caller's committed changes (`create`, `confirm`, `correct`, `revoke`) in
order, with an opaque `next_cursor` to pass back as `after`. It holds ids, field names and versions
but no fact values, so a revoked fact cannot leak through it. Tests:
`test_changes.py::test_slow_writer_cannot_be_overtaken` and
`::test_polling_client_collects_every_change_in_order`.

Run only the tests that race real server processes with `-m race`.

## Decisions a reader needs

- **The brief shows all confirmed commitments as they stand today**, not only those due today.
  Otherwise correcting a date to next week would hide the line. Each line has a `timing`:
  `past_due`, `due_today`, `upcoming` or `no_due_date`. `?date=` changes only `timing`.
- **A date without a year** uses the year of the note (`noted_on`), or the next year if that would
  be more than 183 days in the past. The field is marked `inferred: true`.
- **Vague dates stay `unknown`**: "next week", "Friday", "12/01", "31 February".
- **A PATCH is saved as a note** of kind `user_edit` (for example `due_date: 2026-12-28`), so typed
  values have a source too. A rejected PATCH saves no note.
- **A line lives only while its original note is live.** If only a correction is revoked, the field
  falls back to the newest value whose note is still live.
- **Revoke takes no `If-Match`** although "every writer" works with versions: it targets a note,
  is one-way and safe to repeat. It does raise the version of every commitment it touches, so an
  edit based on the older view gets 412.
- **A confirmed candidate cannot be confirmed again** with a new key (409 `already_confirmed`).
- **After revoke**, a commitment read by id, or replayed by key, has status `unknown` and no values.

More on the design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Limits: [NOTES.md](NOTES.md).
