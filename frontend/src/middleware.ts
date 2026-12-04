import { withAuth } from "next-auth/middleware";
import { NextResponse } from "next/server";
import { getTenantSubdomain, tenantMatchesHost } from "@/lib/config";
import { buildCsp, generateNonce } from "@/lib/csp";

// Protected route prefixes (previously the withAuth matcher — now enforced
// in code because the matcher went wide for per-request nonces; see below).
// A path is protected when it equals a prefix or lives under it, matching
// the old `:path*` semantics (including bare `/admin`).
const PROTECTED_PREFIXES = [
  "/super-admin",
  "/admin",
  "/teacher",
  "/accountant",
  "/student",
  "/parent",
  "/dashboard",
];

function isProtectedPath(path: string): boolean {
  return PROTECTED_PREFIXES.some((p) => path === p || path.startsWith(`${p}/`));
}

export default withAuth(
  function middleware(req) {
    // Per-request CSP nonce (F5): mint, publish in the response policy, and
    // forward to Next's script pipeline via the x-nonce request header so
    // every inline <script> Next emits (flight data included) carries it.
    // Runs for every matched request — public pages included, because the
    // login portal renders tenant-controlled school names/logos.
    const nonce = generateNonce();
    const csp = buildCsp(nonce);
    const reqHeaders = new Headers(req.headers);
    reqHeaders.set("x-nonce", nonce);
    const pass = () =>
      NextResponse.next({
        request: { headers: reqHeaders },
        headers: { "Content-Security-Policy": csp },
      });
    const bounce = (url: string) => {
      const res = NextResponse.redirect(new URL(url, req.url));
      res.headers.set("Content-Security-Policy", csp);
      return res;
    };

    if (!isProtectedPath(req.nextUrl.pathname)) {
      return pass();
    }

    const token = req.nextauth.token;
    const path = req.nextUrl.pathname;

    if (!token) {
      return bounce("/login");
    }

    const role = token.role as string;
    const host = req.headers.get("host") || "";

    const isBaseDomain = !getTenantSubdomain(host);

    if (isBaseDomain && role !== "Super Admin" && role !== "Core Team") {
      return bounce("/unauthorized?reason=subdomain_required");
    }

    // Shared-cookie boundary (S11): a tenant session carried to another
    // school's subdomain (or an unknown host) serves nothing. Platform
    // sessions roam; the backend remains the final enforcer either way.
    if (!tenantMatchesHost(host, token.subdomain as string | null | undefined)) {
      return bounce("/unauthorized?reason=tenant_mismatch");
    }

    // Route Protection Logic
    if (path.startsWith("/super-admin") && role !== "Super Admin") {
      return bounce("/unauthorized");
    }

    if (path.startsWith("/admin") && role !== "School Admin") {
      return bounce("/unauthorized");
    }

    if (path.startsWith("/teacher") && role !== "Teacher") {
      return bounce("/unauthorized");
    }

    if (path.startsWith("/accountant") && role !== "Accountant") {
      return bounce("/unauthorized");
    }

    if (path.startsWith("/parent") && role !== "Parent") {
      return bounce("/unauthorized");
    }

    if (path.startsWith("/student") && role !== "Student") {
      return bounce("/unauthorized");
    }

    return pass();
  },
  {
    callbacks: {
      // Authorization is enforced inside the middleware body (per-path),
      // because the matcher below covers public pages too for nonces.
      authorized: () => true,
    },
  }
);

export const config = {
  // Wide matcher: every document response needs a fresh nonce + CSP.
  // Only data/static assets are excluded (API JSON, build output, images).
  // Auth gating moved into the body (isProtectedPath) — the old narrow
  // matcher would have left public pages nonce-less.
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"],
};
