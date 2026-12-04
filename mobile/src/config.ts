// Expo inlines EXPO_PUBLIC_* env vars into the bundle at build time. We read them
// directly (rather than via Constants.expoConfig.extra) because the Constants manifest
// can serve a stale value on web.
export const SCHOOL_CODE = process.env.EXPO_PUBLIC_SCHOOL_CODE || "demo";
export const SCHOOL_NAME = process.env.EXPO_PUBLIC_SCHOOL_NAME || "Erpcore School";
export const API_URL = process.env.EXPO_PUBLIC_API_URL || "http://localhost:8000/api/v1";

// DEV ONLY — hard-gated on __DEV__ (false in every release build), so a fake
// role can NEVER activate in production even if the env var leaks into a
// release bundle. `npm run device` sets it for on-device previews.
declare const __DEV__: boolean;
const IS_DEV = typeof __DEV__ !== "undefined" ? __DEV__ : false;
export const DEV_FAKE_ROLE: string | null =
  (IS_DEV && process.env.EXPO_PUBLIC_DEV_FAKE_ROLE) || null;
export const DEV_FORCE_2FA = IS_DEV && !!process.env.EXPO_PUBLIC_DEV_FORCE_2FA;

/** Fatal configuration problems. Non-empty in ANY build means "refuse to
 * run the app shell" (see App.tsx) — a release build pointed at localhost
 * or missing its school code is broken, and failing loudly at startup beats
 * mysterious per-screen errors. Pure function of env + build mode, so it is
 * unit-testable (see __tests__/config.test.ts). */
export function validateConfig(env: {
  apiUrl: string;
  schoolCode: string;
  devFakeRole?: string | null;
  devForce2fa?: boolean;
  isDev: boolean;
}): string[] {
  const problems: string[] = [];
  if (!env.schoolCode) problems.push("School code is not configured.");
  if (!env.apiUrl) {
    problems.push("API URL is not configured.");
  } else if (!env.isDev) {
    if (!/^https:\/\//i.test(env.apiUrl)) {
      problems.push("Release build must use an https:// API URL (tokens travel on every request).");
    }
    if (env.devFakeRole) problems.push("Dev fake-role flag is set in a release build.");
    if (env.devForce2fa) problems.push("Dev force-2FA flag is set in a release build.");
  }
  return problems;
}

/** Validate the live bundle config (reads raw env so leaked dev flags in a
 * release bundle are caught even though the gated exports above hide them). */
export function validateLiveConfig(): string[] {
  return validateConfig({
    apiUrl: API_URL,
    schoolCode: SCHOOL_CODE,
    devFakeRole: process.env.EXPO_PUBLIC_DEV_FAKE_ROLE || null,
    devForce2fa: !!process.env.EXPO_PUBLIC_DEV_FORCE_2FA,
    isDev: IS_DEV,
  });
}
// White-label contact/privacy links.
export const SUPPORT_EMAIL = process.env.EXPO_PUBLIC_SUPPORT_EMAIL || "support@erpcore.tech";
export const PRIVACY_URL = process.env.EXPO_PUBLIC_PRIVACY_URL || "https://erpcore.tech/privacy";
