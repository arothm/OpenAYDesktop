// Open AY Desktop landing page: the three.js hero scene, scroll and pointer motion, and the download button.
// The page works without this file (content is visible, links go to the latest release on GitHub); everything here adds to it.

window.__oay = true; // tells the page's fallback timer that this script is running
const REPO = "arothm/OpenAYDesktop";
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const finePointer = matchMedia("(hover: hover) and (pointer: fine)").matches;
const small = () => innerWidth < 760;

/* ---------------------------------------------------------------- download: the newest installer, straight from GitHub */
async function setupDownload() {
  const isWindows = /Windows/i.test(navigator.userAgent) || /Win/i.test(navigator.platform || "");
  if (!isWindows) document.getElementById("osNote").hidden = false;
  try {
    const r = await fetch(`https://api.github.com/repos/${REPO}/releases/latest`, { headers: { Accept: "application/vnd.github+json" } });
    if (!r.ok) return;
    const rel = await r.json();
    const exe = (rel.assets || []).find((a) => /\.exe$/i.test(a.name) && !/blockmap/i.test(a.name));
    if (!exe) return;
    const version = String(rel.tag_name || "").replace(/^v/, "");
    const mb = Math.round(exe.size / 1048576);
    document.querySelectorAll("[data-download]").forEach((a) => { a.href = exe.browser_download_url; a.setAttribute("download", ""); });
    const meta = `Version ${version} · Windows 10 and 11, 64-bit · ${mb} MB · Free`;
    document.getElementById("dlMeta").textContent = meta;
    document.querySelectorAll("[data-meta]").forEach((p) => (p.textContent = meta));
  } catch { /* offline or rate-limited: the links still open the latest release page */ }
}

/* ---------------------------------------------------------------- nav, reveal, counters */
function setupPage() {
  document.getElementById("year").textContent = new Date().getFullYear();
  const nav = document.getElementById("nav");
  const onScroll = () => nav.classList.toggle("scrolled", scrollY > 12);
  addEventListener("scroll", onScroll, { passive: true }); onScroll();

  const items = [...document.querySelectorAll(".reveal")];
  if (reduced || !("IntersectionObserver" in window)) { items.forEach((el) => el.classList.add("in")); return; }
  // siblings that appear together come in one after another
  items.forEach((el) => {
    const sibs = [...el.parentElement.children].filter((c) => c.classList.contains("reveal"));
    el.style.setProperty("--d", `${Math.min(sibs.indexOf(el), 6) * 0.07}s`);
  });
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
  }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
  items.forEach((el) => io.observe(el));

  const counters = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) { countUp(e.target); counters.unobserve(e.target); }
  }, { threshold: 0.6 });
  document.querySelectorAll("[data-count]").forEach((el) => counters.observe(el));
}

