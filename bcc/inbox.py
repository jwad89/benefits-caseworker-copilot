"""Caseworker inbox: a small local web page over the processed synthetic cases.

    python -m bcc.inbox            # prints a one-time sign-in link for http://127.0.0.1:8765

Standard library only, bound to 127.0.0.1, no scripts on the page. Every value
shown is HTML-escaped (documents are untrusted). Case ids and file names in
URLs are checked against the case's own document list before anything is read.

Access, for a one-person local demo:
- Nothing is served without a session. The server prints a sign-in link that
  works once; it sets an HttpOnly, SameSite=Strict cookie.
- The person is named (BCC_INBOX_ACTOR, or the operating-system user), and that
  name and the client address go on every audit entry.
- BCC_INBOX_CASELOAD ("C-1001,C-1004") limits which cases this person can open.
- Requests whose Host header is not this server are refused, so a web page that
  re-points its own hostname at 127.0.0.1 (DNS rebinding) reads nothing.
- Questions are sent by POST with a per-session token, never in the URL.

This is not agency sign-on. A pilot puts the agency's single sign-on (with a
second factor), roles and caseload assignment in front of this page: see
docs/GOING_LIVE.md.
"""
from __future__ import annotations

import getpass
import hmac
import html
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .audit import AuditLog
from .caseqa import CaseQA
from .citations import parse_citation
from .docs.pipeline import CASE_ID, process_case
from .docs.validate import AS_OF

ROOT = Path(__file__).resolve().parents[1]
FILE_NAME = re.compile(r"^[A-Za-z0-9_\-]{1,40}\.(png|jpg|jpeg)$")
CSP = ("default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; "
       "frame-ancestors 'none'")
ACTOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@\-]{1,63}$")
COOKIE = "bcc_inbox"
SESSION_IDLE_S = 30 * 60
MAX_FORM_BYTES = 4096
MAX_QUESTION = 300
e = html.escape

STYLE = """
body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;margin:0;color:#1b1f24;background:#f6f7f9}
header{background:#1d3557;color:#fff;padding:14px 24px}header a{color:#fff;text-decoration:none}
main{max-width:1080px;margin:0 auto;padding:20px 24px}
.banner{background:#fff4ce;border:1px solid #e6c34a;padding:8px 12px;border-radius:6px;margin-bottom:16px}
table{border-collapse:collapse;width:100%;background:#fff}td,th{border-bottom:1px solid #e3e6ea;padding:8px;text-align:left;vertical-align:top}
.tag{display:inline-block;border-radius:10px;padding:1px 8px;font-size:12px;margin:1px;background:#e8eef7}
.tag.disc{background:#fde2e1}.tag.route{background:#fff1c7}.tag.sec{background:#f3d9fa}
.card{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin:12px 0}
.low{color:#9a3412;font-weight:600}img.doc{max-width:100%;border:1px solid #ccd}
input[type=text]{width:70%;padding:7px;border:1px solid #bbc;border-radius:5px}button{padding:7px 14px}
.muted{color:#5b6470;font-size:13px}
"""
DISCREPANCY = {"income_mismatch", "rent_mismatch", "address_mismatch", "name_mismatch"}
ROUTING = {"low_confidence", "field_unreadable", "document_rejected"}


def _tag(kind: str) -> str:
    cls = "disc" if kind in DISCREPANCY else "route" if kind in ROUTING else "sec"
    return f'<span class="tag {cls}">{e(kind.replace("_", " "))}</span>'


def _page(title: str, body: str) -> bytes:
    return (f"<!doctype html><html lang=en><meta charset=utf-8><title>{e(title)}</title>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><style>{STYLE}</style>"
            f"<header><a href='/'><strong>Caseworker inbox</strong></a> "
            f"<span class=muted style='color:#cbd5e1'>synthetic data, pre-checks only</span></header>"
            f"<main><div class=banner>Synthetic test cases. Flags are pre-checks for a caseworker to confirm; "
            f"nothing here decides eligibility or accepts a verification.</div>{body}</main></html>").encode()


