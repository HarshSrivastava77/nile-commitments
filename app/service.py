"""Business rules, one function per use case. Routes call these, and these call the store."""

import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import date

from app import clock, store
from app.errors import ApiError, not_found
from app.extraction import dates, rules

FIELDS = ("promisor", "recipient", "item", "due_date")
MAX_TEXT_LENGTH = 100_000


@dataclass(frozen=True)
class FieldValue:
    """A value and the place in the note it was cut from."""

    value: str
    span: rules.Span
    inferred: bool = False


@dataclass(frozen=True)
class Finding:
    """A sentence turned into values: a candidate, or a reason why it is not one."""

    kind: str
    span: rules.Span
    fields: dict[str, FieldValue]
    reason: str = ""


def new_id(prefix: str) -> str:
    """A random id, so ids reveal nothing about other users."""
    return f"{prefix}_{secrets.token_hex(8)}"


def check_text(text: str) -> None:
    """Refuse text we could not store exactly. The text itself is never altered."""
    if not text.strip():
        raise ApiError(422, "blank_text", "The text is blank.")
    if len(text) > MAX_TEXT_LENGTH:
        raise ApiError(422, "text_too_long", "The text is over 100,000 characters.")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiError(422, "invalid_unicode", "The text is not valid Unicode.") from None


def parse_iso_date(value: str) -> date:
    """Accept only YYYY-MM-DD."""
    if re.fullmatch(dates.ISO_DATE, value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ApiError(422, "invalid_date", "Dates must be real dates written as YYYY-MM-DD.")


def source_view(note_id: str, text: str, start: int, end: int) -> dict:
    """Where a fact came from. The quote is sliced in Python: SQL stops at a null character."""
    return {"note_id": note_id, "start": start, "end": end, "quote": text[start:end]}


def field_view(value: str | None, status: str, inferred: bool, source: dict | None) -> dict:
    """The one shape every field has, in candidates, commitments and the brief."""
    return {"value": value, "status": status, "inferred": inferred, "source": source}


UNKNOWN_FIELD = field_view(None, "unknown", False, None)


# Notes


def create_note(db_path: str, user_id: str, text: str, noted_on: str | None) -> dict:
    """Store the note exactly as received."""
    check_text(text)
    day = parse_iso_date(noted_on) if noted_on is not None else clock.today()
    with store.write_transaction(db_path) as conn:
        note_id = _save_note(conn, user_id, "meeting", text, day.isoformat())
    return {"id": note_id}


def _save_note(conn: sqlite3.Connection, user_id: str, kind: str, text: str, noted_on: str) -> str:
    note_id, now = new_id("note"), clock.now()
    store.insert_note(conn, note_id, user_id, kind, text, noted_on, now)
    store.append_change(conn, user_id, "create", "note", note_id, {}, now)
    return note_id


def _load_note(conn: sqlite3.Connection, user_id: str, note_id: str) -> sqlite3.Row:
    note = store.get_note(conn, user_id, note_id)
    if note is None:
        raise not_found()
    return note


def _require_live(note: sqlite3.Row) -> None:
    if note["revoked_at"] is not None:
        raise ApiError(409, "note_revoked", "The source note has been revoked.")


def get_note(db_path: str, user_id: str, note_id: str) -> dict:
    """The raw note, for checking a source."""
    with store.read_transaction(db_path) as conn:
        note = _load_note(conn, user_id, note_id)
    keys = ("id", "kind", "text", "noted_on", "created_at", "revoked_at")
    return {key: note[key] for key in keys}


# Extraction


def interpret(text: str, noted_on: date, sentences: list[rules.Sentence]) -> list[Finding]:
    """Cut each value out of the note, so a value that is not in the note cannot exist."""
    return [_interpret_sentence(text, noted_on, sentence) for sentence in sentences]


def _interpret_sentence(text: str, noted_on: date, sentence: rules.Sentence) -> Finding:
    fields = {}
    for name, span in sentence.fields.items():
        quote = text[span.start : span.end]
        if name == "due_date":
            parsed = dates.parse_due_date(quote, noted_on)
            if parsed:  # otherwise the date stays unknown
                fields[name] = FieldValue(parsed[0], span, parsed[1])
        else:
            is_self = name != "item" and quote in ("I", "me")
            fields[name] = FieldValue("self" if is_self else quote, span)
    if sentence.kind == "correction" and not fields:
        return Finding("not_commitment", sentence.span, {}, "no_clear_date")
    return Finding(sentence.kind, sentence.span, fields, sentence.reason)


def extract(db_path: str, user_id: str, note_id: str) -> dict:
    """Suggest candidates. Repeating the call returns the same candidates with the same ids."""
    with store.write_transaction(db_path) as conn:
        note = _load_note(conn, user_id, note_id)
        _require_live(note)
        findings = []
        if note["kind"] == "meeting":  # edit notes are records of a PATCH, not meetings
            noted_on = date.fromisoformat(note["noted_on"])
            findings = interpret(note["text"], noted_on, rules.find_sentences(note["text"]))
            if note["extracted_at"] is None:
                _save_candidates(conn, user_id, note_id, findings)
        candidates = [
            _candidate_view(conn, user_id, note, row)
            for row in store.candidates_for_note(conn, user_id, note_id)
        ]
    rejected = [
        {
            "status": "unknown",
            "reason": finding.reason,
            "source": source_view(note_id, note["text"], finding.span.start, finding.span.end),
        }
        for finding in findings
        if finding.kind == "not_commitment"
    ]
    return {"note_id": note_id, "candidates": candidates, "not_commitments": rejected}


def _save_candidates(
    conn: sqlite3.Connection, user_id: str, note_id: str, findings: list[Finding]
) -> None:
    now = clock.now()
    for finding in findings:
        if finding.kind == "not_commitment":
            continue
        candidate_id = new_id("cand")
        store.insert_candidate(
            conn, candidate_id, user_id, note_id, finding.kind,
            finding.span.start, finding.span.end,
        )  # fmt: skip
        for name, found in finding.fields.items():
            store.insert_candidate_field(
                conn, candidate_id, name, found.value,
                found.span.start, found.span.end, found.inferred,
            )  # fmt: skip
        store.append_change(conn, user_id, "create", "candidate", candidate_id, {}, now)
    store.mark_extracted(conn, user_id, note_id, now)


def _candidate_view(
    conn: sqlite3.Connection, user_id: str, note: sqlite3.Row, candidate: sqlite3.Row
) -> dict:
    found = {
        row["field"]: field_view(
            row["value"],
            "candidate",
            bool(row["inferred"]),
            source_view(note["id"], note["text"], row["span_start"], row["span_end"]),
        )
        for row in store.candidate_fields(conn, user_id, candidate["id"])
    }
    # A correction holds only what it changes. A commitment always lists all four fields.
    names = FIELDS if candidate["kind"] == "commitment" else [n for n in FIELDS if n in found]
    return {
        "id": candidate["id"],
        "kind": candidate["kind"],
        "source": source_view(
            note["id"], note["text"], candidate["span_start"], candidate["span_end"]
        ),
        "fields": {name: found.get(name, UNKNOWN_FIELD) for name in names},
    }