function countUp(el) {
  const to = parseFloat(el.dataset.count), dec = Number(el.dataset.dec || 0), pre = el.dataset.pre || "";
  const unit = el.querySelector("span"); const unitHTML = unit ? unit.outerHTML : "";
  const start = performance.now(), dur = 1400;
  const tick = (t) => {
    const k = Math.min(1, (t - start) / dur), e = 1 - Math.pow(1 - k, 3);
    el.innerHTML = pre + (to * e).toFixed(dec) + unitHTML;
    if (k < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/* ---------------------------------------------------------------- scroll-linked motion: the app frame flattens, shots drift */
function setupScrollMotion() {
  if (reduced) return;
  const frame = document.querySelector(".frame");
  const shots = [...document.querySelectorAll(".tour .shot")];
  let ticking = false;
  const update = () => {
    ticking = false;
    if (frame && !small()) {
      const r = frame.getBoundingClientRect();
      const k = Math.min(1, Math.max(0, 1 - (r.top - innerHeight * 0.18) / (innerHeight * 0.75)));
      frame.style.setProperty("--tilt", `${(14 * (1 - k)).toFixed(2)}deg`);
      frame.style.setProperty("--scale", (0.94 + 0.06 * k).toFixed(3));
    }
    for (const s of shots) {
      const r = s.getBoundingClientRect();
      const mid = (r.top + r.height / 2 - innerHeight / 2) / innerHeight;
      s.style.setProperty("--py", `${(mid * -24).toFixed(1)}px`);
    }
  };
  const onScroll = () => { if (!ticking) { ticking = true; requestAnimationFrame(update); } };
  addEventListener("scroll", onScroll, { passive: true }); addEventListener("resize", onScroll); update();
}

/* ---------------------------------------------------------------- cards: a soft spotlight and tilt under the pointer */
function setupCards() {
  if (!finePointer || reduced) return;
  document.querySelectorAll("[data-tilt]").forEach((card) => {
    card.addEventListener("pointermove", (e) => {
      const r = card.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
      card.style.setProperty("--mx", `${x * 100}%`); card.style.setProperty("--my", `${y * 100}%`);
      card.style.setProperty("--rx", `${((0.5 - y) * 5).toFixed(2)}deg`); card.style.setProperty("--ry", `${((x - 0.5) * 6).toFixed(2)}deg`);
    });
    card.addEventListener("pointerleave", () => { card.style.setProperty("--rx", "0deg"); card.style.setProperty("--ry", "0deg"); });
  });
}

/* ---------------------------------------------------------------- the three.js scene
   A main chat (the glowing core) with its subtasks on tilted orbits, light pulses travelling between them, inside a
   slow field of particles. It follows the pointer a little, drifts as you scroll, and stops drawing when off screen. */
async function setupScene() {
  const canvas = document.getElementById("scene");
  if (!canvas) return;
  let THREE;
  try { THREE = await import("https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.min.js"); }
  catch { return; } // the CSS glow behind the hero stays as it is

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
  renderer.setClearColor(0x000000, 0);
  const scene = new THREE.Scene();
  scene.fog = new THREE.FogExp2(0x07080b, 0.045);
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100);
  camera.position.set(0, 0.4, 11);

  const glowTexture = (() => {
    const c = document.createElement("canvas"); c.width = c.height = 128;
    const g = c.getContext("2d"), grd = g.createRadialGradient(64, 64, 0, 64, 64, 64);
    grd.addColorStop(0, "rgba(255,255,255,1)"); grd.addColorStop(0.25, "rgba(255,255,255,.55)"); grd.addColorStop(1, "rgba(255,255,255,0)");
    g.fillStyle = grd; g.fillRect(0, 0, 128, 128);
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
  })();
  const glow = (color, size, opacity = 1) => {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture, color, transparent: true, opacity, depthWrite: false, blending: THREE.AdditiveBlending }));
    s.scale.setScalar(size); return s;
  };

  const world = new THREE.Group(); scene.add(world);
  const INDIGO = new THREE.Color("#8b9cff"), VIOLET = new THREE.Color("#b59cff"), TEAL = new THREE.Color("#6fd3c4"), FILL = new THREE.Color("#5b67e8");

  // the core: a faceted shell with a glowing heart
  const core = new THREE.Group(); world.add(core);
  const shell = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(1.15, 1)),
    new THREE.LineBasicMaterial({ color: INDIGO, transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending }));
  core.add(shell);
  const inner = new THREE.Mesh(new THREE.IcosahedronGeometry(0.78, 3), new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    uniforms: { uTime: { value: 0 }, uA: { value: FILL }, uB: { value: TEAL } },
    vertexShader: `varying vec3 vN; varying vec3 vV; uniform float uTime;
      void main() { vN = normalize(normalMatrix * normal); vec4 mv = modelViewMatrix * vec4(position * (1.0 + 0.04 * sin(uTime * 1.6 + position.y * 4.0)), 1.0); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }`,
    fragmentShader: `varying vec3 vN; varying vec3 vV; uniform vec3 uA; uniform vec3 uB; uniform float uTime;
      void main() { float f = pow(1.0 - max(dot(vN, vV), 0.0), 2.2); vec3 c = mix(uA, uB, 0.5 + 0.5 * sin(uTime * 0.6 + vN.y * 2.0)); gl_FragColor = vec4(c * (0.25 + 1.4 * f), 0.18 + 0.75 * f); }`,
  }));
  core.add(inner);
  core.add(glow(FILL, 6, 0.38)); core.add(glow(INDIGO, 2.6, 0.5));

  // orbits with their subtasks
  const orbits = [
    { r: 2.6, tilt: [1.15, 0.2], speed: 0.32, color: INDIGO, n: 2 },
    { r: 3.5, tilt: [1.35, -0.55], speed: -0.22, color: VIOLET, n: 3 },
    { r: 4.5, tilt: [1.0, 0.75], speed: 0.15, color: TEAL, n: 2 },
  ];
  const nodes = [];
  for (const o of orbits) {
    const ring = new THREE.Group(); ring.rotation.set(o.tilt[0], o.tilt[1], 0); world.add(ring);
    const pts = []; for (let i = 0; i <= 160; i++) { const a = (i / 160) * Math.PI * 2; pts.push(new THREE.Vector3(Math.cos(a) * o.r, Math.sin(a) * o.r, 0)); }
    ring.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),
      new THREE.LineBasicMaterial({ color: o.color, transparent: true, opacity: 0.16, blending: THREE.AdditiveBlending })));
    for (let i = 0; i < o.n; i++) {
      const node = new THREE.Group();
      node.add(new THREE.Mesh(new THREE.SphereGeometry(0.09, 16, 16), new THREE.MeshBasicMaterial({ color: o.color })));
      node.add(glow(o.color, 0.7, 0.75));
      ring.add(node);
      nodes.push({ node, ring, o, phase: (i / o.n) * Math.PI * 2 + Math.random() * 0.6 });
    }
  }

  // links from the core to each subtask, with a pulse travelling along each one
  const linkGeo = new THREE.BufferGeometry(); const linkPos = new Float32Array(nodes.length * 6);
  linkGeo.setAttribute("position", new THREE.BufferAttribute(linkPos, 3));
  world.add(new THREE.LineSegments(linkGeo, new THREE.LineBasicMaterial({ color: INDIGO, transparent: true, opacity: 0.18, blending: THREE.AdditiveBlending })));
  const pulses = nodes.map((n) => { const p = glow(n.o.color, 0.45, 1); world.add(p); return { sprite: p, t: Math.random(), speed: 0.25 + Math.random() * 0.35, back: Math.random() < 0.5 }; });

  // the particle field
  const count = small() ? 700 : 1600;
  const pos = new Float32Array(count * 3), col = new Float32Array(count * 3);
  const palette = [INDIGO, VIOLET, TEAL, new THREE.Color("#ffffff")];
  for (let i = 0; i < count; i++) {
    const r = 6 + Math.pow(Math.random(), 0.7) * 16, th = Math.random() * Math.PI * 2, ph = Math.acos(2 * Math.random() - 1);
    pos.set([r * Math.sin(ph) * Math.cos(th), r * Math.cos(ph) * 0.6, r * Math.sin(ph) * Math.sin(th)], i * 3);
    const c = palette[Math.floor(Math.random() * (Math.random() < 0.85 ? 3 : 4))]; col.set([c.r, c.g, c.b], i * 3);
  }
  const pGeo = new THREE.BufferGeometry();
  pGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3)); pGeo.setAttribute("color", new THREE.BufferAttribute(col, 3));
  const field = new THREE.Points(pGeo, new THREE.PointsMaterial({ size: 0.07, map: glowTexture, vertexColors: true, transparent: true, opacity: 0.85, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true }));
  scene.add(field);

  // sizing: the scene sits in the upper part of the hero, behind the headline, a little smaller on phones
  const hero = canvas.parentElement;
  const resize = () => {
    const w = hero.clientWidth, h = hero.clientHeight;
    renderer.setPixelRatio(Math.min(devicePixelRatio || 1, small() ? 1.5 : 2));
    renderer.setSize(w, h, false);
    camera.aspect = w / h; camera.updateProjectionMatrix();
    const s = small() ? 0.62 : w < 1100 ? 0.82 : 1;
    world.scale.setScalar(s);
    world.position.y = small() ? -0.9 : 1.1;
  };
  new ResizeObserver(resize).observe(hero); resize();

  const pointer = { x: 0, y: 0, tx: 0, ty: 0 };
  if (finePointer) addEventListener("pointermove", (e) => { pointer.tx = e.clientX / innerWidth - 0.5; pointer.ty = e.clientY / innerHeight - 0.5; }, { passive: true });

  const a = new THREE.Vector3(), b = new THREE.Vector3();
  let visible = true, last = performance.now(), time = 0;
  const frame = (now) => {
    const dt = Math.min(0.05, (now - last) / 1000); last = now; time += dt;
    inner.material.uniforms.uTime.value = time;
    core.rotation.y += dt * 0.25; core.rotation.x = Math.sin(time * 0.3) * 0.25;
    for (const n of nodes) { const t = time * n.o.speed + n.phase; n.node.position.set(Math.cos(t) * n.o.r, Math.sin(t) * n.o.r, 0); }
    nodes.forEach((n, i) => {
      n.node.getWorldPosition(b); world.worldToLocal(b);
      linkPos.set([0, 0, 0, b.x, b.y, b.z], i * 6);
      const p = pulses[i]; p.t = (p.t + dt * p.speed) % 1; const k = p.back ? 1 - p.t : p.t;
      p.sprite.position.copy(a.set(0, 0, 0).lerp(b, k)); p.sprite.material.opacity = Math.sin(Math.PI * k);
    });
    linkGeo.attributes.position.needsUpdate = true;
    field.rotation.y += dt * 0.015; field.rotation.x = Math.sin(time * 0.05) * 0.05;
    pointer.x += (pointer.tx - pointer.x) * 0.04; pointer.y += (pointer.ty - pointer.y) * 0.04;
    const scroll = Math.min(1, scrollY / innerHeight);
    camera.position.x = pointer.x * 1.6; camera.position.y = 0.4 - pointer.y * 1.0 + scroll * 1.2; camera.position.z = 11 + scroll * 3;
    camera.lookAt(0, world.position.y * 0.55, 0);
    world.rotation.z = scroll * 0.35;
    renderer.render(scene, camera);
  };

  if (reduced) { frame(performance.now()); return; } // one still frame
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; }).observe(hero);
  renderer.setAnimationLoop((now) => { if (visible && !document.hidden) frame(now); else last = now; });
  canvas.style.opacity = 0; canvas.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 1600, easing: "ease-out", fill: "forwards" });
}

setupPage();
setupScrollMotion();
setupCards();
setupDownload();
setupScene();
