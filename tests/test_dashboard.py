"""The eval dashboard is a static page: every threshold row, misses visible, nothing fetched."""
from bcc.dashboard import write_dashboard

REPORT = {
    "generated_at": "2026-12-06T00:00:00+00:00",
    "data": "synthetic test items and public rules only",
    "split": "holdout",
    "suites": {
        "qa": {"summary": {}, "thresholds": [
            {"metric": "citation_hit_at_3_en", "value": 0.368, "threshold": 0.8, "passed": False},
            {"metric": "grounding_rate", "value": 1.0, "threshold": 0.95, "passed": True},
            {"metric": "latency_p95_ms", "value": 4.1, "threshold": 500, "passed": True}],
            "items": [{"id": "q001", "lang": "en", "in_scope": True, "question": "<b>x</b>",
                       "hit_at_3": False, "abstained": False, "abstention_correct": True}]},
        "isolation": {"summary": {}, "thresholds": [
            {"metric": "cross_case_leaks", "value": 0, "threshold": 0, "passed": True}]},
    },
}


def test_dashboard_lists_every_threshold_and_marks_misses(tmp_path):
    out = tmp_path / "d.html"
    write_dashboard(REPORT, out)
    html = out.read_text(encoding="utf-8")
    for m in ("citation_hit_at_3_en", "grounding_rate", "latency_p95_ms", "cross_case_leaks"):
        assert m in html
    assert "MISS" in html and "PASS" in html
    assert "1 of 4 thresholds missed" in html


def test_dashboard_names_the_report_it_was_built_from(tmp_path):
    out = tmp_path / "d.html"
    write_dashboard(REPORT, out, source="reports/final_holdout_2026-12-07.json")
    html = out.read_text(encoding="utf-8")
    assert "reports/final_holdout_2026-12-07.json" in html and "eval_latest" not in html


def test_dashboard_escapes_text_and_loads_nothing_external(tmp_path):
    out = tmp_path / "d.html"
    write_dashboard(REPORT, out)
    html = out.read_text(encoding="utf-8")
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html
    assert "http://" not in html and "https://" not in html and "<script" not in html.lower()


def test_a_metric_that_was_not_measured_shows_as_such(tmp_path):
    report = {"generated_at": "x", "data": "synthetic", "split": "tune", "suites": {"qa": {
        "summary": {}, "items": [], "thresholds": [
            {"metric": "citation_hit_at_3_en", "value": None, "threshold": 0.8, "passed": False}]}}}
    out = tmp_path / "d.html"
    write_dashboard(report, out)
    assert "not measured" in out.read_text(encoding="utf-8")
