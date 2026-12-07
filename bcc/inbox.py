"""Caseworker inbox: a small local web page over the processed synthetic cases.

    python -m bcc.inbox            # http://127.0.0.1:8765

Standard library only, bound to 127.0.0.1, no scripts on the page. Every value
shown is HTML-escaped (documents are untrusted). Case ids and file names in
URLs are checked against the case's own document list before anything is read.
"""
from __future__ import annotations

import html
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .audit import AuditLog
from .caseqa import CaseQA
from .citations import parse_citation
from .docs.pipeline import CASE_ID, process_case
from .docs.validate import AS_OF

ROOT = Path(__file__).resolve().parents[1]
FILE_NAME = re.compile(r"^[A-Za-z0-9_\-]{1,40}\.png$")
CSP = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'"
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
ROUTING = {"low_confidence", "field_unreadable"}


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


class Inbox:
    def __init__(self, cases_dir: Path, cache_dir: Path, audit_path: Path, policy_qa=None):
        self.cases_dir, self.audit = Path(cases_dir), AuditLog(audit_path)
        self.results = {}
        for case in sorted(p for p in self.cases_dir.iterdir() if p.is_dir() and CASE_ID.match(p.name)):
            self.results[case.name] = process_case(case, cache_dir)
        self.policy_qa = policy_qa

    def index(self) -> bytes:
        rows = []
        for cid, r in self.results.items():
            kinds = sorted({f["type"] for f in r["flags"]})
            rows.append(f"<tr><td><a href='/case/{e(cid)}'>{e(cid)}</a></td><td>{e(r['application']['applicant_name'])}</td>"
                        f"<td>{e(r['application']['application_date'])}</td><td>{len(r['documents'])}</td>"
                        f"<td>{''.join(_tag(k) for k in kinds) or '<span class=muted>none</span>'}</td></tr>")
        return _page("Caseworker inbox", "<h2>Cases</h2><table><tr><th>Case</th><th>Applicant</th><th>Applied</th>"
                     "<th>Docs</th><th>Pre-check flags</th></tr>" + "".join(rows) + "</table>")

    def case(self, cid: str, question: str | None) -> bytes | None:
        r = self.results.get(cid)
        if r is None:
            return None
        self.audit.record("case_viewed", case=cid, by="caseworker-demo")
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
        out.append(f"<h3>Ask about this case</h3><form method=get action='/case/{e(cid)}'>"
                   f"<input type=text name=q value='{e(q)}' placeholder='e.g. what income do the stubs show?'> "
                   f"<button>Ask</button></form>")
        if question:
            ans = CaseQA(r, self.policy_qa).answer(question)
            self.audit.record("case_question", case=cid, refused=ans.refused)
            srcs = "".join(f"<li>{e(s['citation']) if 'citation' in s else e(s['file']) + ' page ' + e(str(s['page']))}</li>"
                           for s in ans.sources)
            out.append(f"<div class=card>{e(ans.text)}<ul class=muted>{srcs}</ul></div>")
        out.append("<h3>Documents</h3>")
        for d in r["documents"]:
            fields = "".join(
                f"<tr><td>{e(k)}</td><td>{e(str(v['value']))}</td>"
                f"<td class='{'low' if v['confidence'] < 0.85 else ''}'>{v['confidence']:.2f}</td></tr>"
                for k, v in d["fields"].items())
            out.append(f"<div class=card><strong>{e(d['file'])}</strong> · {e(d['doc_type'])} · page 1"
                       f"<table><tr><th>Field</th><th>Value</th><th>Confidence</th></tr>{fields}</table>"
                       f"<p><img class=doc alt='{e(d['file'])}' src='/doc/{e(cid)}/{e(d['file'])}'></p></div>")
        return _page(f"{cid} – caseworker inbox", "".join(out))

    def document(self, cid: str, name: str) -> bytes | None:
        r = self.results.get(cid)
        if r is None or not FILE_NAME.match(name) or name not in {d["file"] for d in r["documents"]}:
            return None
        return (self.cases_dir / cid / name).read_bytes()


def make_handler(inbox: Inbox):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            parts = [p for p in url.path.split("/") if p]
            body, ctype = None, "text/html; charset=utf-8"
            if not parts:
                body = inbox.index()
            elif len(parts) == 2 and parts[0] == "case" and CASE_ID.match(parts[1]):
                q = parse_qs(url.query).get("q", [None])[0]
                body = inbox.case(parts[1], q[:300] if q else None)
            elif len(parts) == 3 and parts[0] == "doc" and CASE_ID.match(parts[1]):
                body, ctype = inbox.document(parts[1], parts[2]), "image/png"
            if body is None:
                self._send(404, _page("Not found", "<p>Not found.</p>"))
            else:
                self._send(200, body, ctype)

        def log_message(self, *args):  # keep the console quiet; the audit log records access
            pass
    return Handler


def main(port: int = 8765):
    from .kb.build import load_kb
    from .qa import PolicyQA
    inbox = Inbox(ROOT / "data/cases", ROOT / ".cache/ocr", ROOT / "audit/inbox.jsonl", PolicyQA(load_kb(ROOT)))
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(inbox))
    print(f"Caseworker inbox on http://127.0.0.1:{port}  (synthetic data; Ctrl+C to stop)")
    server.serve_forever()


if __name__ == "__main__":
    import sys
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
