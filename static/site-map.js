// Site map: top-down 2D and three.js 3D views, track replay, restricted zones. Model strings are set as text, never HTML.
import * as THREE from 'three';
(() => {
  const canvas = document.getElementById('site-map-canvas');
  const ctx = canvas.getContext('2d');
  const status = document.getElementById('site-map-status');
  const select = document.getElementById('site-map-slot');
  const list = document.getElementById('site-map-cameras');
  const facts = document.getElementById('site-map-facts');
  const css = getComputedStyle(document.documentElement);
  const color = name => css.getPropertyValue(name).trim();
  const ground = new Image();
  let data = null;
  let selected = null;
  const $ = id => document.getElementById(id);
  const el3 = $('site-map-3d'), seek = $('site-map-seek'), playBtn = $('site-map-play');
  let mode = '2d', t = 0, duration = 0, playing = false, last = 0, view2 = null;
  let drawing = null, naming = false, slot = null;
  let links = null, corrections = [], stale = { count: 0, items: [] }, linkNote = '', focusedLink = null, hoverLink = null, pick = [], cross = [0, 0];
  const fmt = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  const LABEL = { 'restricted zone entry': '⚠ restricted zone entry · candidate', dwell: '⏱ dwell in restricted zone · candidate' };
  const SHORT = { 'restricted zone entry': 'restricted zone entry', dwell: 'dwell' };
  const AUTO_TEXT = 'possibly the same person · auto-linked, unreviewed', MANUAL_TEXT = 'linked by reviewer';
  const isManual = l => l.kind === 'manual' || l.reviewed;
  const PATH_TEXT = 'possibly the same person (auto-linked, unreviewed)';
  const TRAIL_S = 10, TRAIL_N = 5, FOLLOW_Z = 2.5, K = 2;  // trail seconds and fade steps; follow zoom; static-layer resolution factor
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let byId = new Map(), paths = [], people = [], sel = null, follow = false, sc = null;

  // Connector between two linked tracks: end of the earlier to start of the later, or the first common time when they overlap.
  function linkEnds(l) {
    const A = byId.get(l.a), B = byId.get(l.b);
    if (!A || !B || !A.points.length || !B.points.length) return null;
    const s0 = tr => tr.points[0][0], e0 = tr => tr.points[tr.points.length - 1][0];
    const lo = Math.max(s0(A), s0(B));
    if (lo <= Math.min(e0(A), e0(B))) return [at(A, lo), at(B, lo)];
    const [f, g] = e0(A) < s0(B) ? [A, B] : [B, A];
    return [at(f, e0(f)), at(g, s0(g))];
  }
  const activeEvents = () => data.events.filter(e => t >= e.start_t && t <= e.end_t);

  // Interpolated [x, y, z] of a track at time s, or null when the track is not present then.
  function at(tr, s) {
    const p = tr.points;
    if (!p.length || s < p[0][0] || s > p[p.length - 1][0]) return null;
    if (p.length === 1) return p[0].slice(1);
    let lo = 1, hi = p.length - 1;  // first i >= 1 with p[i][0] >= s
    while (lo < hi) { const m = (lo + hi) >> 1; if (p[m][0] < s) lo = m + 1; else hi = m; }
    const i = lo;
    const a = p[i - 1], b = p[i], f = b[0] === a[0] ? 0 : Math.min(1, Math.max(0, (s - a[0]) / (b[0] - a[0])));
    return [0, 1, 2].map(k => a[k + 1] + (b[k + 1] - a[k + 1]) * f);
  }

  // Fit the cameras plus margin, not the whole site, so coverage is readable.
  function baseView() {
    const pts = data.cameras.flatMap(c => [c.center.slice(0, 2), ...c.fov]);
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    const pad = 20;
    let [x0, x1, y0, y1] = [Math.min(...xs) - pad, Math.max(...xs) + pad, Math.min(...ys) - pad, Math.max(...ys) + pad];
    const side = Math.max(x1 - x0, y1 - y0);
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    [x0, x1, y0, y1] = [cx - side / 2, cx + side / 2, cy - side / 2, cy + side / 2];
    const s = canvas.width / side;
    return { x0, y1, s, z: 1, ox: 0, oy: 0, px: (x, y) => [(x - x0) * s, (y1 - y) * s], inv: (u, w) => [x0 + u / s, y1 - w / s] };
  }
  // Position of the selected person along their whole route, also between cameras; null when not selected or outside the route.
  const whoPos = () => sel && at(sel.route, t);
  // Follow zooms the top-down view and keeps the selected person at its centre.
  function view() {
    const b = baseView(), p = follow && mode === '2d' && whoPos();
    if (!p) return b;
    const z = FOLLOW_Z, [bu, bw] = b.px(p[0], p[1]), ox = bu - canvas.width / 2 / z, oy = bw - canvas.height / 2 / z;
    return { z, ox, oy, s: b.s * z, px: (x, y) => { const [u, w] = b.px(x, y); return [(u - ox) * z, (w - oy) * z]; }, inv: (u, w) => b.inv(u / z + ox, w / z + oy) };
  }

  function hatch(g) {
    const tile = document.createElement('canvas');
    tile.width = tile.height = 8;
    const t = tile.getContext('2d');
    t.strokeStyle = color('--line-strong');
    t.lineWidth = 1.5;
    t.beginPath(); t.moveTo(0, 8); t.lineTo(8, 0); t.stroke();
    return g.createPattern(tile, 'repeat');
  }

  // Ground, coverage and camera markers change only with the data or the selected camera: paint them once, offscreen.
  function staticLayer() {
    const key = `${selected}|${ground.complete && ground.naturalWidth > 0}`;
    if (sc && sc.data === data && sc.key === key) return sc.canvas;
    const c = (sc && sc.canvas) || document.createElement('canvas');
    c.width = canvas.width * K; c.height = canvas.height * K;
    const g = c.getContext('2d');
    g.scale(K, K);
    drawStatic(g, baseView());
    sc = { data, key, canvas: c };
    return c;
  }

  function drawStatic(g, v) {
    const [bx0, by0, bx1, by1] = data.bounds;
    const [gx, gy] = v.px(bx0, by1);
    const gw = (bx1 - bx0) * v.s, gh = (by1 - by0) * v.s;
    if (ground.complete && ground.naturalWidth) {
      g.drawImage(ground, gx, gy, gw, gh);
      // Hatch only where the site has ground; coverage fills hide it, leaving blind spots hatched.
      g.save();
      g.globalCompositeOperation = 'source-atop';
      g.fillStyle = hatch(g);
      g.fillRect(0, 0, canvas.width, canvas.height);
      g.restore();
    }
    for (const cam of data.cameras) {
      const on = selected === null || selected === cam.name;
      g.beginPath();
      cam.fov.forEach((p, i) => { const [x, y] = v.px(p[0], p[1]); i ? g.lineTo(x, y) : g.moveTo(x, y); });
      g.closePath();
      g.fillStyle = color('--panel');  // opaque under-fill hides the blind-spot hatch
      g.fill();
      g.globalAlpha = on ? 0.35 : 0.12;
      g.fillStyle = color('--blue');
      g.fill();
      g.globalAlpha = 1;
      g.lineWidth = selected === cam.name ? 3 : 1.5;
      g.strokeStyle = color('--blue');
      g.stroke();
    }
    for (const cam of data.cameras) {
      const [x, y] = v.px(cam.center[0], cam.center[1]);
      g.fillStyle = color('--ink');
      g.beginPath(); g.arc(x, y, selected === cam.name ? 7 : 5, 0, Math.PI * 2); g.fill();
    }
  }

  // Labels are drawn live so they stay crisp and crowd-checked in the zoomed follow view. The selected camera goes first; a label that would
  // overlap one already placed tries the other sides, else is skipped (full names are in the Cameras list).
  function drawLabels(v) {
    ctx.font = '600 14px ' + color('--font');
    const placed = [], clash = b => placed.some(q => b[0] < q[2] && b[2] > q[0] && b[1] < q[3] && b[3] > q[1]);
    const cams = [...data.cameras].sort((a, b) => (b.name === selected) - (a.name === selected));
    ctx.lineWidth = 3; ctx.strokeStyle = 'white'; ctx.fillStyle = color('--ink');
    for (const cam of cams) {
      const [x, y] = v.px(cam.center[0], cam.center[1]);
      if (x < -50 || y < -20 || x > canvas.width + 50 || y > canvas.height + 20) continue;
      const w = ctx.measureText(cam.name).width;
      const spot = [[x + 9, y - 7], [x + 9, y + 19], [x - 9 - w, y - 7], [x - 9 - w, y + 19]].find(([lx, ly]) => !clash([lx - 2, ly - 15, lx + w + 2, ly + 4]));
      if (!spot) continue;
      placed.push([spot[0] - 2, spot[1] - 15, spot[0] + w + 2, spot[1] + 4]);
      ctx.strokeText(cam.name, spot[0], spot[1]); ctx.fillText(cam.name, spot[0], spot[1]);
    }
  }

  function draw() {
    if (!data) return;
    const v = view2 = view();
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(v.z / K, 0, 0, v.z / K, -v.ox * v.z, -v.oy * v.z);
    ctx.drawImage(staticLayer(), 0, 0);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    drawLabels(v);
    drawZones(v);
    drawLinks(v);
    drawRoute(v);
    drawTracks(v);
    // 10 m scale bar
    const bar = 10 * v.s;
    ctx.font = '600 13px ' + color('--font');
    ctx.fillStyle = color('--ink');
    ctx.fillRect(16, canvas.height - 24, bar, 4);
    ctx.fillText('10 m', 16, canvas.height - 30);
  }

  function trace(v, poly) {
    ctx.beginPath();
    poly.forEach((p, i) => { const [x, y] = v.px(p[0], p[1]); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
  }

  function drawZones(v) {
    ctx.font = '600 13px ' + color('--font');
    for (const z of data.zones) {
      const ok = z.status === 'approved';
      trace(v, z.polygon); ctx.closePath();
      ctx.globalAlpha = 0.18; ctx.fillStyle = ok ? color('--red') : color('--muted'); ctx.fill(); ctx.globalAlpha = 1;
      ctx.lineWidth = 2.5; ctx.setLineDash(ok ? [] : [3, 5]); ctx.strokeStyle = ok ? color('--red') : color('--muted'); ctx.stroke(); ctx.setLineDash([]);
      const [x, y] = v.px(z.polygon[0][0], z.polygon[0][1]);
      ctx.fillStyle = color('--ink'); ctx.lineWidth = 3; ctx.strokeStyle = 'white';
      ctx.strokeText(`${z.name} (${z.status})`, x + 4, y - 6); ctx.fillText(`${z.name} (${z.status})`, x + 4, y - 6);
    }
    if (drawing) {
      trace(v, drawing); ctx.lineWidth = 2.5; ctx.setLineDash([6, 4]); ctx.strokeStyle = color('--ink'); ctx.stroke(); ctx.setLineDash([]);
      for (const p of drawing) { const [x, y] = v.px(p[0], p[1]); ctx.fillStyle = color('--ink'); ctx.fillRect(x - 4, y - 4, 8, 8); }
      if (!naming) {
        const [x, y] = v.px(cross[0], cross[1]);
        ctx.lineWidth = 2; ctx.strokeStyle = color('--ink');
        ctx.beginPath(); ctx.moveTo(x - 14, y); ctx.lineTo(x + 14, y); ctx.moveTo(x, y - 14); ctx.lineTo(x, y + 14); ctx.stroke();
        ctx.beginPath(); ctx.arc(x, y, 6, 0, Math.PI * 2); ctx.stroke();
      }
    }
  }

  // Line style carries the meaning (dashed = auto, solid = reviewer); the text shows only for the focused or hovered link.
  function drawLinks(v) {
    if (!links) return;
    ctx.font = '600 12px ' + color('--font');
    for (const l of links) {
      const ends = linkEnds(l);
      if (!ends) continue;
      const [x0, y0] = v.px(ends[0][0], ends[0][1]), [x1, y1] = v.px(ends[1][0], ends[1][1]);
      const man = isManual(l);
      ctx.globalAlpha = sel && !sel.linkIds.has(l.id) ? 0.15 : 1;
      ctx.lineWidth = focusedLink === l.id ? 5 : 3; ctx.strokeStyle = color('--blue'); ctx.setLineDash(man ? [] : [8, 6]);
      ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke(); ctx.setLineDash([]);
      // Hollow end marker at the later track's start (or the first shared moment when they overlap).
      ctx.lineWidth = 2; ctx.fillStyle = 'white'; ctx.beginPath(); ctx.arc(x1, y1, 5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      if (focusedLink === l.id || hoverLink === l.id) {
        const txt = man ? MANUAL_TEXT : AUTO_TEXT, mx = (x0 + x1) / 2 + 4, my = (y0 + y1) / 2 - 4;
        ctx.lineWidth = 3; ctx.strokeStyle = 'white'; ctx.fillStyle = color('--blue');
        ctx.strokeText(txt, mx, my); ctx.fillText(txt, mx, my);
      }
    }
    ctx.globalAlpha = 1;
  }

  // Link whose drawn line is within 6 canvas px of the pointer, or null.
  function linkAt(ev) {
    if (!links || !data) return null;
    const r = canvas.getBoundingClientRect(), px = (ev.clientX - r.left) * canvas.width / r.width, py = (ev.clientY - r.top) * canvas.height / r.height;
    const v = view2 || view();
    let best = null, bd = 6;
    for (const l of links) {
      const ends = linkEnds(l);
      if (!ends) continue;
      const [x0, y0] = v.px(ends[0][0], ends[0][1]), [x1, y1] = v.px(ends[1][0], ends[1][1]);
      const dx = x1 - x0, dy = y1 - y0, len2 = dx * dx + dy * dy;
      const k = len2 ? Math.max(0, Math.min(1, ((px - x0) * dx + (py - y0) * dy) / len2)) : 0;
      const d = Math.hypot(px - x0 - k * dx, py - y0 - k * dy);
      if (d < bd) { bd = d; best = l.id; }
    }
    return best;
  }
  canvas.addEventListener('pointermove', ev => {
    if (drawing) return;
    const id = linkAt(ev);
    if (id !== hoverLink) { hoverLink = id; redraw(); }
  });
  canvas.addEventListener('pointerleave', () => { if (hoverLink) { hoverLink = null; redraw(); } });

  // The selected person's whole route as one polyline (travelled part solid), with a time tick every 10 s.
  function drawRoute(v) {
    if (!sel) return;
    const pts = sel.route.points;
    ctx.lineJoin = 'round'; ctx.lineCap = 'round'; ctx.strokeStyle = color('--amber'); ctx.lineWidth = 6;
    for (const done of [false, true]) {
      ctx.globalAlpha = done ? 1 : 0.4;
      ctx.beginPath();
      let n = 0;
      for (const p of pts) {
        if (done && p[0] > t) break;
        const [x, y] = v.px(p[1], p[2]); n++ ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      }
      if (done) { const w = whoPos(); if (w) { const [x, y] = v.px(w[0], w[1]); ctx.lineTo(x, y); } }
      ctx.stroke();
    }
    ctx.globalAlpha = 1; ctx.font = '600 12px ' + color('--font'); ctx.lineWidth = 2;
    let lx = -1e9, ly = -1e9;
    for (const [ts, x0, y0] of sel.ticks) {
      const [x, y] = v.px(x0, y0);
      ctx.fillStyle = 'white'; ctx.strokeStyle = color('--amber');
      ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      if (Math.hypot(x - lx, y - ly) < 44) continue;  // skip a time label that would sit on the previous one
      lx = x; ly = y;
      ctx.lineWidth = 3; ctx.strokeStyle = 'white'; ctx.fillStyle = color('--amber-dark');
      ctx.strokeText(fmt(ts), x + 7, y + 15); ctx.fillText(fmt(ts), x + 7, y + 15); ctx.lineWidth = 2;
    }
  }

  function drawTracks(v) {
    const hot = new Map();
    for (const e of activeEvents()) hot.set(e.track_id, [...(hot.get(e.track_id) || []), e.kind]);
    // Trails: the last 10 s behind each dot, in TRAIL_N steps that fade out; batched into one path per step and group (selected person's chain / others).
    const steps = reduced.matches ? 1 : TRAIL_N;  // reduced motion: one uniform, static trail
    const groups = [0, 1].map(() => Array.from({ length: steps }, () => new Path2D()));
    const dots = [];
    for (const tr of data.tracks) {
      const p = at(tr, t);
      if (!p) continue;
      dots.push([tr, p]);
      const g = groups[sel && !sel.ids.has(tr.id) ? 1 : 0], t0 = tr.points[0][0];
      let prev = at(tr, Math.max(t0, t - TRAIL_S));
      if (!prev) continue;
      let [px, py] = v.px(prev[0], prev[1]);
      for (let k = 1; k <= steps; k++) {
        const q = at(tr, Math.max(t0, t - TRAIL_S * (1 - k / steps))); if (!q) break;
        const [x, y] = v.px(q[0], q[1]);
        if (x !== px || y !== py) { g[k - 1].moveTo(px, py); g[k - 1].lineTo(x, y); }
        px = x; py = y;
      }
    }
    ctx.lineWidth = 3; ctx.lineCap = 'round'; ctx.strokeStyle = color('--ink');
    groups.forEach((g, gi) => g.forEach((path, k) => { ctx.globalAlpha = (steps === 1 ? 0.45 : 0.08 + 0.5 * (k + 1) / steps) * (gi ? 0.3 : 1); ctx.stroke(path); }));
    ctx.globalAlpha = 1;
    ctx.font = '600 13px ' + color('--font');
    for (const [tr, p] of dots) {
      const [x, y] = v.px(p[0], p[1]);
      const kind = hot.get(tr.id), dim = sel && !sel.ids.has(tr.id);
      ctx.globalAlpha = dim ? 0.3 : 1;
      if (pick.includes(tr.id)) { ctx.lineWidth = 3; ctx.strokeStyle = color('--blue'); ctx.beginPath(); ctx.arc(x, y, 14, 0, Math.PI * 2); ctx.stroke(); }
      ctx.lineWidth = 2; ctx.strokeStyle = 'white';
      ctx.fillStyle = kind ? color('--red') : sel && !dim ? color('--amber-dark') : color('--ink');
      ctx.beginPath(); ctx.arc(x, y, kind ? 9 : dim ? 4 : sel ? 6 : 5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      if (kind) {
        ctx.fillStyle = color('--red'); ctx.lineWidth = 3;
        const txt = `⚠ ${kind.map(k => SHORT[k] || k).join(', ')} · candidate`;
        ctx.strokeText(txt, x + 12, y + 4); ctx.fillText(txt, x + 12, y + 4);
      }
    }
    ctx.globalAlpha = 1;
    const w = whoPos();  // the selected person now: a ring that stays on them
    if (w) {
      const [x, y] = v.px(w[0], w[1]);
      ctx.lineWidth = 4; ctx.strokeStyle = 'white'; ctx.beginPath(); ctx.arc(x, y, 17, 0, Math.PI * 2); ctx.stroke();
      ctx.lineWidth = 3; ctx.strokeStyle = color('--amber'); ctx.beginPath(); ctx.arc(x, y, 17, 0, Math.PI * 2); ctx.stroke();
    }
  }

  function renderSide() {
    list.replaceChildren(...data.cameras.map(cam => {
      const li = document.createElement('li');
      const b = document.createElement('button');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(selected === cam.name));
      b.textContent = cam.name;
      const meta = document.createElement('span');
      meta.className = 'meta';
      meta.textContent = `${cam.height_above_ground_m ?? '?'} m above ground · set ${cam.camera_set}`;
      b.append(meta);
      b.addEventListener('click', () => { selected = selected === cam.name ? null : cam.name; renderSide(); draw(); });
      li.append(b);
      return li;
    }));
    const rows = [
      ['Data', data.source_note], ['License', data.license || 'unknown'], ['Frame', data.frame],
      ['Covered', `${data.covered_area_m2.toLocaleString()} m² of ${data.site_area_m2.toLocaleString()} m² modelled ground`],
    ];
    facts.replaceChildren(...rows.flatMap(([k, val]) => {
      const dt = document.createElement('dt'); dt.textContent = k;
      const dd = document.createElement('dd'); dd.textContent = val;
      return [dt, dd];
    }));
    document.getElementById('site-map-range').textContent = String(data.max_range_m);
    renderEvents(); renderZones(); renderLinks();  // renderPeople runs after the links load
  }

  // ---- side panel: candidate events and zones ----
  function mk(tag, text, cls) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; }

  function renderEvents() {
    const ul = $('site-map-events');
    if (!data.events.length) {
      const why = !data.tracks.length ? 'No track data for this slot yet.' : 'No candidates. Events appear only for approved zones.';
      ul.replaceChildren(mk('li', why, 'meta'));
      return;
    }
    ul.replaceChildren(...data.events.map(e => {
      const zone = data.zones.find(z => z.id === e.zone_id);
      const b = mk('button', LABEL[e.kind] || e.kind);
      b.type = 'button';
      b.append(mk('span', `track ${e.track_id} · zone ${zone ? zone.name : e.zone_id} · ${fmt(e.start_t)}–${fmt(e.end_t)}`, 'meta'), mk('span', '', 'meta now'));
      b.addEventListener('click', () => { setTime(e.start_t); });
      const li = mk('li'); li.append(b); return li;
    }));
  }

  async function api(method, url, body) {
    const res = await fetch(url, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body) });
    if (!res.ok) { const j = await res.json().catch(() => ({})); throw new Error(j.error || `HTTP ${res.status}`); }
    return res.json();
  }
  async function zoneAction(fn, done) {
    try { await fn(); status.textContent = done; await load(slot, true); } catch (err) { status.textContent = `Zone change failed: ${err.message}`; }
  }

  function renderZones() {
    const ul = $('site-map-zones');
    if (!data.zones.length) { ul.replaceChildren(mk('li', 'No zones. Use Draw zone in the top-down view.', 'meta')); return; }
    ul.replaceChildren(...data.zones.map(z => {
      const li = mk('li');
      li.append(mk('strong', z.name), mk('span', `Status: ${z.status === 'approved' ? 'approved, produces candidates' : 'draft, produces no candidates'}`, 'meta'));
      const row = mk('div', undefined, 'row');
      const ap = mk('button', 'Approve'); ap.type = 'button'; ap.disabled = z.status === 'approved';
      ap.setAttribute('aria-label', `Approve zone ${z.name}`);
      ap.addEventListener('click', () => zoneAction(() => api('POST', `/api/site-map/zones/${z.id}/approve`), `Zone ${z.name} approved.`));
      const del = mk('button', 'Delete'); del.type = 'button'; del.setAttribute('aria-label', `Delete zone ${z.name}`);
      del.addEventListener('click', () => zoneAction(() => api('DELETE', `/api/site-map/zones/${z.id}`), `Zone ${z.name} deleted.`));
      row.append(ap, del); li.append(row); return li;
    }));
  }

  // ---- people across cameras: chains of linked tracks ----
  function personInfo(ids) {
    const set = new Set(ids), trs = ids.map(i => byId.get(i)).filter(Boolean);
    if (trs.length < 2) return null;
    const lks = (links || []).filter(l => set.has(l.a) && set.has(l.b));
    const cams = trs.map(x => x.camera).filter((c, i, a) => i === 0 || c !== a[i - 1]);
    const start = Math.min(...trs.map(x => x.points[0][0])), end = Math.max(...trs.map(x => x.points[x.points.length - 1][0]));
    return { key: ids[0], ids, set, trs, lks, cams, start, end, manual: lks.length > 0 && lks.every(isManual) };
  }
  // One continuous route: each track in start order, a later track only adding points after the earlier ones, so hand-offs join up.
  function buildSel(p) {
    const pts = []; let last = -Infinity;
    for (const tr of p.trs) { for (const q of tr.points) if (q[0] > last) pts.push(q); last = Math.max(last, tr.points[tr.points.length - 1][0]); }
    const route = { points: pts }, ticks = [];
    for (let s = Math.ceil(p.start / 10) * 10; s <= p.end; s += 10) { const q = at(route, s); if (q) ticks.push([s, q[0], q[1], q[2]]); }
    return { key: p.key, ids: p.set, linkIds: new Set(p.lks.map(l => l.id)), route, ticks, start: p.start, end: p.end, info: p };
  }
  function renderPeople(keep) {
    people = paths.map(personInfo).filter(Boolean);
    const found = keep && people.find(p => p.ids.includes(keep));
    sel = found ? buildSel(found) : null;
    if (!sel) follow = false;
    syncFollow();
    const ul = $('site-map-people');
    if (!people.length) { ul.replaceChildren(mk('li', links ? 'No person seen on more than one track.' : linkNote || 'Loading…', 'meta')); $('site-map-people-clear').hidden = true; return; }
    $('site-map-people-clear').hidden = !sel;
    ul.replaceChildren(...people.map((p, i) => {
      const b = mk('button', `Person ${i + 1}: ${p.cams.join(' → ')}`); b.type = 'button';
      b.className = p.manual ? 'manual' : 'auto';
      b.setAttribute('aria-pressed', String(!!sel && sel.key === p.key));
      b.dataset.person = p.key;
      const n = p.lks.length;
      b.append(mk('span', `${fmt(p.start)}–${fmt(p.end)} · ${n} hand-off${n === 1 ? '' : 's'}`, 'meta'), mk('span', p.manual ? 'linked by reviewer' : PATH_TEXT, 'meta safe'));
      b.addEventListener('click', () => selectPerson(sel && sel.key === p.key ? null : p));
      const li = mk('li'); li.append(b); return li;
    }));
  }
  function syncFollow() {
    const b = $('site-map-follow');
    b.disabled = !sel; b.setAttribute('aria-pressed', String(follow));
  }
  function selectPerson(p) {
    sel = p ? buildSel(p) : null;
    if (!sel) follow = false;
    else { play(false); t = Math.min(duration, Math.max(0, sel.start)); status.textContent = `Person seen on ${[...new Set(p.cams)].join(', ')} selected, ${p.manual ? 'linked by reviewer' : PATH_TEXT}. Replay moved to ${fmt(sel.start)}.`; }
    renderPeople(sel && sel.key);
    if (gl) updateSel3d();
    redraw();
  }
  function setFollow(on) {
    follow = on && !!sel; syncFollow();
    if (sel) status.textContent = follow ? 'Following the selected person: the view stays centred on them.' : 'Follow off.';
    redraw();
  }
  $('site-map-follow').addEventListener('click', () => setFollow(!follow));
  $('site-map-people-clear').addEventListener('click', () => { selectPerson(null); });

  // ---- track links ----
  async function loadLinks() {
    links = null; paths = []; corrections = []; stale = { count: 0, items: [] }; linkNote = '';
    try {
      const res = await fetch(`/api/site-map/${encodeURIComponent(slot)}/links`);
      if (res.ok) { const j = await res.json(); links = j.links; paths = j.paths || []; corrections = j.corrections; stale = j.stale_corrections || stale; }
      else linkNote = res.status === 404 ? 'No track links: this slot has no track data.' : `Track links unavailable (HTTP ${res.status}).`;
    } catch { linkNote = 'Track links unavailable.'; }
    if (focusedLink && !(links || []).some(l => l.id === focusedLink)) focusedLink = null;
  }
  function setPick(ids) {
    pick = ids;
    $('site-map-pick-a').value = ids[0] || ''; $('site-map-pick-b').value = ids[1] || '';
    if (gl && mode === '3d') render3d(); else redraw();
  }
  // An action not yet undone; undo entries point at their target by log index.
  function canUndo(id) {
    const undone = new Set(corrections.filter(c => c.action === 'undo').map(c => c.target));
    return corrections.some((c, i) => c.link_id === id && c.action !== 'undo' && !undone.has(i));
  }
  function renderLinks() {
    const ul = $('site-map-links');
    $('site-map-stale').textContent = stale.count ? `${stale.count} correction${stale.count === 1 ? ' was' : 's were'} made on an older track set and ${stale.count === 1 ? 'is' : 'are'} not applied.` : '';
    for (const [id, i] of [['site-map-pick-a', 0], ['site-map-pick-b', 1]]) {
      const sel = $(id);
      sel.replaceChildren(mk('option', 'Choose a track'), ...data.tracks.map(tr => Object.assign(mk('option', `${tr.id} (${tr.camera})`), { value: tr.id })));
      sel.options[0].value = ''; sel.value = pick[i] || '';
    }
    // A split link has no row, so its Undo lives in this list of reviewer corrections not yet undone.
    const undone = new Set(corrections.filter(c => c.action === 'undo').map(c => c.target));
    $('site-map-corrections').replaceChildren(...corrections.flatMap((c, i) => (c.action === 'undo' || undone.has(i)) ? [] : [(() => {
      const li = mk('li', undefined, 'manual'), [a, b] = c.action === 'split' ? c.link_id.split('~') : [c.a, c.b];
      const un = mk('button', 'Undo', 'act'); un.type = 'button'; un.setAttribute('aria-label', `Undo ${c.action} of track ${a} and track ${b}`);
      un.addEventListener('click', () => linkAction(`${c.link_id}/undo`, 'Correction undone.'));
      li.append(mk('span', `${c.action === 'split' ? 'Split' : 'Merged'}: track ${a} and track ${b}`, 'meta'), un); return li;
    })()]));
    if (!links) { ul.replaceChildren(mk('li', linkNote || 'Loading links…', 'meta')); return; }
    if (!links.length) { ul.replaceChildren(mk('li', 'No links between tracks.', 'meta')); return; }
    ul.replaceChildren(...links.map(l => {
      const man = isManual(l), li = mk('li', undefined, man ? 'manual' : 'auto');
      const b = mk('button', `track ${l.a} → track ${l.b}`, 'pick'); b.type = 'button'; b.dataset.link = l.id;
      b.setAttribute('aria-pressed', String(focusedLink === l.id));
      const gap = l.gap_s == null ? '—' : `${l.gap_s} s`, dist = l.distance_m == null ? '—' : `${l.distance_m} m`;
      b.append(mk('span', `${l.kind} · gap ${gap} · distance ${dist}`, 'meta'), mk('span', man ? MANUAL_TEXT : AUTO_TEXT, 'meta'));
      b.addEventListener('click', () => { focusedLink = l.id; renderLinks(); focusRow(l.id); redraw(); });
      b.addEventListener('focus', () => { if (focusedLink !== l.id) { focusedLink = l.id; redraw(); } });
      const row = mk('div', undefined, 'row');
      const sp = mk('button', 'Split', 'act'); sp.type = 'button'; sp.setAttribute('aria-label', `Split link track ${l.a} to track ${l.b}`);
      sp.addEventListener('click', () => linkAction(`${l.id}/split`, `Link split: track ${l.a} and track ${l.b} are no longer linked.`, l.id));
      row.append(sp);
      if (canUndo(l.id)) {
        const un = mk('button', 'Undo', 'act'); un.type = 'button'; un.setAttribute('aria-label', `Undo correction on link track ${l.a} to track ${l.b}`);
        un.addEventListener('click', () => linkAction(`${l.id}/undo`, 'Correction undone.', l.id));
        row.append(un);
      }
      li.append(b, row); return li;
    }));
  }
  function focusRow(id) { const b = [...document.querySelectorAll('#site-map-links .pick')].find(n => n.dataset.link === id); if (b) b.focus(); }
  async function linkAction(path, done, keep) {
    try {
      const j = await api('POST', `/api/site-map/${encodeURIComponent(slot)}/links/${path}`, path === 'merge' ? { a: pick[0], b: pick[1] } : undefined);
      links = j.links; paths = j.paths || []; corrections = j.corrections; stale = j.stale_corrections || stale; linkNote = '';
      status.textContent = done;
    } catch (err) { status.textContent = `Link change failed: ${err.message}`; return; }
    if (!links.some(l => l.id === focusedLink)) focusedLink = null;
    renderLinks(); renderPeople(sel && sel.key); if (focusedLink) focusRow(focusedLink);
    if (mode === '3d') fill3d();
    redraw();
  }
  function mergePicked() {
    if (pick.length < 2 || !pick[0] || !pick[1] || pick[0] === pick[1]) { status.textContent = 'Select two different tracks to merge: click them on the map or choose them in the lists.'; return; }
    linkAction('merge', `Tracks ${pick[0]} and ${pick[1]} linked by reviewer.`);
  }
  $('site-map-merge').addEventListener('submit', ev => { ev.preventDefault(); mergePicked(); });
  for (const [id, i] of [['site-map-pick-a', 0], ['site-map-pick-b', 1]]) $(id).addEventListener('change', ev => {
    const next = [...pick]; next[i] = ev.target.value; pick = next.filter(Boolean); redraw();
  });

  // ---- zone drawing (top-down only) ----
  function setDrawing(on) {
    drawing = on ? [] : null; naming = false;
    if (on) $('site-map-zones-panel').open = true;
    $('site-map-draw').setAttribute('aria-pressed', String(on));
    $('site-map-draw').hidden = on;
    $('site-map-finish').hidden = $('site-map-cancel').hidden = !on;
    $('site-map-name-form').hidden = true;
    canvas.style.cursor = on ? 'crosshair' : '';
    $('site-map-addcorner').hidden = $('site-map-cross').hidden = !on;
    if (on) {
      cross = view2 ? view2.inv(canvas.width / 2, canvas.height / 2).map(n => Math.round(n)) : [0, 0];
      showCross(); canvas.focus();
      status.textContent = 'Drawing zone: click the map, or use arrow keys and Space on the map, to add corners, then Finish or Enter.';
    }
    redraw();
  }
  function showCross() { $('site-map-cross').textContent = `Crosshair x ${cross[0].toFixed(1)} m, y ${cross[1].toFixed(1)} m`; }
  function addCorner(x, y) {
    drawing.push([Math.round(x * 100) / 100, Math.round(y * 100) / 100]);
    status.textContent = `Corner ${drawing.length} added at x ${x.toFixed(1)} m, y ${y.toFixed(1)} m.`;
    redraw();
  }
  $('site-map-addcorner').addEventListener('click', () => { if (drawing && !naming) { addCorner(...cross); canvas.focus(); } });
  canvas.addEventListener('keydown', e => {
    if (!drawing || naming || e.altKey || e.ctrlKey || e.metaKey) return;
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[e.key], n = e.shiftKey ? 10 : 1;
    if (d) cross = [cross[0] + d[0] * n, cross[1] + d[1] * n]; else if (e.key === ' ') addCorner(...cross); else return;
    e.preventDefault(); e.stopPropagation(); showCross(); redraw();
  });
  function finishDrawing() {
    if (!drawing || drawing.length < 3) { status.textContent = 'A zone needs at least 3 corners.'; return; }
    naming = true;
    $('site-map-finish').hidden = true;
    $('site-map-name-form').hidden = false;
    $('site-map-name').value = `Zone ${data.zones.length + 1}`;
    $('site-map-name').focus(); $('site-map-name').select();
  }
  $('site-map-draw').addEventListener('click', () => { setMode('2d'); setDrawing(true); });
  $('site-map-finish').addEventListener('click', finishDrawing);
  $('site-map-cancel').addEventListener('click', () => setDrawing(false));
  $('site-map-name-form').addEventListener('submit', ev => {
    ev.preventDefault();
    const body = { name: $('site-map-name').value.trim(), polygon: drawing };
    const id = 'z' + Date.now().toString(36);
    setDrawing(false);
    zoneAction(() => api('PUT', `/api/site-map/zones/${id}`, body), 'Zone saved as draft. Approve it to produce candidates.');
  });
  canvas.addEventListener('click', ev => {
    if (naming || !view2) return;
    const r = canvas.getBoundingClientRect();
    const [u, w] = [(ev.clientX - r.left) * canvas.width / r.width, (ev.clientY - r.top) * canvas.height / r.height];
    if (drawing) { const [x, y] = view2.inv(u, w); cross = [x, y]; showCross(); addCorner(x, y); return; }
    // Not drawing: click a track dot to select it for merging.
    let best = null, bd = 18;
    for (const tr of data.tracks) {
      const p = at(tr, t); if (!p) continue;
      const [x, y] = view2.px(p[0], p[1]), dd = Math.hypot(x - u, y - w);
      if (dd < bd) { bd = dd; best = tr.id; }
    }
    if (best) { setPick(pick.includes(best) ? pick.filter(i => i !== best) : [...pick, best].slice(-2)); status.textContent = pick.length ? `Selected tracks: ${pick.join(', ')}.` : 'No tracks selected.'; }
  });

  // ---- 3D view (three.js; z up, drag to orbit, wheel to zoom) ----
  let gl = null;
  function build3d() {
    if (gl) return;
    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setClearColor(0xf1ede5);
    el3.append(renderer.domElement);
    const scene = new THREE.Scene();
    const cam = new THREE.PerspectiveCamera(45, 1, 1, 3000);
    cam.up.set(0, 0, 1);
    gl = { renderer, scene, cam, yaw: -Math.PI / 2, pitch: 0.9, dist: 150, target: new THREE.Vector3(), dots: new Map(), linkLabels: new Map(), linkObjs: new Map(), base: new THREE.Vector3(), sphere: new THREE.SphereGeometry(0.6, 10, 8), mats: {} };
    const M = (c, o) => new THREE.MeshBasicMaterial(o ? { color: c, transparent: true, opacity: o } : { color: c });
    Object.assign(gl.mats, { dot: M(0x222222), hot: M(0xa33a32), who: M(0x853b13), dim: M(0xaaaaaa, 0.35), route: new THREE.MeshBasicMaterial({ color: 0xa74e1d, side: THREE.DoubleSide, depthTest: false }), tick: M(0xffffff) });
    let drag = null;
    const el = renderer.domElement;
    el.addEventListener('pointerdown', e => { drag = [e.clientX, e.clientY]; el.setPointerCapture(e.pointerId); });
    el.addEventListener('pointerup', () => { drag = null; });
    el.addEventListener('pointermove', e => {
      if (!drag) return;
      gl.yaw -= (e.clientX - drag[0]) * 0.006;
      gl.pitch = Math.min(1.5, Math.max(0.1, gl.pitch + (e.clientY - drag[1]) * 0.006));
      drag = [e.clientX, e.clientY]; redraw();
    });
    el.addEventListener('wheel', e => { e.preventDefault(); gl.dist = Math.min(1500, Math.max(15, gl.dist * Math.exp(e.deltaY * 0.001))); redraw(); }, { passive: false });
    new ResizeObserver(redraw).observe(el3);
  }

  function label(text, w = 128) {
    const c = document.createElement('canvas'); c.width = w; c.height = 40;
    const g = c.getContext('2d'); g.font = '600 26px sans-serif'; g.lineWidth = 6; g.strokeStyle = 'white';
    g.strokeText(text, 4, 28); g.fillStyle = '#222'; g.fillText(text, 4, 28);
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), depthTest: false }));
    sp.scale.set(w / 10, 4, 1); sp.renderOrder = 10; return sp;  // after the transparent ground, or far labels are painted over
  }

  function fill3d() {
    build3d();
    const { scene } = gl;
    scene.traverse(o => { if (o.geometry && o.geometry !== gl.sphere) o.geometry.dispose(); if (o.material && o.material.map) { o.material.map.dispose(); o.material.dispose(); } });
    scene.clear();
    const [x0, y0, x1, y1] = data.bounds;
    const zs = data.cameras.filter(c => c.height_above_ground_m != null).map(c => c.center[2] - c.height_above_ground_m);
    const gz = zs.length ? zs.reduce((a, b) => a + b) / zs.length : 0;
    gl.gz = gz;
    const tex = new THREE.Texture(ground); tex.needsUpdate = true; tex.colorSpace = THREE.SRGBColorSpace;
    const plane = new THREE.Mesh(new THREE.PlaneGeometry(x1 - x0, y1 - y0), new THREE.MeshBasicMaterial({ map: tex, transparent: true, side: THREE.DoubleSide }));
    plane.position.set((x0 + x1) / 2, (y0 + y1) / 2, gz); scene.add(plane);
    const xs = data.cameras.map(c => c.center[0]), ys = data.cameras.map(c => c.center[1]);
    gl.base.set((Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2, gz); gl.target = gl.base.clone();
    gl.dist = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)) * 1.1 + 80;
    for (const cam of data.cameras) {
      const poly = new THREE.Shape(cam.fov.map(p => new THREE.Vector2(p[0], p[1])));
      const m = new THREE.Mesh(new THREE.ShapeGeometry(poly), new THREE.MeshBasicMaterial({ color: 0x2b6487, transparent: true, opacity: 0.3, depthWrite: false, side: THREE.DoubleSide }));
      m.position.z = gz + 0.3; scene.add(m);
      const c = new THREE.Vector3(...cam.center), pts = [];
      cam.fov.forEach((p, i) => { if (i % 3 === 0) pts.push(c, new THREE.Vector3(p[0], p[1], gz + 0.3)); });
      scene.add(new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0x2b6487, transparent: true, opacity: 0.5 })));
      const mark = new THREE.Mesh(new THREE.SphereGeometry(1, 12, 8), new THREE.MeshBasicMaterial({ color: 0x222222 }));
      mark.position.copy(c); scene.add(mark);
      const lb = label(cam.name); lb.position.set(c.x, c.y, c.z + 4); scene.add(lb);
    }
    for (const z of data.zones) {
      const ok = z.status === 'approved';
      const pts = [...z.polygon, z.polygon[0]].map(p => new THREE.Vector3(p[0], p[1], gz + 0.6));
      const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), ok
        ? new THREE.LineBasicMaterial({ color: 0xa33a32 }) : new THREE.LineDashedMaterial({ color: 0x777777, dashSize: 1, gapSize: 1 }));
      line.computeLineDistances(); scene.add(line);
    }
    gl.dots.clear(); gl.linkLabels.clear(); gl.linkObjs.clear();
    const hotLb = label('⚠ candidate', 180);  // one texture shared by every candidate label
    for (const tr of data.tracks) {
      const d = new THREE.Mesh(gl.sphere, gl.mats.dot);
      const lb = new THREE.Sprite(hotLb.material); lb.scale.copy(hotLb.scale); lb.renderOrder = 10; lb.visible = false; d.userData.lb = lb; scene.add(d, lb); gl.dots.set(tr.id, d);
    }
    // Trails: one line-segment object for all tracks, vertex colours fading to the ground colour.
    const nSeg = data.tracks.length * TRAIL_N * 2 * 3;
    const tg = new THREE.BufferGeometry();
    tg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(nSeg), 3));
    tg.setAttribute('color', new THREE.BufferAttribute(new Float32Array(nSeg), 3));
    gl.trail = new THREE.LineSegments(tg, new THREE.LineBasicMaterial({ vertexColors: true }));
    gl.trail.frustumCulled = false; scene.add(gl.trail);
    gl.who = new THREE.Mesh(new THREE.RingGeometry(2, 2.8, 24), new THREE.MeshBasicMaterial({ color: 0xa74e1d, side: THREE.DoubleSide, depthTest: false }));
    gl.who.visible = false; gl.who.renderOrder = 9; scene.add(gl.who);
    gl.routeGroup = new THREE.Group(); scene.add(gl.routeGroup);
    for (const l of links || []) {
      const ends = linkEnds(l);
      if (!ends) continue;
      const man = isManual(l), pts = ends.map(p => new THREE.Vector3(p[0], p[1], p[2] + 0.6));
      const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), man
        ? new THREE.LineBasicMaterial({ color: 0x2b6487 }) : new THREE.LineDashedMaterial({ color: 0x2b6487, dashSize: 1.5, gapSize: 1 }));
      line.computeLineDistances(); scene.add(line);
      // Flat ring on the ground at the later end: the direction marker, as in 2D.
      const cap = new THREE.Mesh(new THREE.RingGeometry(0.5, 1, 16), new THREE.MeshBasicMaterial({ color: 0x2b6487, side: THREE.DoubleSide }));
      cap.position.copy(pts[1]); scene.add(cap);
      const lb = label(man ? MANUAL_TEXT : 'auto-linked, unreviewed', 320);
      lb.position.set((pts[0].x + pts[1].x) / 2, (pts[0].y + pts[1].y) / 2, pts[0].z + 9); lb.visible = false;
      scene.add(lb); gl.linkLabels.set(l.id, lb); gl.linkObjs.set(l.id, { line, cap, mat: line.material, capMat: cap.material });
    }
    updateSel3d();
  }

  // Selection changes in 3D: dim other links, rebuild the route ribbon and tick markers.
  function updateSel3d() {
    if (!gl || !gl.routeGroup) return;
    const dimLine = new THREE.LineBasicMaterial({ color: 0x2b6487, transparent: true, opacity: 0.15 });
    for (const [id, o] of gl.linkObjs) { const off = sel && !sel.linkIds.has(id); o.line.material = off ? dimLine : o.mat; o.cap.material = off ? gl.mats.dim : o.capMat; }
    for (const c of [...gl.routeGroup.children]) { gl.routeGroup.remove(c); if (c.geometry && c.geometry !== gl.sphere) c.geometry.dispose(); }
    if (!sel) return;
    const P = sel.route.points, pos = [], idx = [], w = 0.7, z = (gl.gz || 0) + 1.2;
    P.forEach((q, i) => {  // flat ribbon on the ground: two vertices per point, offset sideways
      const a = P[Math.max(0, i - 1)], b = P[Math.min(P.length - 1, i + 1)];
      let dx = b[1] - a[1], dy = b[2] - a[2]; const n = Math.hypot(dx, dy) || 1; dx /= n; dy /= n;
      pos.push(q[1] - dy * w, q[2] + dx * w, z, q[1] + dy * w, q[2] - dx * w, z);
      if (i) idx.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i - 1, 2 * i + 1, 2 * i);
    });
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setIndex(idx);
    const ribbon = new THREE.Mesh(g, gl.mats.route); ribbon.renderOrder = 5; gl.routeGroup.add(ribbon);
    for (const [, x, y] of sel.ticks) { const m = new THREE.Mesh(gl.sphere, gl.mats.tick); m.scale.setScalar(1.1); m.position.set(x, y, z + 0.3); m.renderOrder = 6; gl.routeGroup.add(m); }
  }

  function render3d() {
    if (!gl) return;
    const { renderer, scene, cam, target } = gl;
    const me = whoPos();
    target.copy(follow && me ? target.set(me[0], me[1], gl.gz) : gl.base);  // Follow keeps the selected person at the centre
    const w = el3.clientWidth, h = el3.clientHeight || w;
    if (!w) return;
    renderer.setSize(w, h, false);
    cam.aspect = w / h; cam.updateProjectionMatrix();
    cam.position.set(target.x + gl.dist * Math.cos(gl.pitch) * Math.cos(gl.yaw), target.y + gl.dist * Math.cos(gl.pitch) * Math.sin(gl.yaw), target.z + gl.dist * Math.sin(gl.pitch));
    cam.lookAt(target);
    const hot = new Set(activeEvents().map(e => e.track_id));
    for (const [id, lb] of gl.linkLabels) lb.visible = id === focusedLink;
    const tp = gl.trail.geometry.attributes.position.array, tc = gl.trail.geometry.attributes.color.array, steps = reduced.matches ? 1 : TRAIL_N;
    let n = 0;
    const bg = [0xf1, 0xed, 0xe5].map(v => v / 255), fg = [0x22, 0x22, 0x22].map(v => v / 255);
    for (const tr of data.tracks) {
      const d = gl.dots.get(tr.id), p = at(tr, t), inSel = !sel || sel.ids.has(tr.id);
      d.visible = !!p; d.userData.lb.visible = false;
      if (!p) continue;
      d.position.set(p[0], p[1], p[2] + 0.6);
      d.scale.setScalar(hot.has(tr.id) ? 2.2 : pick.includes(tr.id) ? 1.8 : 1);
      d.userData.lb.visible = hot.has(tr.id); d.userData.lb.position.set(p[0] + 14, p[1] - 6, p[2] + 1);
      d.material = hot.has(tr.id) ? gl.mats.hot : !inSel ? gl.mats.dim : sel ? gl.mats.who : gl.mats.dot;
      const t0 = tr.points[0][0];
      let a = at(tr, Math.max(t0, t - TRAIL_S));
      for (let k = 1; k <= steps && a; k++) {
        const b = at(tr, Math.max(t0, t - TRAIL_S * (1 - k / steps)));
        const f = (steps === 1 ? 0.45 : 0.08 + 0.5 * k / steps) * (inSel ? 1 : 0.3);
        for (const q of [a, b]) { tp.set([q[0], q[1], q[2] + 0.5], n * 3); tc.set([0, 1, 2].map(j => bg[j] + (fg[j] - bg[j]) * f), n * 3); n++; }
        a = b;
      }
    }
    gl.trail.geometry.setDrawRange(0, n);
    gl.trail.geometry.attributes.position.needsUpdate = gl.trail.geometry.attributes.color.needsUpdate = true;
    gl.who.visible = !!me;
    if (me) gl.who.position.set(me[0], me[1], gl.gz + 1.5);
    renderer.render(scene, cam);
  }

  // ---- mode, time, replay ----
  function redraw() {
    if (!data) return;
    if (mode === '2d') draw(); else render3d();
    $('site-map-time').textContent = `${fmt(t)} / ${fmt(duration)}`;
    seek.value = t; seek.setAttribute('aria-valuetext', `${fmt(t)} of ${fmt(duration)}`);
    const now = new Set(activeEvents());
    document.querySelectorAll('#site-map-events li').forEach((li, i) => {
      const n = li.querySelector('.now'); if (n) n.textContent = now.has(data.events[i]) ? 'Active now' : '';
    });
  }
  function setMode(m) {
    if (m === mode) return;
    if (m === '3d' && drawing) setDrawing(false);
    mode = m;
    canvas.hidden = m === '3d'; el3.hidden = m !== '3d';
    $('site-map-view').textContent = m === '3d' ? 'Top-down view' : '3D view';
    $('site-map-draw').disabled = m === '3d';
    $('site-map-caption').textContent = m === '3d'
      ? '3D view. Drag to orbit, scroll to zoom. Blue areas are ground a camera sees.'
      : 'Top-down view, north up. Distances in metres. In zone drawing mode, click the map to add corners.';
    if (m === '3d') fill3d();
    redraw();
  }
  function setTime(v) { t = Math.min(duration, Math.max(0, v)); redraw(); }
  function play(on) {
    playing = on && duration > 0;
    playBtn.textContent = playing ? 'Pause' : 'Play';
    if (playing) { last = performance.now(); requestAnimationFrame(tick); }
  }
  function tick(now) {
    if (!playing) return;
    t += (now - last) / 1000 * Number($('site-map-speed').value); last = now;
    if (t >= duration) { t = duration; play(false); }
    const t0 = performance.now();
    redraw();
    if (window.__siteMapPerf) window.__siteMapPerf.push(performance.now() - t0);  // test hook: per-frame draw cost in ms
    if (playing) requestAnimationFrame(tick);
  }
  playBtn.addEventListener('click', () => { if (t >= duration) t = 0; play(!playing); });
  seek.addEventListener('input', () => setTime(Number(seek.value)));
  $('site-map-view').addEventListener('click', () => setMode(mode === '2d' ? '3d' : '2d'));
  document.addEventListener('keydown', e => {
    if (e.altKey || e.ctrlKey || e.metaKey || !data) return;
    const tag = e.target.tagName, typing = tag === 'INPUT' && e.target.type !== 'range' || tag === 'TEXTAREA' || tag === 'SELECT';
    if (e.key === 'Escape' && (drawing || naming)) { setDrawing(false); return; }
    if (e.key === 'Enter' && drawing && !naming && !typing && tag !== 'BUTTON') { e.preventDefault(); finishDrawing(); return; }
    if (typing) return;
    const k = e.key.toLowerCase(), inLinks = e.target.closest && e.target.closest('#site-map-links');
    if (k === 's' && inLinks && focusedLink) { const l = links.find(x => x.id === focusedLink); if (l) linkAction(`${l.id}/split`, `Link split: track ${l.a} and track ${l.b} are no longer linked.`); return; }
    if (k === 'u' && inLinks && focusedLink) { if (canUndo(focusedLink)) linkAction(`${focusedLink}/undo`, 'Correction undone.'); else status.textContent = 'No correction to undo on this link.'; return; }
    if (k === 'm') { mergePicked(); return; }
    if (k === 'f' && sel) { setFollow(!follow); return; }
    if (e.key.toLowerCase() === 't') setMode(mode === '2d' ? '3d' : '2d');
    else if (e.key === ' ' && tag !== 'BUTTON') { e.preventDefault(); if (t >= duration) t = 0; play(!playing); }
    else if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && tag !== 'INPUT') setTime(t + (e.key === 'ArrowRight' ? 5 : -5));
  });

  async function load(name, keepTime = false) {
    slot = name;
    status.textContent = `Loading slot ${name}…`;
    const res = await fetch(`/api/site-map/${encodeURIComponent(name)}`);
    if (!res.ok) { status.textContent = `Slot ${name} is not available (HTTP ${res.status}).`; return; }
    data = await res.json();
    selected = null; pick = []; byId = new Map(data.tracks.map(x => [x.id, x]));
    const keepSel = keepTime && sel && sel.key; sel = null; follow = false; syncFollow();
    duration = Math.max(0, ...data.tracks.flatMap(tr => tr.points.map(p => p[0])));
    t = keepTime ? Math.min(t, duration) : 0;
    play(false);
    seek.max = duration; seek.disabled = playBtn.disabled = !duration;
    document.getElementById('site-map-source').textContent = data.source_note;
    status.textContent = `${data.cameras.length} cameras, ${data.tracks.length} tracks, ${data.events.length} candidate events in slot ${data.slot}.`
      + (duration ? '' : ' No track data for this slot yet, so replay is off.');
    await loadLinks();
    renderSide();
    renderPeople(keepSel);
    if (mode === '3d') fill3d();
    redraw();
  }

  async function init() {
    const res = await fetch('/api/site-map');
    const info = res.ok ? await res.json() : { slots: [] };
    if (!info.slots.length) {
      status.textContent = 'No site data yet. Run: uv run python -m evaluation.meva_slot';
      return;
    }
    select.replaceChildren(...info.slots.map(s => Object.assign(document.createElement('option'), { value: s, textContent: s })));
    select.addEventListener('change', () => load(select.value));
    ground.onload = () => { if (mode === '3d' && data) fill3d(); redraw(); };
    ground.src = '/api/site-map/ground.png';
    await load(info.slots[0]);
    const q = new URLSearchParams(location.search);  // deep link: ?view=3d&t=40
    if (q.get('t')) setTime(Number(q.get('t')) || 0);
    if (q.get('view') === '3d') setMode('3d');
  }

  init().catch(() => { status.textContent = 'The site map could not load.'; });
})();