class Access:
    """Who may use this inbox: one named person, an optional caseload, and their browser sessions."""

    def __init__(self, actor: str, caseload=None, clock=time.time):
        if not isinstance(actor, str) or not ACTOR.fullmatch(actor):
            raise ValueError("the inbox needs a named person for the audit log: set BCC_INBOX_ACTOR to 2-64 "
                             "letters, digits, or . _ @ -")
        self.actor = actor
        self.caseload = None if caseload is None else frozenset(caseload)
        self.clock = clock
        self._login_token: str | None = secrets.token_urlsafe(32)
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_environment(cls) -> "Access":
        raw = os.environ.get("BCC_INBOX_CASELOAD", "").strip()
        caseload = None
        if raw:
            caseload = [c.strip() for c in raw.split(",") if c.strip()]
            bad = [c for c in caseload if not CASE_ID.match(c)]
            if bad:
                raise ValueError("BCC_INBOX_CASELOAD must be case ids like C-1001, separated by commas")
        # An operating-system name such as "Ana Rivera" becomes "Ana.Rivera"; BCC_INBOX_ACTOR is used as given.
        return cls(os.environ.get("BCC_INBOX_ACTOR") or re.sub(r"[^A-Za-z0-9._@\-]+", ".", getpass.getuser()), caseload)

    def login_path(self) -> str | None:
        """The one-time sign-in path, or None once it has been used."""
        return f"/login?t={self._login_token}" if self._login_token else None

    def new_login(self) -> str:
        self._login_token = secrets.token_urlsafe(32)
        return self.login_path()

    def login(self, token: str | None) -> str | None:
        """Trade the one-time token for a session id. The token stops working either way."""
        with self._lock:
            expected, ok = self._login_token, False
            if expected and isinstance(token, str):
                ok = hmac.compare_digest(token.encode(), expected.encode())
            if not ok:
                return None
            self._login_token = None
            sid = secrets.token_urlsafe(32)
            self._sessions[sid] = {"csrf": secrets.token_urlsafe(32), "seen": self.clock()}
            return sid

    def session(self, cookie_header: str | None) -> dict | None:
        sid = None
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                sid = value
        with self._lock:
            sess = self._sessions.get(sid) if sid else None
            if sess is None:
                return None
            if self.clock() - sess["seen"] > SESSION_IDLE_S:
                del self._sessions[sid]
                return None
            sess["seen"] = self.clock()
            return sess

    def allows(self, case_id: str) -> bool:
        return self.caseload is None or case_id in self.caseload


class Inbox:
    def __init__(self, cases_dir: Path, cache_dir: Path, audit_path: Path, policy_qa=None):
        self.cases_dir, self.audit = Path(cases_dir), AuditLog(audit_path)
        self.results = {}
        for case in sorted(p for p in self.cases_dir.iterdir() if p.is_dir() and CASE_ID.match(p.name)):
            self.results[case.name] = process_case(case, cache_dir)
        self.policy_qa = policy_qa

    def index(self, access: Access, source: str) -> bytes:
        self.audit.record("case_list_viewed", by=access.actor, source=source)
        rows = []
        for cid, r in self.results.items():
            if not access.allows(cid):
                continue
            kinds = sorted({f["type"] for f in r["flags"]})
            rows.append(f"<tr><td><a href='/case/{e(cid)}'>{e(cid)}</a></td><td>{e(r['application']['applicant_name'])}</td>"
                        f"<td>{e(r['application']['application_date'])}</td><td>{len(r['documents'])}</td>"
                        f"<td>{''.join(_tag(k) for k in kinds) or '<span class=muted>none</span>'}</td></tr>")
        return _page("Caseworker inbox", f"<p class=muted>Signed in as {e(access.actor)}.</p><h2>Cases</h2><table>"
                     "<tr><th>Case</th><th>Applicant</th><th>Applied</th>"
                     "<th>Docs</th><th>Pre-check flags</th></tr>" + "".join(rows) + "</table>")

    def case(self, cid: str, question: str | None, access: Access, source: str, csrf: str) -> bytes | None:
        r = self.results.get(cid)
        if r is None or not access.allows(cid):
            return None
        self.audit.record("case_viewed", case=cid, by=access.actor, source=source)
        app = r["application"]
        out = [f"<h2>{e(cid)}: {e(app['applicant_name'])}</h2>",
               f"<p class=muted>Applied {e(app['application_date'])} · {e(app['address'])} · "
               f"claims ${app['monthly_earned_income']:,.2f}/month earned income, ${app['monthly_rent']:,.2f} rent</p>"]
        out.append("<h3>Pre-checks</h3>")
        if not r["flags"]:
            out.append("<p class=muted>No flags.</p>")
        for f in r["flags"]:
            cite = (f" · <a href='{e(parse_citation(f['citation']).url(AS_OF))}'>{e(f['citation'])}</a>"
                    if f["citation"] else "")
            ev = "".join(f"<li>{e(x['file'])} page {e(str(x['page']))}: {e(str(x['field']))} = "
                         f"<code>{e(str(x['value']))}</code></li>" for x in f["evidence"])
            out.append(f"<div class=card>{_tag(f['type'])} {e(f['message'])}{cite}<ul>{ev}</ul></div>")
        q = question or ""
        out.append(f"<h3>Ask about this case</h3><form method=post action='/case/{e(cid)}'>"
                   f"<input type=hidden name=csrf value='{e(csrf)}'>"
                   f"<input type=text name=q maxlength={MAX_QUESTION} value='{e(q)}' "
                   f"placeholder='e.g. what income do the stubs show?'> <button>Ask</button></form>")
        if question:
            ans = CaseQA(r, self.policy_qa).answer(question)
            self.audit.record("case_question", case=cid, refused=ans.refused, by=access.actor, source=source)
            srcs = "".join(f"<li>{e(s['citation']) if 'citation' in s else e(s['file']) + ' page ' + e(str(s['page']))}</li>"
                           for s in ans.sources)
            out.append(f"<div class=card>{e(ans.text)}<ul class=muted>{srcs}</ul></div>")
        out.append("<h3>Documents</h3>")
        for d in r["documents"]:
            if d["doc_type"] == "rejected":   # never decoded, so never sent to the browser either
                out.append(f"<div class=card><strong>{e(d['file'])}</strong> · not read: {e(d.get('rejected', ''))}. "
                           f"Look at the original file.</div>")
                continue
            fields = "".join(
                f"<tr><td>{e(k)}</td><td>{e(str(v['value']))}</td>"
                f"<td class='{'low' if v['confidence'] < 0.85 else ''}'>{v['confidence']:.2f}</td></tr>"
                for k, v in d["fields"].items())
            out.append(f"<div class=card><strong>{e(d['file'])}</strong> · {e(d['doc_type'])} · page 1"
                       f"<table><tr><th>Field</th><th>Value</th><th>Confidence</th></tr>{fields}</table>"
                       f"<p><img class=doc alt='{e(d['file'])}' src='/doc/{e(cid)}/{e(d['file'])}'></p></div>")
        return _page(f"{cid} – caseworker inbox", "".join(out))

    def document(self, cid: str, name: str, access: Access, source: str) -> bytes | None:
        r = self.results.get(cid)
        if r is None or not access.allows(cid) or not FILE_NAME.match(name):
            return None
        if name not in {d["file"] for d in r["documents"] if d["doc_type"] != "rejected"}:
            return None
        self.audit.record("document_viewed", case=cid, file=name, by=access.actor, source=source)
        return (self.cases_dir / cid / name).read_bytes()


