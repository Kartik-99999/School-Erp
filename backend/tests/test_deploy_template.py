"""Deploy-template invariants (S19): the production .env template must never
silently weaken a security control (M2-S19-E1). Operators copy this file
verbatim, so an insecure default here IS the production posture."""

from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[2] / "deploy" / ".env.example"


def _assignments():
    values = {}
    for line in TEMPLATE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip()
    return values


def test_production_template_requires_admin_mfa():
    values = _assignments()
    assert values.get("ENVIRONMENT") == "production", "template must target production"
    assert values.get("REQUIRE_ADMIN_MFA") == "true", (
        "deploy/.env.example must explicitly require admin MFA — "
        "false/unset silently disables the S07 control in production"
    )
