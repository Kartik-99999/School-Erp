#!/usr/bin/env python3
"""Trivy ignore governance gate (G03): every `.trivyignore` line must be a
governed, explicitly approved, unexpired entry in
``scripts/trivy-exceptions.json`` — the same bar as the npm audit gate.

Trivy's own ignore file is a bare CVE list with no metadata, so this gate
(runs in CI WITHOUT docker, before images matter) enforces the governance
sidecar: strict schema, non-pending owner approval (approved_by +
approved_at, no weasel words), and a valid unexpired review_by date.
Pending, malformed, or expired governance FAILS. The gate can never
approve — approval is a human owner act recorded in the sidecar.

Exit 0: every ignore line governed + approved + current.
Exit 1: everything else.

Usage (from anywhere in the repo):
    python3 scripts/trivy-gate.py
"""

import datetime
import json
import sys
from pathlib import Path

PENDING_MARKERS = ("pending", "tbd", "todo", "xxx", "n/a", "none", "placeholder")
REQUIRED_KEYS = {
    "advisory",
    "package",
    "phantom_version",
    "installed",
    "severity",
    "scope",
    "justification",
    "evidence",
    "owner",
    "review_by",
    "retire_on",
}


class TrivyGateError(Exception):
    """Governance cannot be established (fail closed)."""


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in [here.parent] + list(here.parent.parents):
        if (parent / ".git").exists():
            return parent
    return here.parent.parent


def read_ignores(path: Path) -> list:
    """Non-comment, non-empty .trivyignore lines (CVE/GHSA ids)."""
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        raise TrivyGateError(f"ignore file missing: {path}")
    out = []
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _parse_date(value: str, field: str, advisory: str) -> None:
    try:
        datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise TrivyGateError(
            f"governance {advisory}: {field} {value!r} is not a valid YYYY-MM-DD date"
        )


def load_governance(path: Path) -> list:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise TrivyGateError(f"governance file missing: {path}")
    except json.JSONDecodeError as e:
        raise TrivyGateError(f"governance file is not valid JSON: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("exceptions"), list):
        raise TrivyGateError("governance file must be {exceptions: [...]}")
    out = []
    for i, entry in enumerate(data["exceptions"]):
        if not isinstance(entry, dict):
            raise TrivyGateError(f"exceptions[{i}] is not an object")
        missing = sorted(REQUIRED_KEYS - set(entry))
        if missing:
            raise TrivyGateError(
                f"exceptions[{i}] missing required keys: {', '.join(missing)}"
            )
        adv = entry["advisory"]
        for key in (
            "advisory",
            "package",
            "phantom_version",
            "installed",
            "severity",
            "scope",
            "justification",
            "owner",
        ):
            if not isinstance(entry[key], str) or not entry[key].strip():
                raise TrivyGateError(
                    f"governance {adv}: {key} must be a non-empty string"
                )
        for key in ("evidence", "retire_on"):
            if not isinstance(entry[key], list) or not entry[key]:
                raise TrivyGateError(
                    f"governance {adv}: {key} must be a non-empty list"
                )
        _parse_date(entry["review_by"], "review_by", adv)
        if "approved_at" in entry:
            _parse_date(entry["approved_at"], "approved_at", adv)
        out.append(entry)
    return out


def _is_pending(entry: dict) -> bool:
    by, at = entry.get("approved_by"), entry.get("approved_at")
    if not by or not at:
        return True
    blob = f"{by} {entry.get('owner', '')}".lower()
    return any(m in blob for m in PENDING_MARKERS)


def evaluate(ignores: list, entries: list, today: str) -> tuple:
    """Returns (failed: bool, messages: list[str])."""
    by_id = {e["advisory"]: e for e in entries}
    messages = []
    failed = False
    for adv in sorted(set(ignores)):
        exc = by_id.get(adv)
        if exc is None:
            messages.append(
                f"trivy-gate: .trivyignore entry {adv} has NO governance record — FAIL"
            )
            failed = True
        elif _is_pending(exc):
            messages.append(
                f"trivy-gate: {adv} is PENDING owner approval "
                f"(approved_by={exc.get('approved_by')!r}) — FAIL. A human owner "
                f"must attest in scripts/trivy-exceptions.json; this gate can "
                f"never approve."
            )
            failed = True
        elif exc["review_by"] < today:
            messages.append(
                f"trivy-gate: EXPIRED governance {adv} (review_by {exc['review_by']}) — FAIL"
            )
            failed = True
        else:
            messages.append(
                f"trivy-gate: governed {adv} ({exc['package']} phantom "
                f"{exc['phantom_version']}, installed {exc['installed']}) by "
                f"{exc['approved_by']} {exc['approved_at']}, review_by "
                f"{exc['review_by']} — ok"
            )
    for adv in sorted(set(by_id) - set(ignores)):
        messages.append(
            f"trivy-gate: note: governance {adv} matches no .trivyignore line (prune me)"
        )
    if not failed:
        messages.append("trivy-gate: all ignore entries governed + approved — PASS")
    return failed, messages


def main() -> int:
    root = repo_root()
    try:
        ignores = read_ignores(root / ".trivyignore")
        entries = load_governance(root / "scripts" / "trivy-exceptions.json")
    except TrivyGateError as e:
        print(f"trivy-gate: {e} — FAIL")
        return 1
    failed, messages = evaluate(ignores, entries, datetime.date.today().isoformat())
    for m in messages:
        print(m)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
