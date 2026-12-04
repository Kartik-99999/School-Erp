import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { validateConfig } from "../src/config";

describe("validateConfig", () => {
  it("accepts a complete production config", () => {
    expect(
      validateConfig({
        apiUrl: "https://api.erpcore.tech/api/v1",
        schoolCode: "demo",
        isDev: false,
      })
    ).toEqual([]);
  });

  it("accepts localhost + fake role in dev", () => {
    expect(
      validateConfig({
        apiUrl: "http://localhost:8000/api/v1",
        schoolCode: "demo",
        devFakeRole: "Student",
        devForce2fa: true,
        isDev: true,
      })
    ).toEqual([]);
  });

  it("rejects localhost API, leaked dev flags, and missing fields in release", () => {
    const problems = validateConfig({
      apiUrl: "http://localhost:8000/api/v1",
      schoolCode: "",
      devFakeRole: "Student",
      devForce2fa: true,
      isDev: false,
    });
    expect(problems).toHaveLength(4);
    expect(problems.join(" ")).toMatch(/https:\/\//);
    expect(problems.join(" ")).toMatch(/fake-role/);
    expect(problems.join(" ")).toMatch(/force-2FA/);
    expect(problems.join(" ")).toMatch(/School code/);
  });

  it("rejects any non-https API URL in release, allows it in dev", () => {
    expect(
      validateConfig({ apiUrl: "http://192.168.1.5:8000/api/v1", schoolCode: "demo", isDev: false })
    ).toHaveLength(1);
    expect(
      validateConfig({ apiUrl: "http://192.168.1.5:8000/api/v1", schoolCode: "demo", isDev: true })
    ).toEqual([]);
  });
});

describe("DEV_* gating", () => {
  const OLD_ENV = { ...process.env };

  beforeEach(() => {
    vi.resetModules();
    process.env.EXPO_PUBLIC_DEV_FAKE_ROLE = "Student";
  });

  afterEach(() => {
    process.env = { ...OLD_ENV };
    delete (globalThis as any).__DEV__;
    vi.resetModules();
  });

  it("fake role is null without __DEV__ (release-like) even when the env var is set", async () => {
    delete (globalThis as any).__DEV__;
    const cfg = await import("../src/config");
    expect(cfg.DEV_FAKE_ROLE).toBeNull();
    expect(cfg.DEV_FORCE_2FA).toBe(false);
  });

  it("fake role activates with __DEV__ set (dev/on-device preview)", async () => {
    (globalThis as any).__DEV__ = true;
    const cfg = await import("../src/config");
    expect(cfg.DEV_FAKE_ROLE).toBe("Student");
  });
});
