# Notes

Happy with: a PATCH is saved as a note, so every claim has a source, with no special case anywhere.
Would revisit: the extraction rules. They accept only a few English sentence shapes (promised / will send) and miss many real promises on purpose.
Extraction used: hand-written rules; no model was run. Claude Code was used to help build this.
Not verified: the optional Ollama path was tested only with a fake model (Ollama is not installed here).
Not done: POST /notes has no idempotency key, so a retried request stores the note twice.
Not done: the same promise in two notes gives two commitments; they are not merged.
Not done: there is no way to mark a task done, because the service has no evidence of completion.
Simplified: "today" is the UTC date; a "later" note means added later, whatever its noted\_on date.
Simplified: X-User-Id is trusted (no auth); the brief is not paginated.
Known limit: uvicorn --workers can stall requests on Windows, so tests run two separate server processes.
Stretch: the change feed is done; it relies on SQLite's single write lock and would need a redesign on Postgres.
Not verified: macOS. Developed on Windows; the README commands were also run in a Linux container.

