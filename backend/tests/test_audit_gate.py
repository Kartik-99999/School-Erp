"""audit-gate.py fail-closed regression tests (F2).

The gate must FAIL — never silently PASS — when npm cannot execute, output
is empty, the registry errors, JSON is malformed, the shape is unexpected,
an advisory is unattributable, or an exception is expired/missing/scope-wrong.
"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "audit-gate.py"


@pytest.fixture()
def gate():
    spec = importlib.util.spec_from_file_location("audit_gate", SCRIPTS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _via(ghsa, severity="high"):
    return {
        "name": "zod",
        "url": f"https://github.com/advisories/{ghsa}",
        "severity": severity,
        "range": "<4.6.6",
    }


def _audit_doc(vulns):
    return json.dumps({"vulnerabilities": vulns, "metadata": {}})


def _high_entry(ghsa="GHSA-mrhx-c7xc-m3w5", via=None):
    return {
        "severity": "high",
        "via": [{"node": "x"}] if via is None else via,
    }


def _run(doc=None, stderr="", exc=None):
    if exc is not None:
        raise exc
    return subprocess.CompletedProcess(
        ["npm", "audit", "--json"], 0, stdout=doc or "", stderr=stderr
    )


EXC = {
    "advisory": "GHSA-mrhx-c7xc-m3w5",
    "dirs": ["mobile"],
    "expires": "2099-01-01",
    "package": "zod",
    "installed": "3.25.76",
    "severity": "high",
    "scope": "test scope",
    "justification": "test justification",
    "compensating_controls": ["test control"],
    "owner": "owner@example.com",
    "approved_by": "owner@example.com",
    "approved_at": "2026-12-04",
}


def _locked_lookup(package):
    assert package == "zod"
    return {"3.25.76"}


def test_clean_audit_passes(gate, monkeypatch):
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(_audit_doc({})))
    assert gate.audit_findings() == {}


def test_approved_exception_passes(gate):
    findings = {"GHSA-mrhx-c7xc-m3w5": {"severity": "high", "packages": {"zod"}}}
    failed, msgs = gate.evaluate(
        findings, [EXC], "mobile", "2026-12-04", installed_lookup=_locked_lookup
    )
    assert failed is False
    assert any("PASS" in m for m in msgs)


def test_unapproved_high_fails(gate, monkeypatch):
    doc = _audit_doc({"zod": {"severity": "high", "via": [_via("GHSA-new")]}})
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    findings = gate.audit_findings()
    failed, msgs = gate.evaluate(findings, [EXC], "mobile", "2026-12-04")
    assert failed is True
    assert any("UNAPPROVED" in m for m in msgs)


def test_expired_exception_fails(gate):
    findings = {"GHSA-mrhx-c7xc-m3w5": {"severity": "high", "packages": {"zod"}}}
    old = dict(EXC, expires="2020-01-01")
    failed, msgs = gate.evaluate(findings, [old], "mobile", "2026-12-04")
    assert failed is True
    assert any("EXPIRED" in m for m in msgs)


def test_missing_expiry_fails(gate):
    findings = {"GHSA-mrhx-c7xc-m3w5": {"severity": "high", "packages": {"zod"}}}
    noexp = {k: v for k, v in EXC.items() if k != "expires"}
    failed, _ = gate.evaluate(findings, [noexp], "mobile", "2026-12-04")
    assert failed is True


def test_dir_mismatch_fails(gate):
    findings = {"GHSA-mrhx-c7xc-m3w5": {"severity": "high", "packages": {"zod"}}}
    failed, msgs = gate.evaluate(findings, [EXC], "frontend", "2026-12-04")
    assert failed is True
    assert any("not 'frontend'" in m for m in msgs)


def test_empty_stdout_fails_closed(gate, monkeypatch):
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run("", "npm ERR! boom"))
    with pytest.raises(gate.AuditGateError, match="empty.*output"):
        gate.audit_findings()


def test_npm_error_object_fails_closed(gate, monkeypatch):
    doc = json.dumps({"error": {"code": "ENETUNREACH", "summary": "network down"}})
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    with pytest.raises(gate.AuditGateError, match="ENETUNREACH"):
        gate.audit_findings()


def test_malformed_json_fails_closed(gate, monkeypatch):
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run("not json {{{"))
    with pytest.raises(gate.AuditGateError, match="could not parse"):
        gate.audit_findings()


def test_unknown_shape_fails_closed(gate, monkeypatch):
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(json.dumps({"foo": 1})))
    with pytest.raises(gate.AuditGateError, match="unexpected.*shape"):
        gate.audit_findings()


def test_npm6_advisories_shape_fails_closed(gate, monkeypatch):
    doc = json.dumps({"advisories": {"1": {"severity": "high"}}})
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    with pytest.raises(gate.AuditGateError, match="unsupported.*npm v6"):
        gate.audit_findings()


def test_npm_missing_fails_closed(gate, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("npm")

    monkeypatch.setattr(gate.subprocess, "run", boom)
    with pytest.raises(gate.AuditGateError, match="not found on PATH"):
        gate.run_npm_audit()


def test_npm_timeout_fails_closed(gate, monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(["npm"], 300)

    monkeypatch.setattr(gate.subprocess, "run", slow)
    with pytest.raises(gate.AuditGateError, match="timed out"):
        gate.run_npm_audit()


def test_unrecognized_advisory_url_fails(gate, monkeypatch):
    via = [{"name": "x", "url": "https://example.com/nope", "severity": "high"}]
    doc = _audit_doc({"pkg": {"severity": "critical", "via": via}})
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    findings = gate.audit_findings()
    assert "UNRECOGNIZED-ADVISORY:pkg" in findings
    failed, msgs = gate.evaluate(findings, [EXC], "mobile", "2026-12-04")
    assert failed is True
    assert any("no attributable GHSA" in m for m in msgs)


def test_high_entry_without_via_fails(gate, monkeypatch):
    doc = _audit_doc({"pkg": {"severity": "high", "via": []}})
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    findings = gate.audit_findings()
    assert "UNRECOGNIZED-ADVISORY:pkg" in findings


def test_transitive_string_edges_attribute(gate, monkeypatch):
    # npm shape: advisory dict only on the direct package; ancestors
    # inherit severity through string edges (real mobile/zod layout).
    doc = _audit_doc(
        {
            "zod": {"severity": "high", "via": [_via("GHSA-mrhx-c7xc-m3w5")]},
            "@expo/cli": {"severity": "high", "via": ["zod"]},
            "expo": {"severity": "high", "via": ["@expo/cli"]},
        }
    )
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    findings = gate.audit_findings()
    assert list(findings) == ["GHSA-mrhx-c7xc-m3w5"]
    assert findings["GHSA-mrhx-c7xc-m3w5"]["packages"] == {
        "zod",
        "@expo/cli",
        "expo",
    }
    failed, _ = gate.evaluate(
        findings, [EXC], "mobile", "2026-12-04", installed_lookup=_locked_lookup
    )
    assert failed is False


def test_dangling_edge_fails(gate, monkeypatch):
    doc = _audit_doc({"pkg": {"severity": "high", "via": ["ghost-missing"]}})
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    findings = gate.audit_findings()
    assert "UNRECOGNIZED-ADVISORY:pkg" in findings


def test_medium_and_low_ignored(gate, monkeypatch):
    doc = _audit_doc(
        {
            "a": {"severity": "medium", "via": [_via("GHSA-m", "medium")]},
            "b": {"severity": "low", "via": []},
        }
    )
    monkeypatch.setattr(gate, "run_npm_audit", lambda: _run(doc))
    assert gate.audit_findings() == {}


def test_corrupt_exceptions_file_fails(gate, monkeypatch, tmp_path):
    bad = tmp_path / "audit-exceptions.json"
    bad.write_text("{nope")
    monkeypatch.setattr(gate, "repo_root", lambda: tmp_path / "x")
    (tmp_path / "x" / "scripts").mkdir(parents=True)
    (tmp_path / "x" / "scripts" / "audit-exceptions.json").write_text("{nope")
    with pytest.raises(gate.AuditGateError, match="not valid JSON"):
        gate.load_exceptions()


def test_main_returns_1_on_gate_error(gate, monkeypatch, capsys):
    monkeypatch.setattr(
        gate, "load_exceptions", lambda: (_ for _ in ()).throw(gate.AuditGateError("x"))
    )
    assert gate.main() == 1
    assert "FAIL" in capsys.readouterr().out


def _finding():
    return {"GHSA-mrhx-c7xc-m3w5": {"severity": "high", "packages": {"zod"}}}


def test_pending_exception_rejected(gate):
    """G03: an exception without owner attestation FAILS — the gate can
    never approve by itself, no matter how complete the rest is."""
    pend = {k: v for k, v in EXC.items() if k not in ("approved_by", "approved_at")}
    failed, msgs = gate.evaluate(_finding(), [pend], "mobile", "2026-12-04")
    assert failed is True
    assert any("PENDING owner approval" in m for m in msgs)


def test_weasel_approval_rejected(gate):
    for weasel in ("TBD", "pending owner", "TODO sign-off", "N/A"):
        exc = dict(EXC, approved_by=weasel)
        failed, msgs = gate.evaluate(_finding(), [exc], "mobile", "2026-12-04")
        assert failed is True, weasel
        assert any("PENDING" in m for m in msgs)


def test_package_mismatch_rejected(gate):
    exc = dict(EXC, package="left-pad")
    failed, msgs = gate.evaluate(_finding(), [exc], "mobile", "2026-12-04")
    assert failed is True
    assert any("names package" in m for m in msgs)


def test_installed_drift_rejected(gate):
    failed, msgs = gate.evaluate(
        _finding(), [EXC], "mobile", "2026-12-04", installed_lookup=lambda p: {"9.9.9"}
    )
    assert failed is True
    assert any("re-review drift" in m for m in msgs)


def test_missing_lockfile_rejected(gate):
    def boom(package):
        raise gate.AuditGateError("cannot verify versions: lock missing")

    failed, msgs = gate.evaluate(_finding(), [EXC], "mobile", "2026-12-04", installed_lookup=boom)
    assert failed is True
    assert any("cannot verify versions" in m for m in msgs)


def test_installed_versions_reads_lockfile(gate, tmp_path, monkeypatch):
    lock = tmp_path / "package-lock.json"
    lock.write_text(
        json.dumps(
            {
                "packages": {
                    "": {},
                    "node_modules/zod": {"version": "3.25.76"},
                    "node_modules/expo/node_modules/zod": {"version": "3.25.70"},
                    "node_modules/zod2": {"version": "1.0.0"},
                }
            }
        )
    )
    monkeypatch.chdir(tmp_path)
    assert gate.installed_versions("zod") == {"3.25.76", "3.25.70"}


def test_schema_rejects_missing_keys(gate):
    bad = {k: v for k, v in EXC.items() if k != "scope"}
    with pytest.raises(gate.AuditGateError, match="missing required keys"):
        gate._validate_exception(bad, 0)


def test_schema_rejects_bad_dates(gate):
    bad = dict(EXC, expires="tomorrow-ish")
    with pytest.raises(gate.AuditGateError, match="not a valid YYYY-MM-DD"):
        gate._validate_exception(bad, 0)
    bad2 = dict(EXC, approved_at="12/04/2026")
    with pytest.raises(gate.AuditGateError, match="not a valid YYYY-MM-DD"):
        gate._validate_exception(bad2, 0)


def test_schema_rejects_bad_types(gate):
    bad = dict(EXC, dirs="mobile")
    with pytest.raises(gate.AuditGateError, match="non-empty list"):
        gate._validate_exception(bad, 0)
    bad2 = dict(EXC, compensating_controls="none")
    with pytest.raises(gate.AuditGateError, match="must be a list"):
        gate._validate_exception(bad2, 0)
    with pytest.raises(gate.AuditGateError, match="not an object"):
        gate._validate_exception(["nope"], 3)


def test_schema_accepts_valid_entry(gate):
    assert gate._validate_exception(dict(EXC), 0)["advisory"] == "GHSA-mrhx-c7xc-m3w5"
