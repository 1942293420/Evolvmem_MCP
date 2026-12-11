// All layers are generated locally. The moving foreground is the only pickable layer.
(() => {
  "use strict";
  if (
    typeof window === "undefined" ||
    !window.document?.querySelector ||
    !window.EvolvMemV2?.isProduction?.() ||
    !window.document?.getElementById?.("workspace-main")?.classList ||
    !window.document?.getElementById?.("top-nav")?.before
  )
    return;
  const tau = 2 * Math.PI;
  const random = (seed) => () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
  const clamp = (v) => Math.max(0, Math.min(1, v));
  const soft = (v) => {
    v = clamp(v);
    return v * v * (3 - 2 * v);
  };
  function frame(w, h, open) {
    const phone = w <= 700,
      wide = w / h > 1.7;
    const x = w * (open || phone ? 0.5 : 0.665),
      y = h * (open ? (phone ? 0.457 : 0.448) : phone ? 0.507 : 0.498);
    return {
      w,
      h,
      open,
      phone,
      x,
      y,
      radius: w * (open ? (wide ? 0.536 : 0.586) : phone ? 0.6 : 0.365),
      depth: h * (open ? 0.287 : phone ? 0.21 : 0.34),
      size: Math.min(Math.max(0.68, Math.sqrt((w * h) / 1000000)), 1.5),
    };
  }
  function glow(ctx, x, y, w, h, c, a = 1) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(w, h);
    const v = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
    v.addColorStop(0, c);
    v.addColorStop(0.28, c + "a3");
    v.addColorStop(0.6, c + "32");
    v.addColorStop(1, c + "00");
    ctx.fillStyle = v;
    ctx.globalAlpha = a;
    ctx.fillRect(-1, -1, 2, 2);
    ctx.restore();
  }
  function ray(c, x, y, size, aspect = 1) {
    c.save();
    c.translate(x, y);
    c.scale(size, size);
    c.fillStyle = "#fff6df";
    for (let i = 0; i < 4; i++) {
      const len = i % 2 === 0 ? 1 : aspect,
        thickness = aspect > 1 ? 0.021 : 0.055;
      c.beginPath();
      c.moveTo(0, -len);
      c.quadraticCurveTo(thickness, -0.04, 0.08, 0);
      c.lineTo(-0.08, 0);
      c.quadraticCurveTo(-thickness, -0.04, 0, -len);
      c.fill();
      c.rotate(Math.PI * 0.5);
    }
    c.restore();
  }
  function surface(w, h) {
    const s = document.createElement("canvas");
    s.width = w;
    s.height = h;
    return s;
  }
  const seeds = random(9853);
  const noise = new Float32Array(65536);
  for (let i = 0; i < noise.length; i++) noise[i] = seeds() - 0.5;
  function n(x, y) {
    let a = Math.floor(x),
      b = Math.floor(y),
      u = x - a,
      v = y - b;
    u = u * u * (3 - 2 * u);
    v = v * v * (3 - 2 * v);
    const l = a & 255,
      r = (a + 1) & 255,
      top = (b & 255) << 8,
      bot = ((b + 1) & 255) << 8;
    return (
      (noise[l | top] * (1 - u) + noise[r | top] * u) * (1 - v) +
      (noise[l | bot] * (1 - u) + noise[r | bot] * u) * v
    );
  }
  function clouds(x, y, k = 5) {
    let c = 0,
      p = 0.58;
    for (let i = 0; i < k; i++) {
      c += n(x, y) * p;
      const t = x * 1.64 + y * 1.24;
      x = t + 26;
      y = y * 1.64 - (t - y * 1.24) * 0.756 + 13;
      p *= 0.565;
    }
    return c;
  }
  const arc = (u) => 0.69 * u * u + 0.21 * u ** 4;
  // A dyed, fine-grained sky. Domain warping keeps the wispy bands continuous at arbitrary aspect ratios.
  function atmosphere(ctx, v, theme) {
    const { w, h, open, phone, x, y, radius: R, depth: H } = v;
    const rate = Math.min(1.22, Math.sqrt(585000 / (w * h)));
    const W = Math.round(w * rate),
      L = Math.round(h * rate),
      s = surface(W, L),
      t = s.getContext("2d");
    const img = t.createImageData(W, L),
      px = img.data,
      r = random(45389);
    const graphite = theme === "dark";
    let p = 0;
    for (let j = 0; j < L; j++) {
      let b = j / L,
        py = (b * h - y) / H;
      for (let i = 0; i < W; i++) {
        const a = i / W,
          u = (a * w - x) / R,
          abs = Math.abs(u),
          z = py - arc(u);
        const d = Math.exp(-u * u * 1.5),
          neb = soft((b - 0.06) * 3.1) * soft((0.935 - b) * 4.6) * (open || phone ? 1 : soft((a - 0.16) * 3.6));
        const f = n(4 * u + 40, 1.2 * z + 7),
          m = clouds(u * 3.3 + 18, 1.33 * z + 3.2 + f * 0.73);
        const q = clouds(u * 7.5 - 3 + m * 0.85, z * 2.3 + m * 2.3 + 2, 6);
        const ridge = Math.exp(-Math.abs(z - 0.06 + m * 0.27 + q * 0.28) * 5.1);
        const filament = Math.exp(-Math.abs(z - 0.1 + q * 0.47 + m * 0.61) * 8);
        const field = Math.exp(-Math.pow(z - 0.19, 2) * 1.54);
        const veil = clamp(0.7 - Math.abs(m + q * 0.4));
        const rim = Math.exp(-u * u * 8 - z * z * 10);
        const scattering = 0.48 + veil * 0.55 + m * 0.69 + q * 0.86;
        const haze =
          neb *
          Math.max(
            0,
            (ridge * 42 + field * 37 + filament * 23 + 9) * (0.68 + 0.4 * d) * scattering + 7 * m + 8 * q,
          );
        const grain = (r() + r() - 1) * (2.9 + neb * 4);
        const tint = Math.sin(a * 6.4 + z * 0.23 + m * 0.8) * 0.5 + 0.5;
        const gold = rim * 41 + Math.max(0, tint - 0.28) * haze * 0.14;
        const light = haze * 0.93 + grain + neb * 2.2;
        let rr = 9 + light + gold,
          gg = 10 + light * 1.018 + gold * 0.84,
          bb = 12 + light * 1.07 + gold * 0.61;
        if (!graphite) {
          rr += 14 + 8 * (1 - neb);
          gg += 15 + 8 * (1 - neb);
          bb += 16 + 8 * (1 - neb);
        }
        px[p++] = rr;
        px[p++] = gg;
        px[p++] = bb;
        px[p++] = 255;
      }
    }
    t.putImageData(img, 0, 0);
    ctx.drawImage(s, 0, 0, w, h);
  }
  const lights = new Map();
  function light(col) {
    if (!lights.has(col)) {
      const s = surface(88, 88),
        c = s.getContext("2d");
      glow(c, 44, 44, 44, 44, col, 0.28);
      glow(c, 44, 44, 18, 18, col, 0.8);
      c.fillStyle = col;
      c.beginPath();
      c.arc(44, 44, 6.5, 0, tau);
      c.fill();
      c.fillStyle = "#fffefa";
      c.beginPath();
      c.arc(44, 44, 4.8, 0, tau);
      c.fill();
      lights.set(col, s);
    }
    return lights.get(col);
  }
  // A partially lit satellite, with its night side facing away from the galactic centre.
  function eclipse(c, x, y, r) {
    c.save();
    c.translate(x, y);
    c.rotate(0.43);
    glow(c, r * 0.4, 0, 2.3 * r, 2.3 * r, "#e6e3dc", 0.065);
    c.beginPath();
    c.arc(0, 0, r, 0, tau);
    c.clip();
    const mat = c.createRadialGradient(-r * 0.33, -r * 0.03, r * 0.78, -r * 0.33, 0, r * 1.34);
    mat.addColorStop(0, "#0c0c0f");
    mat.addColorStop(0.57, "#101114");
    mat.addColorStop(0.79, "#292a2e");
    mat.addColorStop(0.94, "#777674");
    mat.addColorStop(0.986, "#e2ddd1");
    mat.addColorStop(1, "#fff5dd");
    c.fillStyle = mat;
    c.fillRect(-r, -r, r * 2, r * 2);
    c.globalCompositeOperation = "multiply";
    const seed = random(307);
    for (let j = 0; j < 1700; j++) {
      const a = seed() * 2 * r - r,
        b = seed() * 2 * r - r;
      c.fillStyle = "rgba(93,89,84," + seed() * 0.3 + ")";
      c.beginPath();
      c.ellipse(a, b, r * seed() * 0.026, r * seed() * 0.073, 0, 0, tau);
      c.fill();
    }
    c.restore();
  }
  function paintSky(c, v, theme) {
    const { w, h, x, y, radius: R, depth: H, size: k, open, phone } = v;
    atmosphere(c, v, theme);
    const r = random(2026),
      bell = () => 1.72 * (r() + r() + r() + r() - 2);
    const pal = ["#b6c7d8", "#bfd3e2", "#d6dbe2", "#d7dbe2", "#f5eddf", "#efd0a9", "#ffe9d1"];
    c.save();
    for (let i = 0; i < Math.min(5000, (w * h) / 325); i++) {
      const a = r() * w,
        b = r() * h,
        z = r() ** 5;
      c.globalAlpha = 0.11 + 0.44 * r();
      c.fillStyle = "#fff";
      c.beginPath();
      c.arc(a, b, (0.235 + z * 0.81) * k, 0, tau);
      c.fill();
      if (z > 0.98) {
        c.globalAlpha = 0.27;
        ray(c, a, b, 2 + r() * 2.6);
      }
    }
    c.globalAlpha = 1;
    if (open && !phone) eclipse(c, w * 0.171, h * 0.298, Math.min(56, w * 0.032, h * 0.044));
    c.globalCompositeOperation = "screen";
    // Long-exposure orbital traces, kept away from the two text baselines.
    c.save();
    const trail = c.createLinearGradient(-x, 0, w - x, 0);
    trail.addColorStop(0, "#dfe8ff35");
    trail.addColorStop(0.39, "#ebe7d700");
    trail.addColorStop(0.64, "#ebe7d700");
    trail.addColorStop(1, "#f8e9d344");
    c.strokeStyle = trail;
    for (let i = 0; i < 2; i++) {
      c.save();
      c.translate(x, y + 0.18 * H);
      c.rotate([-0.155, 0.099][i]);
      c.beginPath();
      c.ellipse(0, 0, R * (1.115 + i * 0.07), H * (0.58 + i * 0.345), 0, 0, tau);
      c.lineWidth = 0.7;
      c.stroke();
      c.restore();
    }
    c.restore();
    for (let i = 0; i < 88; i++) {
      const u = i / 44 - 1,
        z = 1 - Math.abs(u),
        X = x + R * u,
        Y = y + H * arc(u);
      glow(c, X, Y, R * 0.135, H * 0.26, z > 0.66 ? "#ffe2bd" : "#bfcfe4", z * 0.106 + 0.019);
      glow(c, X, Y, R * 0.08, H * (0.059 + 0.088 * (1 - z)), "#dddfe6", z * 0.155 + 0.01);
    }
    const count = Math.max(8000, Math.min(54000, Math.floor((w * h) / 23)));
    for (let i = 0; i < count; i++) {
      const u = r() * 2 - 1,
        l = 1 - Math.abs(u),
        t = bell(),
        edge = i < count * 0.29;
      let X = x + u * R,
        Y =
          y + H * (arc(u) + (edge ? t * (0.016 + u * u * 0.075) : Math.abs(t) * 0.49 + bell() * 0.205 + 0.008));
      const col = pal[Math.min(6, Math.floor(r() ** 1.65 * 6 + l))];
      const alpha = (0.18 + 0.79 * r()) * soft(l * 4.55) * soft((h - Y) / H - 0.4) * soft((0.795 - Y / h) * 9);
      let size = (0.22 + r() ** 4 * 0.925) * k;
      c.globalAlpha = alpha;
      if (i % 4 === 0) {
        size *= 7.65;
        c.drawImage(light(col), X - size, Y - size, 2 * size, 2 * size);
      } else {
        c.fillStyle = col;
        c.beginPath();
        c.arc(X, Y, size, 0, tau);
        c.fill();
      }
    }
    c.globalAlpha = 1;
    glow(c, x, y, R * 0.34, H * 0.47, "#ffdfb9", 0.32);
    glow(c, x, y - H * 0.06, R * 0.14, H * 0.31, "#ffedcf", 0.44);
    glow(c, x, y - H * 0.075, R * 0.52, H * 0.021, "#fff0d7", 0.31);
    glow(c, x, y - H * 0.078, R * 0.34, H * 0.0045, "#ffedcb", 0.68);
    c.restore();
  }
  const textures = new Map();
  window.mountSky = function (panel, rows, groups, pick, initial, spaceClick) {
    const canvas = panel.querySelector(".points"),
      g = canvas.getContext("2d"),
      tip = panel.querySelector(".sky-tip");
    const bg = document.createElement("canvas");
    bg.className = "backdrop";
    bg.setAttribute("aria-hidden", "true");
    canvas.before(bg);
    let view,
      paused = initial,
      visible = true,
      hit = null,
      tick = 0,
      last = 0,
      handle,
      px = 0,
      py = 0,
      focus = -1,
      theme;
    const r = random(29);
    const dots = rows.map((row, i) => {
      const u = (r() * 2 - 1) * 0.94,
        z = r() + r() + r() - 1.36;
      return {
        row,
        u: i === 0 ? 0 : u,
        v:
          i === 0
            ? -0.089
            : i % 6 === 0
              ? z * 0.076
              : Math.max(-0.44, Math.min(0.95 - 0.34 * r() - arc(u), 0.21 + z * 0.7)),
        c: Math.max(
          groups.findIndex((v) => v[0] === row.category),
          0,
        ),
        phase: r() * tau,
        f: r(),
        t: r(),
        s: 1.1 + Math.pow(r(), 3) * 2.12 + (i % 19 === 0 ? 1.15 : 0),
      };
    });
    function resize() {
      const w = canvas.clientWidth,
        h = canvas.clientHeight,
        open = panel.classList.contains("panorama"),
        mode = document.documentElement.dataset.theme;
      if (!w || !h || (view && w === view.w && h === view.h && open === view.open && theme === mode)) return;
      theme = mode;
      view = frame(w, h, open);
      const dpr = Math.min(2, devicePixelRatio || 1, Math.sqrt(5500000 / (w * h)));
      canvas.width = bg.width = Math.round(w * dpr);
      canvas.height = bg.height = Math.round(h * dpr);
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      const c = bg.getContext("2d");
      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      const key = [w, h, dpr, open, theme].join(":");
      if (textures.has(key)) {
        const cached = textures.get(key);
        textures.delete(key);
        textures.set(key, cached);
        c.drawImage(cached, 0, 0, w, h);
      } else {
        const s = surface(bg.width, bg.height),
          ctx = s.getContext("2d");
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        paintSky(ctx, view, theme);
        c.drawImage(s, 0, 0, w, h);
        textures.set(key, s);
        if (textures.size > 2) textures.delete(textures.keys().next().value);
      }
      hit = null;
      tip.hidden = true;
      paint();
    }
    function paint() {
      if (!view) return;
      const { w, h, x: x0, y: y0, size: k, radius: R, depth: H } = view;
      g.clearRect(0, 0, w, h);
      g.globalCompositeOperation = "source-over";
      dots.forEach((d, i) => {
        const on = hit === d,
          bloom = d.c === focus,
          fade = focus >= 0 && !bloom;
        const t = d.phase + tick * (0.62 + d.f * 0.68),
          q = Math.sin(t);
        const x = (d.X = x0 + R * d.u + (i ? (2.8 + d.f * 4) * q + px * d.f : 0));
        const y = (d.Y = y0 + H * (arc(d.u) + d.v) + (i ? 3.8 * Math.cos(t) + py * d.f : 0));
        let rad = d.s * k * (on ? 12 : bloom ? 10 : 8.25) * (1 + q * 0.11);
        const col =
          on || focus >= 0 ? groups[d.c][2] : d.t > 0.62 ? "#ffd6aa" : d.t > 0.35 ? "#dce2e6" : "#b5cee7";
        g.globalAlpha = fade ? 0.11 : on || bloom ? 1 : 0.82 + 0.17 * q;
        g.drawImage(light(col), x - rad, y - rad, rad * 2, rad * 2);
        if (!i && !fade) {
          const z = Math.min(48, H * 0.16) * (1 + 0.065 * q);
          g.globalAlpha = 1;
          glow(g, x, y, z * 2, z * 2, "#fff3cf", 0.39);
          glow(g, x, y, z, z, "#fff4df", 0.85);
          ray(g, x, y, z, 2.65);
        }
        if (bloom || on) {
          g.strokeStyle = on ? "#fff" : groups[d.c][2];
          g.lineWidth = on ? 1.4 : 1;
          g.beginPath();
          g.arc(x, y, (on ? 7 : 3.3) + d.s * k, 0, tau);
          g.stroke();
        }
      });
      g.globalAlpha = 1;
    }
    let disposed = false;
    function schedule() {
      if (disposed || paused || !visible || document.hidden || !canvas.isConnected) {
        cancelAnimationFrame(handle);
        handle = null;
        last = 0;
      } else if (handle == null) handle = requestAnimationFrame(run);
    }
    function run(now) {
      handle = null;
      if (!disposed && canvas.isConnected && !paused && visible && !document.hidden && now - last >= 33) {
        tick += Math.min(60, now - last) * 0.00068;
        paint();
        last = now;
      }
      schedule();
    }
    function hover(x, y) {
      if (!view || panel.classList.contains("ratio")) return;
      const { w, h } = view;
      if (!paused) {
        px = (x / w - 0.5) * 11;
        py = (y / h - 0.5) * 9;
      }
      let closest = null,
        dist = matchMedia("(pointer:coarse)").matches ? 13 : 10;
      for (let d of dots) {
        if (focus >= 0 && d.c !== focus) continue;
        const v = Math.hypot(d.X - x, d.Y - y) * (d === dots[0] ? 0.46 : 1);
        if (v < dist) {
          closest = d;
          dist = v;
        }
      }
      hit = closest;
      canvas.style.cursor = hit ? "pointer" : view.open ? "zoom-out" : "zoom-in";
      tip.hidden = !hit;
      if (hit) {
        tip.children[0].textContent = hit.row.category;
        tip.children[0].style.color = groups[hit.c][2];
        tip.children[1].textContent = hit.row.problem;
        tip.style.left = Math.max(8, Math.min(x - 104, w - tip.offsetWidth - 10)) + "px";
        tip.style.top =
          Math.max(
            10,
            y > tip.offsetHeight + 98 ? y - tip.offsetHeight - 16 : Math.min(h - tip.offsetHeight - 10, y + 20),
          ) + "px";
      }
      if (paused) paint();
      return hit;
    }
    canvas.onpointermove = (e) => hover(e.offsetX, e.offsetY);
    canvas.onpointerleave = () => {
      hit = null;
      tip.hidden = true;
      px = py = 0;
      paint();
    };
    canvas.onclick = (e) => {
      const d = hover(e.offsetX, e.offsetY);
      tip.hidden = true;
      if (d) pick(d.row);
      else spaceClick();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(canvas);
    const vis = new IntersectionObserver((es) => {
      visible = es[0].isIntersecting;
      schedule();
    });
    vis.observe(canvas);
    const change = new MutationObserver(resize);
    change.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    document.addEventListener("visibilitychange", schedule);
    resize();
    schedule();
    return {
      stop() {
        disposed = true;
        document.removeEventListener("visibilitychange", schedule);
        observer.disconnect();
        vis.disconnect();
        change.disconnect();
        cancelAnimationFrame(handle);
        bg.remove();
      },
      resize,
      anchor: () => view,
      focus(c) {
        focus = c;
        paint();
      },
      pause(v) {
        paused = v;
        schedule();
        paint();
      },
    };
  };
})();
