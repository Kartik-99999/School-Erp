import { describe, expect, it } from "vitest";
import { isNetworkError, requestErrorMessage } from "../src/lib/errors";

describe("isNetworkError", () => {
  it("flags request-without-response failures", () => {
    expect(isNetworkError({ request: {}, message: "Network Error" })).toBe(true);
    expect(isNetworkError({ code: "ECONNABORTED", message: "timeout" })).toBe(true);
  });

  it("does not flag server responses or empty values", () => {
    expect(isNetworkError({ response: { status: 500 } })).toBe(false);
    expect(isNetworkError({ response: { status: 401 } })).toBe(false);
    expect(isNetworkError(null)).toBe(false);
    expect(isNetworkError(undefined)).toBe(false);
    expect(isNetworkError({})).toBe(false);
  });
});

describe("requestErrorMessage", () => {
  it("gives offline/timeout copy for network failures", () => {
    expect(requestErrorMessage({ request: {} }, "Fallback")).toMatch(/offline/);
    expect(requestErrorMessage({ code: "ECONNABORTED" }, "Fallback")).toMatch(/timed out/);
  });

  it("prefers the server detail, then Error message, then fallback", () => {
    expect(
      requestErrorMessage({ response: { data: { detail: "Bad dues" } } }, "Fallback")
    ).toBe("Bad dues");
    expect(requestErrorMessage({ message: "boom" }, "Fallback")).toBe("boom");
    expect(requestErrorMessage({}, "Fallback")).toBe("Fallback");
  });
});
