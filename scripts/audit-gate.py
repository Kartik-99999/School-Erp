#!/usr/bin/env python3
"""npm audit gate (S02): fail on unapproved high/critical advisories.

Runs ``npm audit --json`` in the current directory (a frontend/ or mobile-
style package) and compares every high/critical finding against
``scripts/audit-exceptions.json`` (resolved relative to the repo root).

Exit 0: no high/critical findings, or all are approved and unexpired.
Exit 1: any unapproved high/critical, or any exception past its expiry.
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


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in [here.parent] + list(here.parent.parents):
        if (parent / ".git").exists():
            return parent
    return here.parent.parent


def load_exceptions() -> list:
    path = repo_root() / "scripts" / "audit-exceptions.json"
    return json.loads(path.read_text()).get("exceptions", [])


def audit_findings() -> dict:
    """GHSA id -> {severity, packages} for high/critical findings."""
    proc = subprocess.run(
        ["npm", "audit", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        print(f"audit-gate: could not parse npm audit output:\n{proc.stdout[:500]}")
        sys.exit(1)
    findings: dict = {}
    vulns = data.get("vulnerabilities") or {}
    for name, entry in vulns.items():
        if (entry.get("severity") or "").lower() not in GATE_SEVERITIES:
            continue
        for via in entry.get("via") or []:
            if not isinstance(via, dict):
                continue  # plain string = dependency edge, not an advisory
            url = via.get("url") or ""
            if not url.startswith(ADVISORY_PREFIX):
                continue
            ghsa = url[len(ADVISORY_PREFIX):]
            slot = findings.setdefault(
                ghsa, {"severity": via.get("severity"), "packages": set()}
            )
            slot["packages"].add(name)
    return findings


def main() -> int:
    today = datetime.date.today().isoformat()
    dirname = Path.cwd().name
    exceptions = {e["advisory"]: e for e in load_exceptions()}
    findings = audit_findings()
    if not findings:
        print("audit-gate: no high/critical findings — PASS")
        return 0
    failed = False
    for ghsa, info in sorted(findings.items()):
        exc = exceptions.get(ghsa)
        pkgs = ", ".join(sorted(info["packages"]))
        if exc is None:
            print(f"audit-gate: UNAPPROVED {info['severity']} {ghsa} ({pkgs}) — FAIL")
            failed = True
        elif exc.get("expires", "") < today:
            print(f"audit-gate: EXPIRED exception {ghsa} (expired {exc.get('expires')}) — FAIL")
            failed = True
        elif dirname not in exc.get("dirs", [dirname]):
            print(f"audit-gate: exception {ghsa} covers {exc.get('dirs')}, not '{dirname}' — FAIL")
            failed = True
        else:
            print(f"audit-gate: approved {ghsa} ({pkgs}), expires {exc['expires']} — ok")
    unused = sorted(set(exceptions) - set(findings))
    for ghsa in unused:
        print(f"audit-gate: note: exception {ghsa} matches no current finding (prune me)")
    if not failed:
        print("audit-gate: all high/critical findings approved — PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
