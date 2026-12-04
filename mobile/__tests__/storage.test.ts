import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-native", () => ({ Platform: { OS: "web" } }));

// Minimal Storage stand-ins (mobile tests run in node, no DOM).
function makeStore() {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => (m.has(k) ? m.get(k)! : null),
    setItem: (k: string, v: string) => void m.set(k, String(v)),
    removeItem: (k: string) => void m.delete(k),
    clear: () => m.clear(),
  };
}
vi.stubGlobal("sessionStorage", makeStore());
vi.stubGlobal("localStorage", makeStore());
vi.mock("expo-secure-store", () => ({
  getItemAsync: vi.fn(),
  setItemAsync: vi.fn(),
  deleteItemAsync: vi.fn(),
}));

import { deleteItem, getItem, setItem } from "../src/lib/storage";

describe("web token storage (S13)", () => {
  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
  });

  it("round-trips through sessionStorage, never localStorage", async () => {
    await setItem("erpcore.session", "tok");
    expect(sessionStorage.getItem("erpcore.session")).toBe("tok");
    expect(localStorage.getItem("erpcore.session")).toBeNull();
    expect(await getItem("erpcore.session")).toBe("tok");
    await deleteItem("erpcore.session");
    expect(sessionStorage.getItem("erpcore.session")).toBeNull();
    expect(await getItem("erpcore.session")).toBeNull();
  });
});
