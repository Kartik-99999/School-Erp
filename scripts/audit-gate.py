#!/usr/bin/env python3
"""npm audit gate (S02, hardened F2): fail on unapproved high/critical advisories.

Runs ``npm audit --json`` in the current directory (a frontend/ or mobile-
style package) and compares every high/critical finding against
``scripts/audit-exceptions.json`` (resolved relative to the repo root).

Fail-closed: anything unexpected fails the gate — npm missing/unrunnable,
empty output, network/registry errors, malformed JSON, unknown output
shapes, advisories in unrecognized formats, missing expiries. Silence is
never consent; only an explicitly approved, unexpired, in-scope exception
passes a finding.

Exit 0: no high/critical findings, or all are approved and unexpired.
Exit 1: everything else (see above).
Unused exceptions warn (stale entries should be pruned) but do not fail.

Usage (from the package directory):
    python3 ../scripts/audit-gate.py
"""

import datetime
import json
import subprocess
import sys
from pathlib import Path

GATE_SEVERITIES = {"high", "critical"}
ADVISORY_PREFIX = "https://github.com/advisories/"
NPM_TIMEOUT_SECONDS = 300


class AuditGateError(Exception):
    """The gate cannot establish a clean bill of health (fail closed)."""


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in [here.parent] + list(here.parent.parents):
        if (parent / ".git").exists():
            return parent
    return here.parent.parent


def load_exceptions() -> list:
    path = repo_root() / "scripts" / "audit-exceptions.json"
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise AuditGateError(f"exceptions file missing: {path}")
    except json.JSONDecodeError as e:
        raise AuditGateError(f"exceptions file is not valid JSON: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("exceptions"), list):
        raise AuditGateError("exceptions file must be {exceptions: [...]}")
    return data["exceptions"]


def run_npm_audit() -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["npm", "audit", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=NPM_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        raise AuditGateError("cannot execute `npm audit`: npm not found on PATH")
    except subprocess.TimeoutExpired:
        raise AuditGateError(
            f"`npm audit` timed out after {NPM_TIMEOUT_SECONDS}s (registry or hang?)"
        )
    except OSError as e:
        raise AuditGateError(f"cannot execute `npm audit`: {e}")


def parse_audit_output(stdout: str, stderr: str) -> dict:
    """GHSA id -> {severity, packages} for high/critical findings.

    Raises AuditGateError on anything that prevents a trustworthy verdict.
    """
    if not (stdout or "").strip():
        hint = (stderr or "").strip().splitlines()
        raise AuditGateError(
            "empty `npm audit` output — cannot verify (fail closed)"
            + (f"; stderr: {hint[0][:200]}" if hint else "")
        )
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        raise AuditGateError(
            f"could not parse `npm audit` output as JSON:\n{stdout[:500]}"
        )
    if not isinstance(data, dict):
        raise AuditGateError("unexpected `npm audit` shape: top level is not an object")
    if isinstance(data.get("error"), dict):
        err = data["error"]
        raise AuditGateError(
            f"`npm audit` reported an error instead of results "
            f"(code={err.get('code')}, summary={str(err.get('summary'))[:200]})"
        )
    if "advisories" in data and "vulnerabilities" not in data:
        raise AuditGateError(
            "unsupported `npm audit` format (npm v6 'advisories' shape); "
            "this gate requires the npm v7+ 'vulnerabilities' shape"
        )
    if not isinstance(data.get("vulnerabilities"), dict):
        raise AuditGateError(
            "unexpected `npm audit` shape: missing 'vulnerabilities' object"
        )
    vulns = data["vulnerabilities"]
    for name, entry in vulns.items():
        if not isinstance(entry, dict):
            raise AuditGateError(
                f"unexpected entry shape for package {name!r}: not an object"
            )
    findings: dict = {}
    edges: dict = {}
    for name, entry in vulns.items():
        if (entry.get("severity") or "").lower() not in GATE_SEVERITIES:
            continue
        edges[name] = set()
        for via in entry.get("via") or []:
            if not isinstance(via, dict):
                # Plain string = dependency edge toward the vulnerable
                # package (npm puts the advisory dict only on the direct
                # entry; ancestors inherit severity through string edges).
                if isinstance(via, str) and via:
                    edges[name].add(via)
                continue
            url = via.get("url") or ""
            if not url.startswith(ADVISORY_PREFIX):
                continue
            ghsa = url[len(ADVISORY_PREFIX):]
            slot = findings.setdefault(
                ghsa, {"severity": via.get("severity"), "packages": set()}
            )
            slot["packages"].add(name)
    # Attribute ancestors through their string edges (fixpoint; bounded).
    # This only widens the package list per advisory — the advisory itself
    # must still carry an explicit approval to pass.
    for _ in range(len(edges) + 1):
        progressed = False
        for name, deps in edges.items():
            for dep in deps:
                for slot in findings.values():
                    if dep in slot["packages"] and name not in slot["packages"]:
                        slot["packages"].add(name)
                        progressed = True
        if not progressed:
            break
    for name in edges:
        if not any(name in slot["packages"] for slot in findings.values()):
            # A high/critical entry we cannot attribute to a known advisory
            # ID must fail loudly — silently dropping it would pass the gate
            # on an unexamined finding.
            key = f"UNRECOGNIZED-ADVISORY:{name}"
            findings[key] = {
                "severity": vulns[name].get("severity"),
                "packages": {name},
            }
    return findings


def audit_findings() -> dict:
    proc = run_npm_audit()
    return parse_audit_output(proc.stdout, proc.stderr)


def evaluate(findings: dict, exceptions: list, dirname: str, today: str) -> tuple:
    """Pure verdict step. Returns (failed: bool, messages: list[str])."""
    by_id = {e["advisory"]: e for e in exceptions}
    messages = []
    if not findings:
        return False, ["audit-gate: no high/critical findings — PASS"]
    failed = False
    for ghsa, info in sorted(findings.items()):
        pkgs = ", ".join(sorted(info["packages"]))
        exc = by_id.get(ghsa)
        if exc is None:
            if ghsa.startswith("UNRECOGNIZED-ADVISORY:"):
                messages.append(
                    f"audit-gate: {info['severity']} finding in {pkgs} "
                    f"has no attributable GHSA advisory — FAIL"
                )
            else:
                messages.append(
                    f"audit-gate: UNAPPROVED {info['severity']} {ghsa} ({pkgs}) — FAIL"
                )
            failed = True
        elif exc.get("expires", "") < today:
            messages.append(
                f"audit-gate: EXPIRED exception {ghsa} "
                f"(expired {exc.get('expires')}) — FAIL"
            )
            failed = True
        elif dirname not in exc.get("dirs", [dirname]):
            messages.append(
                f"audit-gate: exception {ghsa} covers {exc.get('dirs')}, "
                f"not '{dirname}' — FAIL"
            )
            failed = True
        else:
            messages.append(
                f"audit-gate: approved {ghsa} ({pkgs}), "
                f"expires {exc['expires']} — ok"
            )
    for ghsa in sorted(set(by_id) - set(findings)):
        messages.append(
            f"audit-gate: note: exception {ghsa} matches no current finding (prune me)"
        )
    if not failed:
        messages.append("audit-gate: all high/critical findings approved — PASS")
    return failed, messages


def main() -> int:
    try:
        exceptions = load_exceptions()
        findings = audit_findings()
    except AuditGateError as e:
        print(f"audit-gate: {e} — FAIL")
        return 1
    failed, messages = evaluate(
        findings, exceptions, Path.cwd().name, datetime.date.today().isoformat()
    )
    for m in messages:
        print(m)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
