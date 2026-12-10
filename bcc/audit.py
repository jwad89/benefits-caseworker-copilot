"""Append-only audit log with a keyed hash chain.

Each entry stores the hash of the previous entry and its own position, and the
hash is an HMAC-SHA256 under a key that lives outside the repository. Editing,
removing or re-linking a past line fails verification unless the editor also
holds the key. Entries describe actions (identity check passed/failed, case
data shown, interview booked, handoff), never the secret values involved: no
verification codes, no birth dates.

What the chain cannot see by itself is a cut tail, an older copy of the same
log, or another log written under the same key put in its place: each of those
still links. `head()` returns the count and last hash; keep that somewhere the app
cannot rewrite (write-once storage, a SIEM) and pass it to `verify_chain`.

    python -m bcc.audit head   audit/inbox.jsonl
    python -m bcc.audit verify audit/inbox.jsonl [--count N --hash HEX]

Limits, stated plainly: the key sits on the same machine as the app in this
demo, so this stops someone who can write the log but cannot read the key. A
pilot keeps the key in a secrets manager and ships the head off the machine.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GENESIS = "0" * 64
ALG = "hmac-sha256"
FORBIDDEN_KEYS = {"code", "otp", "dob", "birth_date", "ssn", "password"}
CHAIN_FIELDS = {"alg", "seq", "prev", "hash", "ts", "event"}
_THREAD_LOCK = threading.Lock()


class AuditKeyError(RuntimeError):
    pass


def _default_key_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(base) / "benefits-caseworker-copilot" / "audit.key"


def load_key() -> bytes:
    """The chain key: BCC_AUDIT_KEY (hex, 32 bytes or more), else a key file outside the repository.

    The file is BCC_AUDIT_KEY_FILE or a per-user state folder, created on first use. A key inside
    the repository is refused: it would be one `git add` away from being published."""
    raw = os.environ.get("BCC_AUDIT_KEY")
    if raw is not None:
        try:
            key = bytes.fromhex(raw.strip())
        except ValueError:
            raise AuditKeyError("BCC_AUDIT_KEY must be hex") from None
        if len(key) < 32:
            raise AuditKeyError("BCC_AUDIT_KEY must be at least 32 bytes (64 hex characters)")
        return key
    path = Path(os.environ.get("BCC_AUDIT_KEY_FILE") or _default_key_file()).resolve()
    if path == ROOT or ROOT in path.parents:
        raise AuditKeyError("the audit key file must live outside the repository")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass                                  # another process created it first: read theirs
        else:
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(secrets.token_hex(32))
    try:
        key = bytes.fromhex(path.read_text(encoding="ascii").strip())
    except ValueError:
        raise AuditKeyError(f"the audit key file is not hex: {path.name}") from None
    if len(key) < 32:
        raise AuditKeyError(f"the audit key file is too short: {path.name}")
    return key


def _digest(entry: dict, key: bytes) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hmac.new(key, json.dumps(body, sort_keys=True, ensure_ascii=False).encode(), hashlib.sha256).hexdigest()


class _FileLock:
    """One writer at a time across threads and processes (a lock file beside the log)."""

    def __init__(self, path: Path):
        self.path = Path(str(path) + ".lock")

    def __enter__(self):
        _THREAD_LOCK.acquire()
        try:
            self._f = open(self.path, "a+b")
            if os.name == "nt":
                import msvcrt
                self._f.seek(0)
                msvcrt.locking(self._f.fileno(), msvcrt.LK_LOCK, 1)   # retries for about 10 s, then raises
            else:
                import fcntl
                fcntl.flock(self._f.fileno(), fcntl.LOCK_EX)
        except BaseException:
            _THREAD_LOCK.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self._f.seek(0)
                msvcrt.locking(self._f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._f.fileno(), fcntl.LOCK_UN)
            self._f.close()
        finally:
            _THREAD_LOCK.release()


def _keyed(line: bytes) -> dict | None:
    """The line as a keyed entry, or None for a torn, foreign or pre-key line."""
    try:
        entry = json.loads(line.decode("utf-8"))
    except ValueError:
        return None
    ok = (isinstance(entry, dict) and entry.get("alg") == ALG and isinstance(entry.get("seq"), int)
          and isinstance(entry.get("hash"), str))
    return entry if ok else None


def _last_entry(path: Path) -> dict | None:
    """The last keyed entry in the log, read from the end of the file.

    A torn last line (a crash mid-write) or a stray line is skipped, so the log can still be written
    to. It is not hidden: `verify_chain` reports the first line that does not belong."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        data = b""
        while size > 0:
            step = min(65536, size)
            size -= step
            f.seek(size)
            data = f.read(step) + data
            lines = data.split(b"\n")
            for line in reversed(lines[1:] if size else lines):   # lines[0] may be cut by the read window
                entry = _keyed(line) if line.strip() else None
                if entry is not None:
                    return entry
    return None


