# Notes

- **Happy with:** Whenever someone edits a field, the edit is saved as a small note. This means no value can appear in the brief without a source, even one entered manually.
- **Would revisit:** The extraction rules handle only a few sentence patterns, and I'd extend them using more realistic notes. I found that "Hopefully I will send..." was treated as a definite promise by someone named "Hopefully I". I wrote failing tests to reproduce it before fixing it.
- **Tools:** Python, FastAPI and SQLite, developed with Claude Code as a coding assistant. I tested the extraction rules and fixed two bugs in them. Extraction uses handwritten rules, and no AI model was run.
- **Different from the PDF:** Revoke takes no `If-Match`, because it acts on a note and is safe to repeat. It still raises the version of affected commitments.
- **Stretch:** The change feed is done. It relies on SQLite's single write lock and would need a redesign on Postgres.
- **Not done:** `POST /notes` has no idempotency key, so a retried request stores the note twice.
- **Not done:** The same promise in two notes gives two commitments; they are not merged.
- **Not done:** There is no way to mark a task done, because the service has no evidence of completion.
- **Simplified:** "Today" is the UTC date. A "later" note means one added later, whatever its `noted_on` date.
- **Simplified:** `X-User-Id` is trusted (no auth), and the brief is not paginated.
- **Known limit:** `uvicorn --workers` can stall requests on Windows, so tests run two separate server processes.
- **Not verified:** The optional Ollama path was tested only with a fake model.
- **Not verified:** macOS. Developed on Windows; the README commands were also run in a Linux container.
