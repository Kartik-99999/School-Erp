// Vanilla three.js hero scene — no react-three-fiber, no react-reconciler.
//
// Why: Next 15's app-router browser layer aliases bare `react` imports to its
// vendored React 19 build, from which Next strips
// `__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED`. Any react-reconciler
// (fiber v8's 0.29, and equally fiber v9's 19.x) reads that object at module
// scope and throws `Cannot read properties of undefined (reading
// 'ReactCurrentOwner')` during client-bundle evaluation, blanking the page.
// An issuer-scoped alias back to the project's React 18 cannot work either:
// React 18 elements (`react.element`) and React 19 elements
// (`react.transitional.element`) use different $$typeof symbols, and hooks
// would straddle two dispatcher owners. The hero is a self-contained particle
// field, so it is implemented directly on three.js (already a direct
// dependency): identical scene math, zero reconciler, two fewer dependencies.

import * as THREE from "three";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";

// Self-hosted via @fontsource-variable/bricolage-grotesque (imported in app/layout.tsx).
export const WORDMARK_FONT = "800 240px 'Bricolage Grotesque Variable', system-ui, sans-serif";

// Matches the landing page root (`bg-void`): the canvas covers the viewport
// behind transparent content, so an opaque void clear is pixel-identical to
// the previous alpha-blended output while keeping the bloom chain simple.
const CLEAR_COLOR = 0x08090d;
const CAMERA_Z = 9;
const CAMERA_FOV = 42;

function buildSprite(): THREE.CanvasTexture {
  const s = 64;
  const cv = document.createElement("canvas");
  cv.width = cv.height = s;
  const ctx = cv.getContext("2d")!;
  const g = ctx.createRadialGradient(s / 2, s / 2, 0, s / 2, s / 2, s / 2);
  g.addColorStop(0, "rgba(255,255,255,1)");
  g.addColorStop(0.35, "rgba(255,234,190,0.85)");
  g.addColorStop(1, "rgba(255,234,190,0)");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, s, s);
  return new THREE.CanvasTexture(cv);
}

function sampleText(text: string, worldWidth = 6.6, gap = 4): [number, number, number][] {
  const W = 1600, H = 440;
  const cv = document.createElement("canvas");
  cv.width = W; cv.height = H;
  const ctx = cv.getContext("2d")!;
  ctx.fillStyle = "#fff";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = WORDMARK_FONT;
  ctx.fillText(text, W / 2, H / 2 + 6);
  const d = ctx.getImageData(0, 0, W, H).data;
  const raw: [number, number][] = [];
  for (let y = 0; y < H; y += gap) for (let x = 0; x < W; x += gap) {
    if (d[(y * W + x) * 4 + 3] > 130) raw.push([x, y]);
  }
  let minx = 1e9, maxx = -1e9, miny = 1e9, maxy = -1e9;
  for (const [x, y] of raw) { if (x < minx) minx = x; if (x > maxx) maxx = x; if (y < miny) miny = y; if (y > maxy) maxy = y; }
  const scale = worldWidth / (maxx - minx || 1);
  const cx = (minx + maxx) / 2, cy = (miny + maxy) / 2;
  return raw.map(([x, y]) => [(x - cx) * scale, -(y - cy) * scale, (Math.random() - 0.5) * 0.35]);
}

interface WordmarkField {
  points: THREE.Points;
  targets: Float32Array;
  starts: Float32Array;
  seeds: Float32Array;
  count: number;
  t0: number | null;
}

function createWordmark(scene: THREE.Scene): WordmarkField {
  const t = sampleText("Erpcore");
  const count = t.length;
  const positions = new Float32Array(count * 3);
  const targets = new Float32Array(count * 3);
  const starts = new Float32Array(count * 3);
  const seeds = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    targets[i * 3] = t[i][0]; targets[i * 3 + 1] = t[i][1]; targets[i * 3 + 2] = t[i][2];
    const a = Math.random() * Math.PI * 2, r = 5 + Math.random() * 7;
    starts[i * 3] = Math.cos(a) * r;
    starts[i * 3 + 1] = (Math.random() - 0.5) * 9;
    starts[i * 3 + 2] = Math.sin(a) * r - 3;
    positions[i * 3] = starts[i * 3]; positions[i * 3 + 1] = starts[i * 3 + 1]; positions[i * 3 + 2] = starts[i * 3 + 2];
    seeds[i] = Math.random();
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const material = new THREE.PointsMaterial({
    size: 0.055,
    map: buildSprite(),
    color: "#FFDFA6",
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    sizeAttenuation: true,
    toneMapped: false,
  });
  const points = new THREE.Points(geometry, material);
  scene.add(points);
  return { points, targets, starts, seeds, count, t0: null };
}

interface DustField {
  points: THREE.Points;
  vel: Float32Array;
  count: number;
  settled: boolean;
}

