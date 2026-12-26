"""Run the whole story against a running server and print each step.

Usage: python scripts/demo.py [base_url]   (default http://127.0.0.1:8000)
"""

import sys
import uuid

import httpx

EXAMPLE = "I promised Priya the roadmap by 24 December. We may discuss pricing next week."
CORRECTION = "Correction: Priya's roadmap is now due 28 December."


def main(base_url: str) -> None:
    user = f"demo-{uuid.uuid4().hex[:8]}"  # a fresh synthetic user, so the demo can be repeated
    client = httpx.Client(base_url=base_url, headers={"X-User-Id": user}, timeout=30)

    def call(step: str, method: str, url: str, expect: int, **kwargs) -> dict:
        response = client.request(method, url, **kwargs)
        print(f"\n== {step}\n{method} {url} -> {response.status_code}")
        if response.status_code != expect:
            sys.exit(f"Expected {expect}, got {response.status_code}: {response.text}")
        return response.json()

    note = call(
        "Store the note", "POST", "/notes", 201, json={"text": EXAMPLE, "noted_on": "2026-12-01"}
    )
    found = call("Extract candidates", "POST", f"/notes/{note['id']}/extract", 200)
    candidate = found["candidates"][0]
    for name, field in candidate["fields"].items():
        print(f"   {name}: {field['value']!r} from {field['source']['quote']!r}")
    for rejected in found["not_commitments"]:
        print(f"   not a commitment ({rejected['reason']}): {rejected['source']['quote']!r}")

    confirm = f"/candidates/{candidate['id']}/confirm"
    key = {"Idempotency-Key": "demo-key"}
    first = call("Confirm it", "POST", confirm, 201, headers=key)
    again = call("Repeat the confirm (a retry)", "POST", confirm, 200, headers=key)
    print(f"   same commitment: {first['id'] == again['id']}")

    later = call(
        "Store a later note", "POST", "/notes", 201,
        json={"text": CORRECTION, "noted_on": "2026-12-02"},
    )  # fmt: skip
    fix = call("Extract it", "POST", f"/notes/{later['id']}/extract", 200)["candidates"][0]
    commitment = f"/commitments/{first['id']}"
    call(
        "Apply the correction", "POST", f"{commitment}/corrections", 200,
        headers={"If-Match": '"1"'}, json={"candidate_id": fix["id"], "field": "due_date"},
    )  # fmt: skip
    call(
        "Try an edit with the old version", "PATCH", commitment, 412,
        headers={"If-Match": '"1"'}, json={"due_date": "2026-12-31"},
    )  # fmt: skip

    line = call("Read the brief", "GET", "/brief", 200)["lines"][0]
    print(f"   {line['text']} [{line['status']}, {line['timing']}]")
    for name, field in line["fields"].items():
        print(f"   {name} <- {field['source']['quote']!r} in {field['source']['note_id']}")

    call("Revoke the original note", "POST", f"/notes/{note['id']}/revoke", 200)
    lines = call("Read the brief again", "GET", "/brief", 200)["lines"]
    print(f"   lines: {lines}")
    if lines:
        sys.exit("The revoked promise is still visible.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000")
