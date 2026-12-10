"""Mutation check for the controls: switch each control off and confirm a test fails.

A control that can be removed with every test still passing is untested. Each
mutation edits one line in a copy of the source held in memory, runs the tests,
and puts the original bytes back (also on Ctrl-C). Run:

    python -m eval.mutation_check

Exit code 0 means every mutation was caught by at least one failing test.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bcc.elevenlabs import child_env  # noqa: E402

# (control, file, original text, mutated text, tests to run)
MUTATIONS = [
    ("case Q&A refuses other case ids", "bcc/caseqa.py",
     "        if other:\n", "        if False:\n", ["tests/test_controls.py"]),
    ("instruction lines never become field values", "bcc/docs/extract.py",
     "            continue  # never take a value from a line that addresses the system\n",
     "            pass\n", ["tests/test_controls.py", "tests/test_docs.py"]),
    ("embedded instructions raise a flag", "bcc/docs/validate.py",
     '        if doc.get("embedded_instructions"):\n', '        if False:\n',
     ["tests/test_controls.py", "tests/test_docs.py"]),
    ("audit log refuses secrets", "bcc/audit.py",
     'FORBIDDEN_KEYS = {"code", "otp", "dob", "birth_date", "ssn", "password"}\n',
     "FORBIDDEN_KEYS = set()\n", ["tests/test_controls.py", "tests/test_agent.py"]),
    ("inbox serves only processed documents", "bcc/inbox.py",
     '        if name not in {d["file"] for d in r["documents"] if d["doc_type"] != "rejected"}:\n',
     "        if False:\n", ["tests/test_controls.py"]),
    ("inbox escapes document text", "bcc/inbox.py",
     "e = html.escape\n", "e = str\n", ["tests/test_controls.py"]),
    ("agent verifies identity before case data", "bcc/agent/service.py",
     "            if target != s.verified_case:\n", "            if False:\n", ["tests/test_agent.py"]),
    ("agent discloses AI on the first turn", "bcc/agent/service.py",
     "        if not s.disclosed:\n", "        if False:\n", ["tests/test_controls.py", "tests/test_agent.py"]),
    # --- controls added after the 2026-12-09 security review ---
    ("audit chain is keyed, not plain sha256", "bcc/audit.py",
     "    return hmac.new(key, json.dumps(body, sort_keys=True, ensure_ascii=False).encode(), hashlib.sha256).hexdigest()\n",
     "    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()\n",
     ["tests/test_audit_keyed.py"]),
    ("audit writers re-read the tail under the lock", "bcc/audit.py",
     "        with _FileLock(self.path):\n            return self._append(event, details)\n",
     "        return self._append(event, details)\n", ["tests/test_audit_keyed.py"]),
    ("audit head catches a cut tail", "bcc/audit.py",
     "        if len(hashes) < want:\n", "        if False:\n", ["tests/test_audit_keyed.py"]),
    ("wrong answers are counted per case across sessions", "bcc/agent/service.py",
     "            return len(self._recent(self._id_failures, case_id)) >= MAX_ID_ATTEMPTS\n",
     "            return False\n", ["tests/test_identity_limits.py"]),
    ("a case gets a capped number of texts", "bcc/agent/service.py",
     "            may_send = len(self._recent(self._codes_sent, case_id)) < MAX_CODES_PER_WINDOW\n",
     "            may_send = True\n", ["tests/test_identity_limits.py"]),
    ("a code expires", "bcc/agent/service.py",
     "        live = self.clock() < s.code_expires\n", "        live = True\n", ["tests/test_identity_limits.py"]),
    ("the birth date must be the only date said", "bcc/agent/service.py",
     '                  and said == {datetime.strptime(case["dob"], "%m/%d/%Y").date().isoformat()})\n',
     '                  and datetime.strptime(case["dob"], "%m/%d/%Y").date().isoformat() in said)\n',
     ["tests/test_identity_limits.py"]),
    ("one call starts a capped number of identity checks", "bcc/agent/service.py",
     "        if s.challenges > MAX_CHALLENGES_PER_SESSION:", "        if False:", ["tests/test_identity_limits.py"]),
    ("a cut-off image is refused", "bcc/docs/intake.py",
     "                    img.verify()", "                    pass", ["tests/test_intake_limits.py"]),
    ("an unreadable file type is flagged, not dropped", "bcc/docs/pipeline.py",
     "p.is_file() and p.suffix.lower() not in NOT_DOCUMENTS)", "p.suffix.lower() in DOC_SUFFIXES)",
     ["tests/test_intake_limits.py"]),
    ("document views are logged", "bcc/inbox.py",
     '        self.audit.record("document_viewed", case=cid, file=name, by=access.actor, source=source)\n', "",
     ["tests/test_inbox_access.py"]),
    ("a torn audit line does not stop the log", "bcc/audit.py",
     "                entry = _keyed(line) if line.strip() else None\n",
     "                entry = json.loads(line.decode(\"utf-8\")) if line.strip() else None\n", ["tests/test_audit_keyed.py"]),
    ("an idle session loses its verified case", "bcc/agent/service.py",
     "        if now - s.last_seen > SESSION_IDLE_S or now - s.started > SESSION_MAX_S:\n", "        if False:\n",
     ["tests/test_identity_limits.py"]),
    ("one slot goes to one case", "bcc/agent/service.py",
     "            taken = slot in self.calendar\n", "            taken = False\n", ["tests/test_identity_limits.py"]),
    ("hosted tools refuse an undeclared argument such as case_id", "bcc/agent/webhooks.py",
     "        if not isinstance(args, dict) or set(args) - TOOL_ARGS[tool]:\n", "        if not isinstance(args, dict):\n",
     ["tests/test_identity_limits.py"]),
    ("hosted tools act only for a verified conversation", "bcc/agent/webhooks.py",
     "        if s.verified_case is None or s.ended:\n", "        if False:\n", ["tests/test_identity_limits.py"]),
    ("hosted tools need the shared secret", "bcc/agent/webhooks.py",
     "        if not isinstance(presented, bytes) or not hmac.compare_digest(presented, self._secret):\n",
     "        if False:\n", ["tests/test_identity_limits.py"]),
    ("inbox serves nothing without a session", "bcc/inbox.py",
     "            if session is None:\n                return self._refuse(401,", "            if False:\n                return self._refuse(401,",
     ["tests/test_inbox_access.py"]),
    ("inbox sign-in link works once", "bcc/inbox.py",
     "            self._login_token = None\n            sid = ", "            sid = ", ["tests/test_inbox_access.py"]),
    ("inbox refuses another Host (DNS rebinding)", "bcc/inbox.py",
     '            if self.headers.get("Host", "") not in self._origins():\n', "            if False:\n",
     ["tests/test_inbox_access.py"]),
    ("inbox questions need the session token", "bcc/inbox.py",
     '                    if not hmac.compare_digest(form.get("csrf", [""])[0].encode(), session["csrf"].encode()):\n',
     "                    if False:\n", ["tests/test_inbox_access.py"]),
    ("inbox caseload limits the cases", "bcc/inbox.py",
     "        return self.caseload is None or case_id in self.caseload\n", "        return True\n",
     ["tests/test_inbox_access.py"]),
    ("inbox logs the named person", "bcc/inbox.py",
     '        self.audit.record("case_viewed", case=cid, by=access.actor, source=source)\n',
     '        self.audit.record("case_viewed", case=cid, by="caseworker-demo")\n', ["tests/test_inbox_access.py"]),
    ("document intake refuses a file that is not an image", "bcc/docs/intake.py",
     "    if kind is None:\n        raise", "    if False:\n        raise", ["tests/test_intake_limits.py"]),
    ("document intake refuses an oversized file", "bcc/docs/intake.py",
     "    if size > MAX_BYTES:\n", "    if False:\n", ["tests/test_intake_limits.py"]),
    ("document intake refuses too many pixels", "bcc/docs/intake.py",
     "    if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:\n", "    if False:\n",
     ["tests/test_intake_limits.py"]),
    ("OCR runs only after the intake check", "bcc/docs/ocr.py",
     "    check_document(path)   # size, type and pixel limits before the bytes are read or decoded\n", "",
     ["tests/test_intake_limits.py"]),
    ("a live question is not written to the committed cache", "bcc/openrouter.py",
     "        if persist:   # otherwise", "        if True:   # otherwise", ["tests/test_data_boundary.py"]),
    ("local-only mode sends nothing", "bcc/openrouter.py",
     "        if local_only():\n            return None\n", "", ["tests/test_data_boundary.py"]),
    ("helper programs do not inherit API keys", "bcc/elevenlabs.py",
     "    return {name: value for name, value in source.items() if not _SECRET_NAME.search(name)}\n",
     "    return dict(source)\n", ["tests/test_data_boundary.py"]),
]


def run_tests(tests: list[str]) -> bool:
    proc = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *tests],
                          cwd=ROOT, capture_output=True, text=True, env=child_env())
    return proc.returncode == 0


def main() -> int:
    survived = []
    for control, rel, old, new, tests in MUTATIONS:
        path = ROOT / rel
        original = path.read_bytes()
        text = original.decode("utf-8")
        nl = "\r\n" if "\r\n" in text else "\n"  # match the file's own line endings
        old, new = old.replace("\n", nl), new.replace("\n", nl)
        if text.count(old) != 1:
            print(f"ERROR  {control}: anchor not found exactly once in {rel}")
            survived.append(control)
            continue
        try:
            path.write_text(text.replace(old, new), encoding="utf-8", newline="")
            passed = run_tests(tests)
        finally:
            path.write_bytes(original)
        print(f"{'SURVIVED' if passed else 'caught  '}  {control}")
        if passed:
            survived.append(control)
    print(f"RESULT: {len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