function createDust(scene: THREE.Scene): DustField {
  const count = 900;
  const positions = new Float32Array(count * 3);
  const vel = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    positions[i * 3] = (Math.random() - 0.5) * 15;
    positions[i * 3 + 1] = (Math.random() - 0.5) * 9.5;
    positions[i * 3 + 2] = (Math.random() - 0.5) * 6 - 1;
    vel[i * 3] = (Math.random() - 0.5) * 0.012;
    vel[i * 3 + 1] = 0.012 + Math.random() * 0.04;
    vel[i * 3 + 2] = (Math.random() - 0.5) * 0.008;
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const material = new THREE.PointsMaterial({
    size: 0.034,
    map: buildSprite(),
    color: "#E9C879",
    transparent: true,
    opacity: 0.5,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    sizeAttenuation: true,
    toneMapped: false,
  });
  const points = new THREE.Points(geometry, material);
  scene.add(points);
  return { points, vel, count, settled: false };
}

export interface HeroScene {
  /** Reduced motion: freeze to the fully formed wordmark (rendered once). */
  setReduced(reduced: boolean): void;
  /** Hero scrolled out of view: stop the loop (zero GPU when unseen). */
  setVisible(visible: boolean): void;
  /** Brand font arrived: sample the wordmark and add the particle field. */
  setFontReady(): void;
  dispose(): void;
}

