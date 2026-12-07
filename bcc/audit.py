"""Append-only audit log with a hash chain.

Each entry stores the sha256 of the previous entry, so editing or deleting a
past line breaks verification from that point on. Entries describe actions
(identity check passed/failed, case data shown, interview booked, handoff),
never the secret values involved: no verification codes, no birth dates.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64
FORBIDDEN_KEYS = {"code", "otp", "dob", "birth_date", "ssn", "password"}


def _digest(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._last = GENESIS
        if self.path.exists():
            lines = [l for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]
            if lines:
                self._last = json.loads(lines[-1])["hash"]

    def record(self, event: str, **details) -> dict:
        bad = FORBIDDEN_KEYS & set(details)
        if bad:
            raise ValueError(f"audit entries must not carry secrets: {sorted(bad)}")
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 "event": event, **details, "prev": self._last}
        entry["hash"] = _digest(entry)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._last = entry["hash"]
        return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]


def verify_chain(path: Path) -> tuple[bool, int | None]:
    """-> (ok, index of the first bad entry or None)."""
    prev = GENESIS
    lines = [l for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    for i, line in enumerate(lines):
        entry = json.loads(line)
        if entry.get("prev") != prev or entry.get("hash") != _digest(entry):
            return False, i
        prev = entry["hash"]
    return True, None
