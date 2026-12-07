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
     ' or name not in {d["file"] for d in r["documents"]}:', ":", ["tests/test_controls.py"]),
    ("inbox escapes document text", "bcc/inbox.py",
     "e = html.escape\n", "e = str\n", ["tests/test_controls.py"]),
    ("agent verifies identity before case data", "bcc/agent/service.py",
     "            if target != s.verified_case:\n", "            if False:\n", ["tests/test_agent.py"]),
    ("agent discloses AI on the first turn", "bcc/agent/service.py",
     "        if not s.disclosed:\n", "        if False:\n", ["tests/test_controls.py", "tests/test_agent.py"]),
]


def run_tests(tests: list[str]) -> bool:
    proc = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *tests],
                          cwd=ROOT, capture_output=True, text=True)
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