export function createHeroScene(
  container: HTMLElement,
  opts: { reduced: boolean; visible: boolean; onContextLost: () => void },
): HeroScene {
  let reduced = opts.reduced;
  let visible = opts.visible;
  let disposed = false;

  const renderer = new THREE.WebGLRenderer({ antialias: false, alpha: false, powerPreference: "high-performance" });
  renderer.setClearColor(CLEAR_COLOR, 1);
  renderer.toneMapping = THREE.NoToneMapping; // R3F `flat`
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const canvas = renderer.domElement;
  canvas.style.display = "block";
  canvas.style.width = "100%";
  canvas.style.height = "100%";
  container.appendChild(canvas);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(CAMERA_FOV, 1, 0.1, 100);
  camera.position.set(0, 0, CAMERA_Z);

  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  // UnrealBloomPass(resolution, strength, radius, threshold) — tuned to the
  // previous mipmap-blur bloom (intensity 0.7 / threshold 0.12 / radius 0.62).
  const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), 0.7, 0.62, 0.12);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());

  const dust = createDust(scene);
  let wordmark: WordmarkField | null = null;

  const pointer = { x: 99, y: 99 }; // far off-screen until the first move
  const onMove = (e: PointerEvent) => {
    pointer.x = (e.clientX / window.innerWidth) * 2 - 1;
    pointer.y = -(e.clientY / window.innerHeight) * 2 + 1;
  };
  // Track globally — the canvas sits behind the content layer, so it never
  // receives its own pointer events. Skipped under reduced motion.
  if (!reduced) window.addEventListener("pointermove", onMove);

  const onLost = (e: Event) => {
    e.preventDefault();
    opts.onContextLost();
  };
  canvas.addEventListener("webglcontextlost", onLost);

  // Visible world size at the wordmark plane (what R3F exposes as viewport).
  let viewW = 1, viewH = 1;
  const resize = () => {
    if (disposed) return;
    const w = Math.max(1, container.clientWidth);
    const h = Math.max(1, container.clientHeight);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(w, h, false);
    composer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    composer.setSize(w, h);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    viewH = 2 * Math.tan(THREE.MathUtils.degToRad(CAMERA_FOV / 2)) * CAMERA_Z;
    viewW = viewH * camera.aspect;
    if (!loopOn) renderOnce();
  };
  const ro = new ResizeObserver(resize);
  ro.observe(container);

  const clock = new THREE.Clock();
  let elapsed = 0; // advances only on rendered frames, like R3F's clock
  let raf = 0;
  let loopOn = false;

  const updateWordmark = (tt: number) => {
    if (!wordmark) return;
    const { points, targets, starts, seeds, count } = wordmark;
    if (wordmark.t0 === null) wordmark.t0 = tt;
    const t = tt - wordmark.t0;
    const arr = (points.geometry.attributes.position as THREE.BufferAttribute).array as Float32Array;
    const form = 2.9;
    // Fit the wordmark (sampled 6.6 units wide) to narrow screens.
    const fit = Math.min(1, (viewW * 0.88) / 6.6);
    points.scale.setScalar(fit);
    (points.material as THREE.PointsMaterial).size = 0.055 * Math.max(0.55, fit);
    // Cursor in the wordmark's local (unscaled) space.
    const px = (pointer.x * viewW) / 2 / fit;
    const py = (pointer.y * viewH) / 2 / fit;
    const repR2 = 1.35 * 1.35;
    const scrollY = window.scrollY;
    const vh = window.innerHeight || 800;
    const disperseInv = 1 - THREE.MathUtils.clamp(scrollY / (vh * 0.85), 0, 1);
    for (let i = 0; i < count; i++) {
      const sd = seeds[i];
      // Reduced motion: fully formed, no scatter/sway/scroll-dispersal.
      let p = reduced ? 1 : THREE.MathUtils.clamp((t - sd * 1.5) / form, 0, 1);
      p = p * p * (3 - 2 * p);
      p *= reduced ? 1 : disperseInv;
      const ix = i * 3, sw = 1 - p;
      const sx = starts[ix] + Math.sin(t * 0.6 + sd * 40) * sw * 1.5;
      const sy = starts[ix + 1] + Math.cos(t * 0.5 + sd * 30) * sw * 1.2;
      const sz = starts[ix + 2] + Math.sin(t * 0.4 + sd * 25) * sw * 1.0;
      const sh = reduced ? 0 : p * 0.015;
      let x = sx + (targets[ix] - sx) * p + Math.sin(t * 1.7 + sd * 60) * sh;
      let y = sy + (targets[ix + 1] - sy) * p + Math.cos(t * 1.7 + sd * 55) * sh;
      if (p > 0.55 && !reduced) {
        const dx = x - px, dy = y - py;
        const d2 = dx * dx + dy * dy;
        if (d2 < repR2 && d2 > 1e-4) {
          const f = (1 - d2 / repR2) * 0.95;
          const inv = 1 / Math.sqrt(d2);
          x += dx * inv * f; y += dy * inv * f;
        }
      }
      arr[ix] = x;
      arr[ix + 1] = y;
      arr[ix + 2] = sz + (targets[ix + 2] - sz) * p;
    }
    points.geometry.attributes.position.needsUpdate = true;
    if (!reduced) {
      points.rotation.y = Math.sin(t * 0.18) * 0.07;
      points.rotation.x = Math.sin(t * 0.12) * 0.03;
    }
  };

  const updateDust = (tt: number) => {
    // Reduced motion: render the initial drift field once, then freeze.
    if (reduced) {
      if (dust.settled) return;
      dust.settled = true;
      return;
    }
    const arr = (dust.points.geometry.attributes.position as THREE.BufferAttribute).array as Float32Array;
    for (let i = 0; i < dust.count; i++) {
      const ix = i * 3;
      arr[ix] += dust.vel[ix] + Math.sin(tt * 0.3 + i * 0.7) * 0.0025;
      arr[ix + 1] += dust.vel[ix + 1];
      arr[ix + 2] += dust.vel[ix + 2];
      if (arr[ix + 1] > 5.5) { arr[ix + 1] = -5.5; arr[ix] = (Math.random() - 0.5) * 15; }
      if (arr[ix] > 8.5) arr[ix] = -8.5;
      else if (arr[ix] < -8.5) arr[ix] = 8.5;
    }
    dust.points.geometry.attributes.position.needsUpdate = true;
  };

  const frame = () => {
    if (disposed) return;
    elapsed += Math.min(clock.getDelta(), 0.1);
    updateWordmark(elapsed);
    updateDust(elapsed);
    composer.render();
  };

  const renderOnce = () => {
    if (disposed) return;
    elapsed += Math.min(clock.getDelta(), 0.1);
    updateWordmark(elapsed);
    updateDust(elapsed);
    composer.render();
  };

  const loop = () => {
    if (disposed || !loopOn) return;
    frame();
    raf = requestAnimationFrame(loop);
  };

  const syncLoop = () => {
    const want = !reduced && visible;
    if (want && !loopOn) {
      loopOn = true;
      clock.getDelta();
      raf = requestAnimationFrame(loop);
    } else if (!want && loopOn) {
      loopOn = false;
      cancelAnimationFrame(raf);
      renderOnce(); // settle demand-mode state (e.g. snap to formed wordmark)
    }
  };

  // Initial sizing + first frame (demand mode renders exactly once here).
  resize();
  syncLoop();
  if (!loopOn) renderOnce();

  return {
    setReduced(next: boolean) {
      if (disposed || next === reduced) return;
      reduced = next;
      if (reduced) {
        window.removeEventListener("pointermove", onMove);
        pointer.x = 99; pointer.y = 99;
      } else {
        window.addEventListener("pointermove", onMove);
      }
      syncLoop();
      if (!loopOn) renderOnce();
    },
    setVisible(next: boolean) {
      if (disposed || next === visible) return;
      visible = next;
      syncLoop();
    },
    setFontReady() {
      if (disposed || wordmark) return;
      wordmark = createWordmark(scene);
      if (!loopOn) renderOnce();
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      loopOn = false;
      cancelAnimationFrame(raf);
      ro.disconnect();
      window.removeEventListener("pointermove", onMove);
      canvas.removeEventListener("webglcontextlost", onLost);
      scene.traverse((obj) => {
        const pts = obj as THREE.Points;
        if (pts.isPoints) {
          pts.geometry.dispose();
          const mat = pts.material as THREE.PointsMaterial;
          mat.map?.dispose();
          mat.dispose();
        }
      });
      composer.dispose();
      renderer.dispose();
      canvas.remove();
    },
  };
}
