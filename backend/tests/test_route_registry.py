"""S06 route-registry gate: every FastAPI operation must carry authentication
and tenant scoping, or be on the reviewed exemption list.

Walks the live route tree (the same objects that serve traffic, including
the lazily-included v1 routers) and resolves each operation's dependency
callables. A new endpoint without auth fails here until it is either
protected or explicitly reviewed into PUBLIC/NO_TENANT_SCOPE below.

Pure test (no DB): runs everywhere, including without Postgres.
"""

from fastapi.routing import APIRoute

from app.main import app

# Dependency callables that prove JWT authentication on an operation.
AUTH_MARKERS = {
    "role_checker",  # deps.require_roles([...])
    "get_current_user_token_data",
    "get_current_active_user",
    "get_user_school_id",
    "require_super_admin",
    "_enrollment_user",  # 2FA setup/enable: access token OR setup ticket
}

# Dependency callables that prove RLS tenant activation on an operation.
# (_enrollment_user scopes internally via set_tenant_context_or_bypass or
# _scope_preauthed_session — verified by reading two_factor.py.)
TENANT_MARKERS = {
    "set_tenant_context",
    "set_tenant_context_or_bypass",
    "get_current_tenant_id",
    "get_super_admin_db",
    "_enrollment_user",
}

# Reviewed operations with NO JWT dependency (module.endpoint):
# - login/refresh/forgot/confirm/signup/lookup/enquiry: public by design.
# - logout: the refresh token in the body IS the credential (hash lookup).
# - razorpay_webhook: HMAC-signed, per-school secret, school in path.
# - two_factor_verify_login: mfa_token + TOTP/recovery code in the body.
PUBLIC = {
    "auth.login_access_token",
    "auth.refresh_access_token",
    "auth.logout",
    "auth.forgot_password",
    "auth.reset_password_confirm",
    "schools.signup_school",
    "schools.lookup_school",
    "admissions.create_public_enquiry",
    "fees.razorpay_webhook",
    "two_factor.two_factor_verify_login",
    # Infra probes (no tenant data; scraped by load balancers / Prometheus).
    "main.health_check",
    "main.readiness_check",
    "main.metrics_endpoint",
}

# Reviewed JWT operations that intentionally skip RLS activation.
NO_TENANT_SCOPE = {
    # External read-only API call; touches no tenant tables.
    "library.lookup_isbn",
}


def _walk(node, out):
    for r in getattr(node, "routes", []) or []:
        if isinstance(r, APIRoute):
            out.append(r)
        elif type(r).__name__ == "_IncludedRouter":
            _walk(r.original_router, out)
        elif hasattr(r, "routes"):
            _walk(r, out)


def _calls(route):
    found = set()

    def rec(dep):
        c = getattr(dep, "call", None)
        if c is not None:
            found.add(getattr(c, "__name__", "?"))
        for sub in getattr(dep, "dependencies", []) or []:
            rec(sub)

    rec(route.dependant)
    return found


def _inventory():
    routes = []
    for r in app.routes:
        if type(r).__name__ == "_IncludedRouter":
            _walk(r.original_router, routes)
        elif isinstance(r, APIRoute):
            routes.append(r)
    return routes


def test_registry_walker_sees_the_tree():
    routes = _inventory()
    assert len(routes) >= 200, f"walker broken? only {len(routes)} operations found"


def test_every_operation_authenticated_or_reviewed():
    offenders = []
    for rt in _inventory():
        key = f"{rt.endpoint.__module__.split('.')[-1]}.{rt.endpoint.__name__}"
        if not (_calls(rt) & AUTH_MARKERS) and key not in PUBLIC:
            offenders.append(f"{sorted(rt.methods)} {key}")
    assert not offenders, "operations without auth (protect or review into PUBLIC):\n" + "\n".join(
        offenders
    )


def test_public_exemptions_all_still_exist():
    seen = {
        f"{rt.endpoint.__module__.split('.')[-1]}.{rt.endpoint.__name__}" for rt in _inventory()
    }
    stale = sorted(PUBLIC - seen)
    assert not stale, f"stale PUBLIC entries (endpoint renamed/removed?): {stale}"


def test_every_authed_operation_tenant_scoped_or_reviewed():
    offenders = []
    for rt in _inventory():
        key = f"{rt.endpoint.__module__.split('.')[-1]}.{rt.endpoint.__name__}"
        calls = _calls(rt)
        if (calls & AUTH_MARKERS) and not (calls & TENANT_MARKERS) and key not in NO_TENANT_SCOPE:
            offenders.append(key)
    assert (
        not offenders
    ), "JWT operations without tenant activation (scope or review):\n" + "\n".join(offenders)


def test_tenant_exemptions_all_still_exist():
    seen = {
        f"{rt.endpoint.__module__.split('.')[-1]}.{rt.endpoint.__name__}" for rt in _inventory()
    }
    stale = sorted(NO_TENANT_SCOPE - seen)
    assert not stale, f"stale NO_TENANT_SCOPE entries: {stale}"