def _ends_mid_line(path: Path) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return False
    with open(path, "rb") as f:
        f.seek(-1, os.SEEK_END)
        return f.read(1) != b"\n"


class AuditLog:
    def __init__(self, path: Path, key: bytes | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._key = key if key is not None else load_key()
        with _FileLock(self.path):
            has_lines = self.path.exists() and self.path.stat().st_size > 0
            if has_lines and _last_entry(self.path) is None:   # no keyed entry anywhere: a pre-key log
                self._set_aside_unkeyed()

    def _set_aside_unkeyed(self) -> None:
        """A log written before the chain was keyed cannot be extended honestly: keep it, start again."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        kept = self.path.with_name(f"{self.path.name}.unkeyed-{stamp}")
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        os.replace(self.path, kept)
        self._append("chain_start", {"previous_log": kept.name, "previous_log_sha256": digest})

    def _append(self, event: str, details: dict) -> dict:
        last = _last_entry(self.path)            # re-read under the lock: another writer may have appended
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "alg": ALG,
                 "seq": last["seq"] + 1 if last else 0, "event": event, **details,
                 "prev": last["hash"] if last else GENESIS}
        entry["hash"] = _digest(entry, self._key)
        torn = _ends_mid_line(self.path)
        with self.path.open("a", encoding="utf-8") as f:
            # ensure_ascii: characters such as U+2028 would otherwise split one entry into two lines.
            f.write(("\n" if torn else "") + json.dumps(entry, ensure_ascii=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return entry

    def record(self, event: str, **details) -> dict:
        bad = (FORBIDDEN_KEYS | CHAIN_FIELDS) & set(details)
        if bad:
            raise ValueError(f"audit entries must not carry secrets or chain fields: {sorted(bad)}")
        with _FileLock(self.path):
            return self._append(event, details)

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]


def head(path: Path) -> dict:
    """{"count", "hash"} of the log as it stands. Keep it where the app cannot rewrite it."""
    last = _last_entry(Path(path))
    return {"count": last["seq"] + 1, "hash": last["hash"]} if last else {"count": 0, "hash": GENESIS}


def verify_chain(path: Path, key: bytes | None = None, expected_head: dict | None = None) -> tuple[bool, int | None]:
    """-> (ok, index of the first bad entry or None).

    With `expected_head` (from `head()`, stored elsewhere) a cut or replaced tail is reported at the
    first missing or differing position."""
    key = key if key is not None else load_key()
    prev, hashes = GENESIS, []
    lines = [l for l in Path(path).read_bytes().decode("utf-8", "replace").split("\n") if l.strip()]
    for i, line in enumerate(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            return False, i
        if (not isinstance(entry, dict) or entry.get("alg") != ALG or entry.get("seq") != i
                or entry.get("prev") != prev
                or not hmac.compare_digest(str(entry.get("hash", "")), _digest(entry, key))):
            return False, i
        prev = entry["hash"]
        hashes.append(prev)
    if expected_head is not None:
        want = int(expected_head["count"])
        if len(hashes) < want:
            return False, len(hashes)
        anchored = hashes[want - 1] if want > 0 else GENESIS
        if not hmac.compare_digest(anchored, str(expected_head["hash"])):
            return False, max(want - 1, 0)
    return True, None


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m bcc.audit", description="Check or anchor an audit log.")
    ap.add_argument("command", choices=["head", "verify"])
    ap.add_argument("path", type=Path)
    ap.add_argument("--count", type=int, help="entry count from an earlier `head`")
    ap.add_argument("--hash", help="last hash from an earlier `head`")
    args = ap.parse_args(argv)
    if args.command == "head":
        print(json.dumps(head(args.path)))
        return 0
    if (args.count is None) != (args.hash is None):
        ap.error("--count and --hash go together")
    anchor = {"count": args.count, "hash": args.hash} if args.hash else None
    ok, bad = verify_chain(args.path, expected_head=anchor)
    print("OK" if ok else f"FAILED at entry {bad}")
    if ok and not anchor:
        print("note: no anchored head given, so a cut tail would not be noticed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
