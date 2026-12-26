"""Business rules, one function per use case. Routes call these, and these call the store."""

import base64
import hashlib
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import date

from app import clock, store
from app.errors import ApiError, not_found
from app.extraction import dates, model, rules
from app.schemas import ConfirmBody, CorrectionBody, PatchBody, parse_body

FIELDS = ("promisor", "recipient", "item", "due_date")
MAX_TEXT_LENGTH = 100_000
MAX_KEY_LENGTH = 200
DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE = 100, 500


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
            fields[name] = FieldValue(_plain_value(name, quote), span)
    if sentence.kind == "correction" and not fields:
        return Finding("not_commitment", sentence.span, {}, "no_clear_date")
    return Finding(sentence.kind, sentence.span, fields, sentence.reason)


def _plain_value(name: str, quote: str) -> str:
    """The speaker ("I", "me") is stored as "self"; everything else stays as written."""
    return "self" if name in ("promisor", "recipient") and quote in ("I", "me") else quote


def extract(db_path: str, user_id: str, note_id: str) -> dict:
    """Suggest candidates. Repeating the call returns the same candidates with the same ids."""
    # A model call can be slow, so it happens before the write lock is taken.
    with store.read_transaction(db_path) as conn:
        note = _load_note(conn, user_id, note_id)
        _require_live(note)
    first_time = note["kind"] == "meeting" and note["extracted_at"] is None
    suggestions = model.suggest(note["text"]) if first_time else []

    with store.write_transaction(db_path) as conn:
        note = _load_note(conn, user_id, note_id)
        _require_live(note)  # it may have been revoked while the model was thinking
        findings = []
        if note["kind"] == "meeting":  # edit notes are records of a PATCH, not meetings
            noted_on = date.fromisoformat(note["noted_on"])
            sentences = rules.find_sentences(note["text"])
            sentences = model.merge(note["text"], sentences, suggestions)
            findings = interpret(note["text"], noted_on, sentences)
            if note["extracted_at"] is None:
                _save_candidates(conn, user_id, note_id, findings)
        candidates = [
            _candidate_view(conn, user_id, note, row)
            for row in store.candidates_for_note(conn, user_id, note_id)
        ]
    # A sentence that became a candidate (perhaps through the model) is not listed as rejected.
    taken = {(c["source"]["start"], c["source"]["end"]) for c in candidates}
    rejected = [
        {
            "status": "unknown",
            "reason": finding.reason,
            "source": source_view(note_id, note["text"], finding.span.start, finding.span.end),
        }
        for finding in findings
        if finding.kind == "not_commitment" and (finding.span.start, finding.span.end) not in taken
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
        detail = {"note_id": note_id}
        store.append_change(conn, user_id, "create", "candidate", candidate_id, detail, now)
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


# Commitments


def _load_commitment(conn: sqlite3.Connection, user_id: str, commitment_id: str) -> sqlite3.Row:
    commitment = store.get_commitment(conn, user_id, commitment_id)
    if commitment is None:
        raise not_found()
    return commitment


def _task_view(task: sqlite3.Row, fields: dict) -> dict:
    """The title is built from live values on every read, so it can never be out of date."""
    promisor, recipient = fields["promisor"]["value"], fields["recipient"]["value"]
    other = promisor if recipient == "self" else recipient
    title = " ".join(["Follow up"] + ([f"with {other}"] if other else []))
    if fields["item"]["value"]:
        title += f": {fields['item']['value']}"
    return {"id": task["id"], "status": task["status"], "title": title}


def _commitment_view(
    conn: sqlite3.Connection,
    user_id: str,
    commitment: sqlite3.Row,
    claims: list[sqlite3.Row],
) -> dict:
    """A commitment as its live evidence supports it. With no evidence it is unknown."""
    texts: dict[str, str] = {}

    def source(note_id: str, start: int, end: int) -> dict:
        if note_id not in texts:
            texts[note_id] = store.get_note(conn, user_id, note_id)["text"]
        return source_view(note_id, texts[note_id], start, end)

    fields = dict.fromkeys(FIELDS, UNKNOWN_FIELD)
    for claim in claims:
        evidence = source(claim["note_id"], claim["span_start"], claim["span_end"])
        fields[claim["field"]] = field_view(
            claim["value"], "confirmed", bool(claim["inferred"]), evidence
        )
    promise = None
    if claims:  # no live claims means the original note is revoked
        candidate = store.get_candidate(conn, user_id, commitment["candidate_id"])
        promise = source(candidate["note_id"], candidate["span_start"], candidate["span_end"])
    return {
        "id": commitment["id"],
        "version": commitment["version"],
        "status": "confirmed" if claims else "unknown",
        "source": promise,
        "fields": fields,
        "task": _task_view(store.get_task(conn, user_id, commitment["id"]), fields),
    }


def _read_commitment(conn: sqlite3.Connection, user_id: str, commitment_id: str) -> dict:
    commitment = _load_commitment(conn, user_id, commitment_id)
    claims = store.live_claims(conn, user_id, commitment_id)
    return _commitment_view(conn, user_id, commitment, claims)


# Confirm


def confirm(
    db_path: str, user_id: str, candidate_id: str, key: str | None, raw_body: bytes
) -> tuple[dict, bool]:
    """Turn a candidate into one commitment and one task. Return (commitment, was_replayed).

    Everything happens in one write transaction, so two requests can never both see
    "not confirmed yet". The key is checked before the body is validated: a reused key with
    a different body is a conflict, however bad that body is.
    """
    if key is None or not key.strip() or len(key) > MAX_KEY_LENGTH:
        raise ApiError(
            400, "missing_idempotency_key", "Send an Idempotency-Key of 1 to 200 characters."
        )
    request_hash = _request_hash(candidate_id, raw_body)
    with store.write_transaction(db_path) as conn:
        used = store.get_idempotency_key(conn, user_id, key)
        if used is not None:
            if used["request_hash"] != request_hash:
                raise ApiError(
                    409, "idempotency_conflict", "This key was used for a different request."
                )
            return _read_commitment(conn, user_id, used["commitment_id"]), True
        candidate = store.get_candidate(conn, user_id, candidate_id)
        if candidate is None:
            raise not_found()
        _require_live(_load_note(conn, user_id, candidate["note_id"]))
        commitment_id = _create_commitment(conn, user_id, candidate, key, request_hash, raw_body)
        return _read_commitment(conn, user_id, commitment_id), False


def _request_hash(candidate_id: str, raw_body: bytes) -> str:
    """A fingerprint of the request. Key order and spacing in the JSON do not matter."""
    try:
        body = json.loads(raw_body) if raw_body.strip() else {}
        canonical = json.dumps([candidate_id, body], sort_keys=True)
    except (ValueError, RecursionError):
        canonical = json.dumps([candidate_id, "not json", raw_body.hex()])
    return hashlib.sha256(canonical.encode()).hexdigest()


def _create_commitment(
    conn: sqlite3.Connection,
    user_id: str,
    candidate: sqlite3.Row,
    key: str,
    request_hash: str,
    raw_body: bytes,
) -> str:
    seen = parse_body(ConfirmBody, raw_body if raw_body.strip() else b"{}")
    if candidate["kind"] != "commitment":
        raise ApiError(409, "not_a_commitment", "A correction is applied, not confirmed.")
    found = {row["field"]: row for row in store.candidate_fields(conn, user_id, candidate["id"])}
    for name, value in seen.model_dump(exclude_unset=True).items():
        if value != (found[name]["value"] if name in found else None):
            raise ApiError(
                409, "candidate_mismatch", "The body differs from the candidate. Use PATCH."
            )
    existing = store.commitment_for_candidate(conn, user_id, candidate["id"])
    if existing is not None:
        raise ApiError(
            409,
            "already_confirmed",
            "This candidate is already confirmed.",
            extra={"commitment_id": existing["id"]},
        )
    commitment_id, task_id, now = new_id("com"), new_id("task"), clock.now()
    store.insert_commitment(
        conn, commitment_id, user_id, candidate["id"], candidate["note_id"], now
    )
    for name, row in found.items():
        store.insert_claim(
            conn, commitment_id, user_id, name, 1, row["value"], "confirm",
            candidate["note_id"], row["span_start"], row["span_end"], row["inferred"],
        )  # fmt: skip
    store.insert_task(conn, task_id, user_id, commitment_id, now)
    store.insert_idempotency_key(conn, user_id, key, request_hash, commitment_id, task_id, now)
    detail = {"version": 1, "candidate_id": candidate["id"], "task_id": task_id}
    store.append_change(conn, user_id, "confirm", "commitment", commitment_id, detail, now)
    return commitment_id


def get_commitment(db_path: str, user_id: str, commitment_id: str) -> dict:
    """One commitment, to read its version before editing."""
    with store.read_transaction(db_path) as conn:
        return _read_commitment(conn, user_id, commitment_id)


# Changing fields


def _expected_version(if_match: str | None) -> int:
    """The version the caller read. "*" and weak tags do not say which one, so they are refused."""
    if if_match is None:
        raise ApiError(428, "missing_if_match", "Send the version you read in If-Match.")
    match = re.fullmatch(r'"([0-9]{1,18})"|([0-9]{1,18})', if_match.strip())
    if match is None:
        raise ApiError(400, "bad_if_match", 'If-Match must look like "3".')
    return int(match.group(1) or match.group(2))


def _claim_next_version(
    conn: sqlite3.Connection, user_id: str, commitment_id: str, expected_version: int
) -> tuple[sqlite3.Row, int]:
    """The one gate every field change goes through: ownership, live source, unchanged version.

    Raising anywhere in the caller's transaction also undoes the version bump.
    """
    commitment = _load_commitment(conn, user_id, commitment_id)
    origin = _load_note(conn, user_id, commitment["origin_note_id"])
    _require_live(origin)
    if not store.bump_version(conn, user_id, commitment_id, expected_version):
        raise ApiError(412, "stale_version", "The commitment has changed. Read it again.")
    return origin, expected_version + 1


def _edit_note(raw_body: bytes) -> tuple[str, dict[str, FieldValue]]:
    """Write a PATCH down as a note, so that typed values have a source like any other."""
    changes = parse_body(PatchBody, raw_body).model_dump(exclude_unset=True)
    if not changes:
        raise ApiError(422, "invalid_body", "Name at least one field to change.")
    text, fields = "", {}
    for name, value in changes.items():
        if value is None:
            raise ApiError(422, "invalid_body", "A field cannot be set to null.")
        check_text(value)
        if name == "due_date":
            parse_iso_date(value)
        text += ("\n" if text else "") + f"{name}: "
        span = rules.Span(len(text), len(text) + len(value))
        fields[name] = FieldValue(_plain_value(name, value), span)
        text += value
    check_text(text)
    return text, fields


def patch_commitment(
    db_path: str, user_id: str, commitment_id: str, if_match: str | None, raw_body: bytes
) -> dict:
    """Edit fields directly. A stale version changes nothing at all, not even the edit note."""
    expected = _expected_version(if_match)
    text, fields = _edit_note(raw_body)
    with store.write_transaction(db_path) as conn:
        _, version = _claim_next_version(conn, user_id, commitment_id, expected)
        note_id = _save_note(conn, user_id, "user_edit", text, clock.today().isoformat())
        _append_claims(conn, user_id, commitment_id, version, "edit", note_id, fields)
        return _read_commitment(conn, user_id, commitment_id)


def apply_correction(
    db_path: str, user_id: str, commitment_id: str, if_match: str | None, raw_body: bytes
) -> dict:
    """Replace one field with what a later note says. The user picks the commitment and field."""
    expected = _expected_version(if_match)
    body = parse_body(CorrectionBody, raw_body)
    with store.write_transaction(db_path) as conn:
        origin, version = _claim_next_version(conn, user_id, commitment_id, expected)
        candidate = store.get_candidate(conn, user_id, body.candidate_id)
        if candidate is None:
            raise not_found()
        if candidate["kind"] != "correction":
            raise ApiError(422, "not_a_correction", "That candidate is not a correction.")
        note = _load_note(conn, user_id, candidate["note_id"])
        _require_live(note)
        if note["seq"] <= origin["seq"]:
            raise ApiError(422, "not_a_later_note", "A correction must come from a later note.")
        found = {
            row["field"]: row for row in store.candidate_fields(conn, user_id, candidate["id"])
        }
        row = found.get(body.field)
        if row is None:
            raise ApiError(422, "field_not_in_candidate", "The correction does not change that.")
        span = rules.Span(row["span_start"], row["span_end"])
        fields = {body.field: FieldValue(row["value"], span, bool(row["inferred"]))}
        _append_claims(conn, user_id, commitment_id, version, "correction", note["id"], fields)
        return _read_commitment(conn, user_id, commitment_id)


def _append_claims(
    conn: sqlite3.Connection,
    user_id: str,
    commitment_id: str,
    version: int,
    origin: str,
    note_id: str,
    fields: dict[str, FieldValue],
) -> None:
    """Add new values beside the old ones, and record the change."""
    for name, found in fields.items():
        store.insert_claim(
            conn, commitment_id, user_id, name, version, found.value, origin,
            note_id, found.span.start, found.span.end, found.inferred,
        )  # fmt: skip
    detail = {"version": version, "fields": list(fields), "note_id": note_id}
    store.append_change(conn, user_id, "correct", "commitment", commitment_id, detail, clock.now())


# Brief and revoke


def brief(db_path: str, user_id: str, on: str | None) -> dict:
    """The confirmed commitments as they stand now. `on` only changes how timing is worded."""
    day = parse_iso_date(on) if on is not None else clock.today()
    with store.read_transaction(db_path) as conn:
        claims: dict[str, list[sqlite3.Row]] = {}
        for claim in store.live_claims(conn, user_id):
            claims.setdefault(claim["commitment_id"], []).append(claim)
        lines = []
        for commitment_id, live in claims.items():
            commitment = store.get_commitment(conn, user_id, commitment_id)
            line = _commitment_view(conn, user_id, commitment, live)
            due = line["fields"]["due_date"]["value"]
            lines.append({**line, "timing": _timing(due, day), "text": _line_text(line["fields"])})
    return {"date": day.isoformat(), "lines": lines}


def _timing(due: str | None, day: date) -> str:
    if due is None:
        return "no_due_date"
    due_day = date.fromisoformat(due)
    if due_day == day:
        return "due_today"
    return "past_due" if due_day < day else "upcoming"


def _line_text(fields: dict) -> str:
    """A readable sentence, built from live values on every read and never stored."""
    promisor, recipient, item, due = (fields[name]["value"] for name in FIELDS)
    promisor = "You" if promisor == "self" else promisor
    recipient = "you" if recipient == "self" else recipient
    text = f"{promisor or 'Someone'} promised {recipient or 'someone'}: {item or 'unknown item'}"
    if due is None:
        return f"{text} (due date unknown)"
    inferred = ", year inferred" if fields["due_date"]["inferred"] else ""
    return f"{text} (due {due}{inferred})"


def revoke(db_path: str, user_id: str, note_id: str) -> dict:
    """Revoke a note for good. Safe to repeat: only the first call changes anything.

    Nothing is deleted. Claims from the note stop counting because every read skips them.
    """
    with store.write_transaction(db_path) as conn:
        note = _load_note(conn, user_id, note_id)
        if note["revoked_at"] is not None:
            return {"id": note_id, "revoked_at": note["revoked_at"]}
        now = clock.now()
        store.revoke_note(conn, user_id, note_id, now)
        touched = store.bump_commitments_citing(conn, user_id, note_id)
        detail = {"commitments": [dict(row) for row in touched]}
        store.append_change(conn, user_id, "revoke", "note", note_id, detail, now)
    return {"id": note_id, "revoked_at": now}


# Change feed


def changes(db_path: str, user_id: str, after: str | None, limit: str | None) -> dict:
    """This user's committed changes after a cursor, in order.

    Nothing can be missed: a change number is taken while holding SQLite's only write lock and
    that lock is kept until commit, so numbers become visible in exactly their order.
    """
    seq = 0 if after is None else _decode_cursor(after)
    size = DEFAULT_PAGE_SIZE if limit is None else _page_size(limit)
    with store.read_transaction(db_path) as conn:
        if seq > store.newest_change(conn, user_id):
            raise ApiError(400, "bad_cursor", "That cursor is not from this feed.")
        rows = store.changes_after(conn, user_id, seq, size + 1)
    page = rows[:size]
    entries = [
        {
            "type": row["type"],
            "entity": row["entity"],
            "entity_id": row["entity_id"],
            "detail": json.loads(row["detail"]),
            "at": row["created_at"],
        }
        for row in page
    ]
    last = page[-1]["seq"] if page else seq  # with nothing new, the cursor stays where it is
    return {"changes": entries, "next_cursor": _encode_cursor(last), "has_more": len(rows) > size}


def _encode_cursor(seq: int) -> str:
    return base64.urlsafe_b64encode(f"v1:{seq}".encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> int:
    """Accept only cursors in exactly the form this service writes them."""
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
        match = re.fullmatch(r"v1:([0-9]{1,18})", text)
        if match and _encode_cursor(int(match.group(1))) == cursor:
            return int(match.group(1))
    except ValueError:
        pass
    raise ApiError(400, "bad_cursor", "That cursor is not from this feed.")


def _page_size(limit: str) -> int:
    if re.fullmatch(r"[0-9]{1,3}", limit) and 1 <= int(limit) <= MAX_PAGE_SIZE:
        return int(limit)
    raise ApiError(422, "invalid_limit", "limit must be a number from 1 to 500.")
