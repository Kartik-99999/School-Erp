"use client";

import { useEffect, useRef, useState } from "react";
import { createHeroScene, WORDMARK_FONT, type HeroScene } from "./heroScene";

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduced(mq.matches);
    const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

// Static backdrop shown when WebGL is unavailable (see useWebGLAvailable +
// the context-lost listener below): same void background + gold glow + brand
// wordmark, so the hero degrades to a readable still instead of an empty
// black layer. NOTE: this must be rendered INSTEAD of the Canvas — a native
// <canvas> fallback child is never displayed, so it cannot carry a
// WebGL-failure still.
export function HeroFallback() {
  return (
    <div
      data-testid="hero-fallback"
      className="flex h-full w-full items-center justify-center bg-void"
      style={{ background: "radial-gradient(60% 50% at 50% 42%, rgba(233,200,121,0.14), rgba(10,10,11,0) 70%), #0A0A0B" }}
    >
      <span className="font-display text-6xl font-extrabold tracking-tight text-warm md:text-7xl">
        Erpcore
      </span>
    </div>
  );
}

// Probe once: GPU-blocklisted browsers (or --disable-webgl) get the static
// fallback instead of mounting a Canvas whose context can never exist.
function useWebGLAvailable(): boolean | null {
  const [ok, setOk] = useState<boolean | null>(null);
  useEffect(() => {
    try {
      const cv = document.createElement("canvas");
      setOk(!!(cv.getContext("webgl2") || cv.getContext("webgl")));
    } catch {
      setOk(false);
    }
  }, []);
  return ok;
}

export default function ParticleHero() {
  // The wordmark is sampled from canvas text once, so wait for the brand font first —
  // otherwise the particles settle into a system-font "Erpcore". Give up after 2.5s.
  const [fontReady, setFontReady] = useState(false);
  const reduced = usePrefersReducedMotion();
  const webgl = useWebGLAvailable();
  // A live context can still die later (driver reset, tab pressure) — drop to
  // the still instead of freezing on a dead black canvas.
  const [contextLost, setContextLost] = useState(false);
  // Pause the render loop while the hero is scrolled out of view: same
  // visuals, zero GPU when nobody can see it.
  const wrapRef = useRef<HTMLDivElement>(null!);
  const mountRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<HeroScene | null>(null);
  const [visible, setVisible] = useState(true);
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(([e]) => setVisible(e.isIntersecting), {
      threshold: 0,
    });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  useEffect(() => {
    let done = false;
    const go = () => { if (!done) { done = true; setFontReady(true); } };
    document.fonts?.load(WORDMARK_FONT).then(go, go) ?? go();
    const t = window.setTimeout(go, 2500);
    return () => { done = true; window.clearTimeout(t); };
  }, []);

  const showFallback = webgl === false || contextLost;
  useEffect(() => {
    // Mount the imperative scene once the wrapper exists and WebGL is usable.
    // webgl starts as null (probe pending): mount optimistically so the first
    // frame paints without waiting a probe round-trip; the probe flips to the
    // fallback on the same commit if WebGL is truly missing.
    const mount = mountRef.current;
    if (!mount || showFallback) return;
    let scene: HeroScene;
    try {
      scene = createHeroScene(mount, {
        reduced,
        visible,
        onContextLost: () => setContextLost(true),
      });
    } catch {
      // Optimistic mount raced the WebGL probe and lost (or the driver
      // refused a context): fall back to the still instead of crashing.
      setContextLost(true);
      return;
    }
    sceneRef.current = scene;
    if (fontReady) scene.setFontReady();
    return () => {
      sceneRef.current = null;
      scene.dispose();
    };
    // Mount once; reduced/visible/fontReady flow through the setters below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showFallback]);
  useEffect(() => {
    sceneRef.current?.setReduced(reduced);
  }, [reduced]);
  useEffect(() => {
    sceneRef.current?.setVisible(visible);
  }, [visible]);
  useEffect(() => {
    if (fontReady) sceneRef.current?.setFontReady();
  }, [fontReady]);

  if (showFallback) {
    return (
      <div ref={wrapRef} style={{ width: "100%", height: "100%" }}>
        <HeroFallback />
      </div>
    );
  }
  return (
    <div ref={wrapRef} style={{ width: "100%", height: "100%" }}>
      <div ref={mountRef} style={{ width: "100%", height: "100%" }} />
    </div>
  );
}
