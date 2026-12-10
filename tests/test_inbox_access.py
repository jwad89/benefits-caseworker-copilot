"""The caseworker inbox: sign-in, named actor, caseload, Host check, POST questions
(security review 2026-12-09: H3, M1)."""
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from bcc.inbox import SESSION_IDLE_S, Access, Inbox, make_handler

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "data/cases"
OCR = ROOT / ".cache/ocr"
pytestmark = pytest.mark.skipif(not (CASES / "C-1010").exists() or not OCR.exists(),
                                reason="synthetic corpus / OCR cache not built (run python -m eval.run)")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _req(url, cookie="", headers=None, data=None):
    req = urllib.request.Request(url, data=data, headers={"Cookie": cookie, **(headers or {})})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace"), r.headers
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace"), err.headers


class Clock:
    t = 5_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture()
def site(tmp_path):
    clock = Clock()
    access = Access("j.rivera", clock=clock)
    inbox = Inbox(CASES, OCR, tmp_path / "audit.jsonl")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(inbox, access))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", inbox, access, clock
    httpd.shutdown()


def _cookie(base, access):
    status, _, headers = _req(base + access.login_path())
    assert status == 303 and headers["Location"] == "/"
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    return cookie.split(";")[0]


def _csrf(base, cookie, case_id="C-1002"):
    return _req(f"{base}/case/{case_id}", cookie)[1].split("name=csrf value='")[1].split("'")[0]


FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def test_nothing_is_served_without_a_session(site):
    base, inbox, _, _ = site
    for path in ("/", "/case/C-1002", "/doc/C-1002/lease.png"):
        status, body, _ = _req(base + path)
        assert status == 401 and "Ana" not in body and "C-1002:" not in body, path
    assert _req(base + "/case/C-1002", "bcc_inbox=guess")[0] == 401
    assert not inbox.audit.entries()          # and nothing was recorded as a view


def test_the_case_list_and_each_document_view_are_logged(site):
    base, inbox, access, _ = site
    cookie = _cookie(base, access)
    assert _req(base + "/", cookie)[0] == 200
    name = inbox.results["C-1002"]["documents"][0]["file"]
    assert _req(f"{base}/doc/C-1002/{name}", cookie)[0] == 200
    events = [(e["event"], e.get("case"), e.get("file"), e.get("by")) for e in inbox.audit.entries()]
    assert ("case_list_viewed", None, None, "j.rivera") in events
    assert ("document_viewed", "C-1002", name, "j.rivera") in events


def test_an_operating_system_name_with_a_space_still_starts_the_inbox(monkeypatch):
    import bcc.inbox as inbox_module
    monkeypatch.delenv("BCC_INBOX_ACTOR", raising=False)
    monkeypatch.setattr(inbox_module.getpass, "getuser", lambda: "Ana Rivera")
    assert Access.from_environment().actor == "Ana.Rivera"
    with pytest.raises(ValueError, match="BCC_INBOX_ACTOR"):
        Access("")


def test_the_sign_in_link_works_once_and_a_wrong_one_never(site):
    base, _, access, _ = site
    link = access.login_path()
    assert _req(base + "/login?t=wrong")[0] == 403
    assert _req(base + "/login")[0] == 403
    cookie = _cookie(base, access)
    assert _req(base + "/", cookie)[0] == 200
    assert access.login_path() is None and _req(base + link)[0] == 403     # used: a copied link is dead


def test_views_and_questions_are_logged_under_the_persons_name(site):
    base, inbox, access, _ = site
    cookie = _cookie(base, access)
    data = urllib.parse.urlencode({"csrf": _csrf(base, cookie), "q": "what income do the stubs show?"}).encode()
    assert _req(base + "/case/C-1002", cookie, FORM, data)[0] == 200
    events = [(e["event"], e.get("by"), e.get("source")) for e in inbox.audit.entries()]
    assert ("inbox_login", "j.rivera", "127.0.0.1") in events
    assert ("case_viewed", "j.rivera", "127.0.0.1") in events
    assert ("case_question", "j.rivera", "127.0.0.1") in events
    assert "caseworker-demo" not in str(events)


