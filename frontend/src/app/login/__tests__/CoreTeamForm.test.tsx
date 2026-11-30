// Value: protects=a school account signing in on the platform address is signed out and told its
// real school address, and a network failure shows an actionable message;
// fails_when=the bounce message reverts to the current host / "undefined.", the sign-out is skipped
// or sent as a bare POST without NextAuth's CSRF token,
// or the catch path breaks; why_new=no frontend tests existed; seam=none;
// no_claim=the real NextAuth backend (signIn and fetch are mocked; unit only).
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const signIn = vi.fn();
const signOut = vi.fn();
vi.mock("next-auth/react", () => ({
  signIn: (...args: unknown[]) => signIn(...args),
  signOut: (...args: unknown[]) => signOut(...args),
}));
vi.mock("@/lib/axios", () => ({ clearTokenCache: vi.fn() }));

import CoreTeamForm from "../CoreTeamForm";

function submit() {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "teacher@dps.test" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret123" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("CoreTeamForm", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    signIn.mockReset();
    signOut.mockReset();
    signOut.mockResolvedValue(undefined);
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("signs a school account out and names its school address", async () => {
    signIn.mockResolvedValue({ ok: true, error: null });
    fetchMock.mockImplementation(async (url: string) => {
      if (url === "/api/auth/session") {
        return { json: async () => ({ user: { role: "Teacher", subdomain: "dps" } }) };
      }
      return { json: async () => ({}) };
    });

    render(<CoreTeamForm />);
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This account belongs to a school. Sign in at dps.erpcore.tech instead."
    );
    // Through NextAuth's signOut() (which sends the CSRF token), not a bare POST it would ignore.
    expect(signOut).toHaveBeenCalledWith({ redirect: false });
    expect(fetchMock).not.toHaveBeenCalledWith("/api/auth/signout", expect.anything());
  });

  it("explains a network failure in plain words", async () => {
    signIn.mockRejectedValue(new TypeError("Failed to fetch"));

    render(<CoreTeamForm />);
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't reach the Erpcore server. Check your connection and try again."
    );
  });
});
