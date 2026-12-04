// Pure request-error helpers (no native imports, so vitest can cover them).

/** True when the failure is the network itself (no response at all). */
export function isNetworkError(error: any): boolean {
  return !!error && !error.response && (error.code === "ECONNABORTED" || !!error.request);
}

/** User-facing message for a failed request. */
export function requestErrorMessage(error: any, fallback: string): string {
  if (isNetworkError(error)) {
    return error.code === "ECONNABORTED"
      ? "Request timed out. Check your connection and retry."
      : "You're offline. Check your connection and retry.";
  }
  return error?.response?.data?.detail || error?.message || fallback;
}