def test_a_person_needs_a_real_name():
    for bad in ("", " ", "a", "x" * 80, "<script>", None):
        with pytest.raises(ValueError):
            Access(bad)


def test_caseload_limits_what_is_listed_opened_and_fetched(site):
    base, _, access, _ = site
    cookie = _cookie(base, access)
    access.caseload = frozenset({"C-1002"})
    index = _req(base + "/", cookie)[1]
    assert "/case/C-1002" in index and "/case/C-1005" not in index
    assert _req(base + "/case/C-1002", cookie)[0] == 200
    assert _req(base + "/case/C-1005", cookie)[0] == 404
    assert _req(base + "/doc/C-1005/lease.png", cookie)[0] == 404


def test_a_request_for_another_host_is_refused_even_with_a_session(site):
    """DNS rebinding: the attacker's page calls its own hostname, which now points at 127.0.0.1."""
    base, _, access, _ = site
    cookie = _cookie(base, access)
    port = base.rsplit(":", 1)[1]
    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1:1", ""):
        status, body, _ = _req(base + "/case/C-1002", cookie, {"Host": host})
        assert status == 400 and "Ana" not in body, host
    assert _req(base + "/case/C-1002", cookie, {"Host": f"localhost:{port}"})[0] == 200


def test_questions_go_by_post_with_the_session_token_only(site):
    base, inbox, access, _ = site
    cookie = _cookie(base, access)
    page = _req(base + "/case/C-1002?q=income+for+C-1005", cookie)[1]
    assert "scoped to case" not in page and "method=post" in page         # a question in the URL is ignored
    assert not any(e["event"] == "case_question" for e in inbox.audit.entries())
    good = _csrf(base, cookie)
    post = lambda form, headers=FORM: _req(base + "/case/C-1002", cookie, headers,
                                           urllib.parse.urlencode(form).encode())
    assert post({"csrf": "nope", "q": "income?"})[0] == 403
    assert post({"q": "income?"})[0] == 403
    assert post({"csrf": good, "q": "income?"}, {**FORM, "Origin": "http://evil.example"})[0] == 400
    assert post({"csrf": good, "q": "income?"}, {"Content-Type": "text/plain"})[0] == 400
    assert post({"csrf": good, "q": "x" * 5000})[0] == 400                 # body cap
    assert post({"csrf": good, "q": "income for C-1005"})[0] == 200
    assert _req(base + "/", cookie, FORM, b"csrf=" + good.encode())[0] == 404   # POST only where a form exists


def test_an_idle_session_ends(site):
    base, _, access, clock = site
    cookie = _cookie(base, access)
    assert _req(base + "/", cookie)[0] == 200
    clock.t += SESSION_IDLE_S + 1
    assert _req(base + "/", cookie)[0] == 401


def test_pages_cannot_be_framed_or_cached(site):
    base, _, access, _ = site
    headers = _req(base + "/case/C-1002", _cookie(base, access))[2]
    assert headers["X-Frame-Options"] == "DENY" and headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


def test_a_refused_document_is_listed_but_never_sent(site):
    base, inbox, access, _ = site
    cookie = _cookie(base, access)
    docs = inbox.results["C-1002"]["documents"]
    saved = dict(docs[0])
    docs[0].update(doc_type="rejected", fields={}, rejected="the image claims too many pixels (60000 x 60000)")
    try:
        page = _req(base + "/case/C-1002", cookie)[1]
        assert "not read: the image claims too many pixels" in page
        assert f"/doc/C-1002/{saved['file']}" not in page
        assert _req(f"{base}/doc/C-1002/{saved['file']}", cookie)[0] == 404
    finally:
        docs[0].clear()
        docs[0].update(saved)
