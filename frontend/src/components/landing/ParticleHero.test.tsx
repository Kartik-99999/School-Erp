import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import ParticleHero, { HeroFallback } from "./ParticleHero";

// jsdom has no matchMedia; the hero reads it for reduced-motion support.
function mockMatchMedia(matches: boolean) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  });
}

describe("HeroFallback", () => {
  it("renders the brand wordmark", () => {
    render(<HeroFallback />);
    expect(screen.getByTestId("hero-fallback")).toHaveTextContent("Erpcore");
  });
});

describe("ParticleHero without WebGL", () => {
  beforeEach(() => {
    mockMatchMedia(false);
    // R3F measures its container via ResizeObserver, absent in jsdom.
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      }
    );
  });

  it("renders the static fallback instead of crashing", async () => {
    // jsdom provides no WebGL context, like a GPU-blocklisted browser.
    expect(HTMLCanvasElement.prototype.getContext.call(document.createElement("canvas") as any, "webgl2" as any)).toBeNull();
    render(<ParticleHero />);
    const el = await screen.findByTestId("hero-fallback", {}, { timeout: 5000 });
    expect(el).toHaveTextContent("Erpcore");
    // The still must be a real element, not <canvas> children (which browsers
    // never display) — and no doomed Canvas may mount beside it.
    expect(el.tagName).toBe("DIV");
    expect(document.querySelector("canvas")).toBeNull();
  });
});
