// Value: protects=the not-found page names the exact address that was tried, or a generic hint;
// fails_when=it shows a bare subdomain or prints "undefined." / "null." as an address;
// why_new=no frontend tests existed; seam=none; no_claim=how /login routes to this page.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import InvalidSubdomain from "../InvalidSubdomain";

describe("InvalidSubdomain", () => {
  it("names the full address that was tried", () => {
    render(<InvalidSubdomain subdomain="dpss" />);
    expect(screen.getByText("dpss.erpcore.tech")).toBeInTheDocument();
  });

  it("falls back to a generic message without a subdomain", () => {
    const { container } = render(<InvalidSubdomain />);
    expect(screen.getByText(/address isn't recognised/)).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/(undefined|null)\./);
  });
});
