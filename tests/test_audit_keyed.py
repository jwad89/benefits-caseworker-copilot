"""The audit log is keyed, single-writer and anchored (security review 2026-12-09, H5)."""
import hashlib
import json
import threading

import pytest

from bcc.audit import AuditKeyError, AuditLog, head, load_key, verify_chain

KEY = bytes.fromhex("11" * 32)


def _lines(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _write(path, entries):
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")


def test_an_editor_without_the_key_cannot_recompute_the_chain(tmp_path):
    """The old chain was plain sha256: anyone who could write the file could re-hash every line."""
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(4):
        log.record("turn", n=i)
    entries = _lines(p)
    entries[1]["n"] = 99
    prev = entries[0]["hash"]
    for e in entries[1:]:                       # the forger re-links with plain sha256, as before the fix
        e["prev"] = prev
        body = {k: v for k, v in e.items() if k != "hash"}
        e["hash"] = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        prev = e["hash"]
    _write(p, entries)
    assert verify_chain(p) == (False, 1)


def test_the_wrong_key_does_not_verify(tmp_path):
    p = tmp_path / "a.jsonl"
    AuditLog(p).record("turn", n=1)
    assert verify_chain(p, key=KEY) == (True, None)
    assert verify_chain(p, key=b"\x22" * 32) == (False, 0)


def test_cutting_the_tail_is_caught_by_the_anchored_head(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(5):
        log.record("turn", n=i)
    anchor = head(p)
    assert anchor["count"] == 5 and anchor["hash"] == _lines(p)[-1]["hash"]
    _write(p, _lines(p)[:3])
    assert verify_chain(p) == (True, None)                      # the chain alone cannot see a cut tail
    assert verify_chain(p, expected_head=anchor) == (False, 3)   # the head kept elsewhere can


def test_a_removed_middle_line_breaks_the_sequence(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(4):
        log.record("turn", n=i)
    entries = _lines(p)
    _write(p, entries[:1] + entries[2:])
    assert verify_chain(p) == (False, 1)


def test_two_writers_on_one_file_keep_one_chain(tmp_path):
    """The inbox serves requests on threads, and two processes may share a log: no fork, no lost line."""
    p = tmp_path / "a.jsonl"
    logs = [AuditLog(p), AuditLog(p)]

    def work(log, who):
        for i in range(40):
            log.record("turn", who=who, n=i)

    threads = [threading.Thread(target=work, args=(logs[i % 2], i)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(_lines(p)) == 240
    assert verify_chain(p) == (True, None)
    assert [e["seq"] for e in _lines(p)] == list(range(240))


def test_an_unkeyed_log_from_before_the_fix_is_set_aside_not_extended(tmp_path):
    p = tmp_path / "a.jsonl"
    old = {"ts": "2026-12-01T00:00:00.000+00:00", "event": "turn", "prev": "0" * 64}
    old["hash"] = hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
    _write(p, [old])
    log = AuditLog(p)
    log.record("turn", n=1)
    kept = list(tmp_path.glob("a.jsonl.unkeyed-*"))
    assert len(kept) == 1 and _lines(kept[0]) == [old]
    first = _lines(p)[0]
    assert first["event"] == "chain_start" and first["previous_log_sha256"]
    assert verify_chain(p) == (True, None)
    assert verify_chain(kept[0]) == (False, 0)      # an unkeyed line never verifies as keyed


def test_the_key_must_be_real(tmp_path, monkeypatch):
    monkeypatch.setenv("BCC_AUDIT_KEY", "abcd")
    with pytest.raises(AuditKeyError):
        load_key()
    monkeypatch.delenv("BCC_AUDIT_KEY")
    monkeypatch.setenv("BCC_AUDIT_KEY_FILE", str(tmp_path / "k" / "audit.key"))
    first = load_key()
    assert len(first) == 32 and load_key() == first      # created once, then reused
    assert (tmp_path / "k" / "audit.key").exists()


def test_the_key_file_is_never_inside_the_repository(tmp_path, monkeypatch):
    from bcc import audit
    monkeypatch.delenv("BCC_AUDIT_KEY")
    monkeypatch.setenv("BCC_AUDIT_KEY_FILE", str(audit.ROOT / "audit" / "audit.key"))
    with pytest.raises(AuditKeyError):
        load_key()


def test_every_entry_can_name_who_and_from_where(tmp_path):
    p = tmp_path / "a.jsonl"
    AuditLog(p).record("case_viewed", case="C-1002", by="j.rivera", source="127.0.0.1")
    e = _lines(p)[0]
    assert e["by"] == "j.rivera" and e["source"] == "127.0.0.1" and e["seq"] == 0


# ---- found by the independent review of the fixes (2026-12-09) ----
def test_a_torn_last_line_does_not_stop_the_log_and_is_still_reported(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    log.record("turn", n=0)
    with p.open("a", encoding="utf-8") as f:
        f.write('{"ts": "2026-12-09T00:00:00", "alg": "hmac-sha2')        # a crash mid-write, no newline
    again = AuditLog(p)                       # opening still works, and nothing is set aside
    again.record("turn", n=1)
    assert not list(tmp_path.glob("a.jsonl.unkeyed-*"))
    assert head(p)["count"] == 2
    assert verify_chain(p) == (False, 1)      # the damage is reported at the torn line, not hidden


def test_a_stray_unkeyed_line_does_not_set_the_signed_history_aside(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(3):
        log.record("turn", n=i)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "planted"}) + "\n")
    AuditLog(p).record("turn", n=3)
    assert not list(tmp_path.glob("a.jsonl.unkeyed-*")) and len(_lines(p)) == 5
    assert verify_chain(p) == (False, 3)


def test_line_separator_characters_in_a_value_stay_on_one_line(tmp_path):
    p = tmp_path / "a.jsonl"
    AuditLog(p).record("note", text="a b\u0085c")
    assert verify_chain(p) == (True, None) and len(_lines(p)) == 1
