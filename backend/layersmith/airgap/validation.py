"""Air-Gap Validation reports: what the target host's airgap-validate produced, checked and summarised.

The report is measured on the target host, which LayerSmith cannot reach, so
it is uploaded (or posted by `airgap-validate --upload`). LayerSmith never
trusts its verdict: it recomputes it from the tests, and an environment is
only PASS when every test ran and none failed. A skipped test makes it
INCOMPLETE, whatever the file says.
"""

from __future__ import annotations

from layersmith.airgap.assets_path import probe_module

SCHEMA = "layersmith.airgap-validation/1"
STATUSES = ("pass", "fail", "warn", "skipped", "not_applicable")
MAX_TESTS = 2000
MAX_TEXT = 2000


class InvalidReport(ValueError):
    pass


def _text(value, limit=MAX_TEXT) -> str:
    return str(value if value is not None else "")[:limit]


def _required(stack_meta: dict | None) -> list[str]:
    return list((stack_meta or {}).get("required") or [])


def validate(report: dict, *, expected_stack: str | None = None, required=None) -> dict:
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise InvalidReport(f"not an Air-Gap Validation report (schema must be {SCHEMA})")
    tests = report.get("tests")
    if not isinstance(tests, list) or not tests:
        raise InvalidReport("the report has no tests")
    if len(tests) > MAX_TESTS:
        raise InvalidReport("the report has too many tests")
    if expected_stack and report.get("stack") and report["stack"] != expected_stack:
        raise InvalidReport(f"the report is for stack {report['stack']!r}, not {expected_stack!r}")
    clean = []
    for test in tests:
        if not isinstance(test, dict) or test.get("status") not in STATUSES or not test.get("id"):
            raise InvalidReport("every test needs an id and a status of " + ", ".join(STATUSES))
        clean.append({"id": _text(test["id"], 200), "group": _text(test.get("group"), 40),
                      "title": _text(test.get("title"), 300), "status": test["status"],
                      "detail": _text(test.get("detail"))})
    rows = lambda key, fields: [{f: (r.get(f) if isinstance(r.get(f), (int, bool)) else _text(r.get(f), 300))  # noqa: E731
                                 for f in fields} for r in (report.get(key) or [])[:1000] if isinstance(r, dict)]
    verdict = probe_module().compute_verdict(clean, required or [])
    summary = {status: sum(1 for t in clean if t["status"] == status) for status in STATUSES}
    return {
        "schema": SCHEMA, "stack": _text(report.get("stack"), 100), "host": _text(report.get("host"), 200),
        "runtime": _text(report.get("runtime"), 20), "host_egress": _text(report.get("host_egress"), 20),
        "started": _text(report.get("started"), 40), "finished": _text(report.get("finished"), 40),
        "observe_seconds": report.get("observe_seconds") if isinstance(report.get("observe_seconds"), int) else 0,
        "tests": clean,
        "attempts": rows("attempts", ("kind", "source", "destination", "proto", "count", "blocked")),
        "dns_queries": rows("dns_queries", ("source", "name", "category", "count")),
        "leaks": rows("leaks", ("source", "destination", "count")),
        "not_fully_offline": rows("not_fully_offline", ("id", "label", "offline")),
        "summary": summary,
        "claimed_verdict": _text(report.get("verdict"), 30),
        "verdict": verdict,
    }