def make_handler(inbox: Inbox, access: Access):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30   # seconds a connection may sit silent; a stalled client cannot hold a thread for ever

        def _send(self, code, body, ctype="text/html; charset=utf-8", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _origins(self) -> set[str]:
            port = self.server.server_address[1]
            return {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _refuse(self, code, text):
            self._send(code, _page(text, f"<p>{e(text)}</p>"))

        def _handle(self, method: str):
            # 1. Is this request really for us? A rebinding page sends its own hostname here.
            if self.headers.get("Host", "") not in self._origins():
                return self._refuse(400, "Bad request.")
            url = urlparse(self.path)
            parts = [p for p in url.path.split("/") if p]
            # 2. Sign-in: the one-time link from the terminal.
            if method == "GET" and parts == ["login"]:
                sid = access.login(parse_qs(url.query).get("t", [None])[0])
                if sid is None:
                    return self._refuse(403, "That sign-in link is not valid or was already used.")
                inbox.audit.record("inbox_login", by=access.actor, source=self.client_address[0])
                return self._send(303, b"", headers=[
                    ("Location", "/"), ("Set-Cookie", f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Strict")])
            # 3. Everything else needs a session.
            session = access.session(self.headers.get("Cookie"))
            if session is None:
                return self._refuse(401, "Sign in with the link printed in the terminal where the inbox was started.")
            source = self.client_address[0]
            body, ctype = None, "text/html; charset=utf-8"
            if method == "GET" and not parts:
                body = inbox.index(access, source)
            elif len(parts) == 2 and parts[0] == "case" and CASE_ID.match(parts[1]):
                question = None
                if method == "POST":
                    form = self._form()
                    origin = self.headers.get("Origin")
                    if form is None or (origin is not None and urlparse(origin).netloc not in self._origins()):
                        return self._refuse(400, "Bad request.")
                    if not hmac.compare_digest(form.get("csrf", [""])[0].encode(), session["csrf"].encode()):
                        return self._refuse(403, "This form has expired. Open the case again.")
                    question = form.get("q", [""])[0][:MAX_QUESTION] or None
                body = inbox.case(parts[1], question, access, source, session["csrf"])
            elif method == "GET" and len(parts) == 3 and parts[0] == "doc" and CASE_ID.match(parts[1]):
                body = inbox.document(parts[1], parts[2], access, source)
                ctype = "image/png" if parts[2].endswith(".png") else "image/jpeg"
            if body is None:
                self._refuse(404, "Not found.")
            else:
                self._send(200, body, ctype)

        def _form(self) -> dict | None:
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return None
            if not 0 <= length <= MAX_FORM_BYTES:
                # Read a bounded amount before refusing, so the browser gets the answer and not a reset;
                # past that the connection is simply closed.
                if 0 < length <= 16 * MAX_FORM_BYTES:
                    self.rfile.read(length)
                else:
                    self.close_connection = True
                return None
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
                return None
            try:
                return parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            except UnicodeDecodeError:
                return None

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def log_message(self, *args):  # keep the console quiet; the audit log records access
            pass
    return Handler


def main(port: int = 8765):
    from .kb.build import load_kb
    from .qa import PolicyQA
    access = Access.from_environment()
    inbox = Inbox(ROOT / "data/cases", ROOT / ".cache/ocr", ROOT / "audit/inbox.jsonl", PolicyQA(load_kb(ROOT)))
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(inbox, access))
    print(f"Caseworker inbox for {access.actor} (synthetic data; Ctrl+C to stop).", flush=True)
    print(f"Sign in once with this link: http://127.0.0.1:{port}{access.login_path()}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    import sys
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
