"""trivy-gate.py governance tests (G03): every .trivyignore line must be a
governed, explicitly approved, unexpired entry. Pending, malformed, or
expired governance fails — the gate can never approve by itself."""

import importlib.util
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parents[2] / "scripts" / "trivy-gate.py"


@pytest.fixture()
def gate():
    spec = importlib.util.spec_from_file_location("trivy_gate", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _entry(**kw):
    base = {
        "advisory": "CVE-2025-47273",
        "package": "setuptools",
        "phantom_version": "70.3.0",
        "installed": "84.2.1",
        "severity": "high",
        "scope": "test scope",
        "justification": "test justification",
        "evidence": ["test evidence"],
        "owner": "owner@example.com",
        "review_by": "2099-01-01",
        "retire_on": ["test trigger"],
        "approved_by": "owner@example.com",
        "approved_at": "2026-12-04",
    }
    base.update(kw)
    return base


def test_approved_governance_passes(gate):
    failed, msgs = gate.evaluate(["CVE-2025-47273"], [_entry()], "2026-12-04")
    assert failed is False
    assert any("PASS" in m for m in msgs)


def test_unregistered_ignore_fails(gate):
    failed, msgs = gate.evaluate(["CVE-2099-00000"], [_entry()], "2026-12-04")
    assert failed is True
    assert any("NO governance record" in m for m in msgs)


def test_pending_approval_fails(gate):
    pend = {k: v for k, v in _entry().items() if k not in ("approved_by", "approved_at")}
    failed, msgs = gate.evaluate(["CVE-2025-47273"], [pend], "2026-12-04")
    assert failed is True
    assert any("PENDING owner approval" in m for m in msgs)


def test_weasel_approval_fails(gate):
    exc = _entry(approved_by="TBD")
    failed, msgs = gate.evaluate(["CVE-2025-47273"], [exc], "2026-12-04")
    assert failed is True
    assert any("PENDING" in m for m in msgs)


def test_expired_review_fails(gate):
    exc = _entry(review_by="2020-01-01")
    failed, msgs = gate.evaluate(["CVE-2025-47273"], [exc], "2026-12-04")
    assert failed is True
    assert any("EXPIRED" in m for m in msgs)


def test_malformed_entries_fail(gate, tmp_path):
    bad_keys = dict(_entry())
    del bad_keys["scope"]
    with pytest.raises(gate.TrivyGateError, match="missing required keys"):
        gate.load_governance(_write(tmp_path, [bad_keys]))
    bad_date = _entry(review_by="someday")
    with pytest.raises(gate.TrivyGateError, match="not a valid YYYY-MM-DD"):
        gate.load_governance(_write(tmp_path, [bad_date]))
    bad_list = _entry(evidence="trust me")
    with pytest.raises(gate.TrivyGateError, match="non-empty list"):
        gate.load_governance(_write(tmp_path, [bad_list]))


def _write(tmp_path, entries):
    import json

    p = tmp_path / "trivy-exceptions.json"
    p.write_text(json.dumps({"exceptions": entries}))
    return p


def test_missing_files_fail_closed(gate, tmp_path):
    with pytest.raises(gate.TrivyGateError, match="missing"):
        gate.read_ignores(tmp_path / "nope")
    with pytest.raises(gate.TrivyGateError, match="missing"):
        gate.load_governance(tmp_path / "nope.json")


def test_ignore_parsing_skips_comments(gate, tmp_path):
    p = tmp_path / ".trivyignore"
    p.write_text("# comment\n\nCVE-2025-47273\n  \nGHSA-x\n")
    assert gate.read_ignores(p) == ["CVE-2025-47273", "GHSA-x"]


def test_live_repo_state_is_pending(gate):
    """The real tree right now: three governed-but-PENDING entries. This
    pins the honest state — it FAILS (pending) until a human owner
    attests in scripts/trivy-exceptions.json. Do not 'fix' by attesting."""
    import subprocess

    proc = subprocess.run(
        ["python3", str(GATE)], capture_output=True, text=True, cwd=GATE.parents[1]
    )
    assert proc.returncode == 1
    assert "PENDING owner approval" in proc.stdout
