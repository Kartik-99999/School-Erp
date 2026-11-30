// Value: protects=the school login shows only real tenant identity, never invented initials;
// fails_when=a placeholder crest such as "SCH" comes back when the school name is unknown;
// why_new=no frontend tests existed; seam=none; no_claim=logo loading from the school's CDN.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import SchoolForm from "../SchoolForm";

describe("SchoolForm crest", () => {
  it("shows no crest when the school could not be resolved", () => {
    render(<SchoolForm school={{ subdomain: "dps" }} />);
    expect(screen.queryByText("SCH")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("School portal");
  });

  it("derives the crest from the school's real name", () => {
    render(<SchoolForm school={{ subdomain: "dps", name: "Delhi Public School" }} />);
    expect(screen.getByText("DP")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Delhi Public School");
  });
});
