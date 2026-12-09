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
  const fmt = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  const LABEL = { 'restricted zone entry': '⚠ restricted zone entry · candidate', dwell: '⏱ dwell in restricted zone · candidate' };
  const activeEvents = () => data.events.filter(e => t >= e.start_t && t <= e.end_t);

  // Interpolated [x, y, z] of a track at time s, or null when the track is not present then.
  function at(tr, s) {
    const p = tr.points;
    if (!p.length || s < p[0][0] || s > p[p.length - 1][0]) return null;
    let i = 1;
    while (i < p.length - 1 && p[i][0] < s) i++;
    if (p.length === 1) return p[0].slice(1);
    const a = p[i - 1], b = p[i], f = b[0] === a[0] ? 0 : Math.min(1, Math.max(0, (s - a[0]) / (b[0] - a[0])));
    return [0, 1, 2].map(k => a[k + 1] + (b[k + 1] - a[k + 1]) * f);
  }

  // Fit the cameras plus margin, not the whole site, so coverage is readable.
  function view() {
    const pts = data.cameras.flatMap(c => [c.center.slice(0, 2), ...c.fov]);
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    const pad = 20;
    let [x0, x1, y0, y1] = [Math.min(...xs) - pad, Math.max(...xs) + pad, Math.min(...ys) - pad, Math.max(...ys) + pad];
    const side = Math.max(x1 - x0, y1 - y0);
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    [x0, x1, y0, y1] = [cx - side / 2, cx + side / 2, cy - side / 2, cy + side / 2];
    const s = canvas.width / side;
    return { x0, y1, s, px: (x, y) => [(x - x0) * s, (y1 - y) * s], inv: (u, w) => [x0 + u / s, y1 - w / s] };
  }

  function hatch() {
    const tile = document.createElement('canvas');
    tile.width = tile.height = 8;
    const t = tile.getContext('2d');
    t.strokeStyle = color('--line-strong');
    t.lineWidth = 1.5;
    t.beginPath(); t.moveTo(0, 8); t.lineTo(8, 0); t.stroke();
    return ctx.createPattern(tile, 'repeat');
  }

  function draw() {
    if (!data) return;
    const v = view2 = view();
    const [bx0, by0, bx1, by1] = data.bounds;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const [gx, gy] = v.px(bx0, by1);
    const gw = (bx1 - bx0) * v.s, gh = (by1 - by0) * v.s;
    if (ground.complete && ground.naturalWidth) {
      ctx.drawImage(ground, gx, gy, gw, gh);
      // Hatch only where the site has ground; coverage fills hide it, leaving blind spots hatched.
      ctx.save();
      ctx.globalCompositeOperation = 'source-atop';
      ctx.fillStyle = hatch();
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.restore();
    }
    for (const cam of data.cameras) {
      const on = selected === null || selected === cam.name;
      ctx.beginPath();
      cam.fov.forEach((p, i) => { const [x, y] = v.px(p[0], p[1]); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
      ctx.closePath();
      ctx.fillStyle = color('--panel');  // opaque under-fill hides the blind-spot hatch
      ctx.fill();
      ctx.globalAlpha = on ? 0.35 : 0.12;
      ctx.fillStyle = color('--blue');
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.lineWidth = selected === cam.name ? 3 : 1.5;
      ctx.strokeStyle = color('--blue');
      ctx.stroke();
    }
    ctx.font = '600 14px ' + color('--font');
    for (const cam of data.cameras) {
      const [x, y] = v.px(cam.center[0], cam.center[1]);
      ctx.fillStyle = color('--ink');
      ctx.beginPath(); ctx.arc(x, y, selected === cam.name ? 7 : 5, 0, Math.PI * 2); ctx.fill();
      ctx.lineWidth = 3; ctx.strokeStyle = 'white';
      ctx.strokeText(cam.name, x + 9, y - 7);
      ctx.fillText(cam.name, x + 9, y - 7);
    }
    drawZones(v);
    drawTracks(v);
    // 10 m scale bar
    const bar = 10 * v.s;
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
    }
  }

  function drawTracks(v) {
    const hot = new Map(activeEvents().map(e => [e.track_id, e.kind]));
    ctx.font = '600 13px ' + color('--font');
    for (const tr of data.tracks) {
      const p = at(tr, t);
      if (!p) continue;
      const [x, y] = v.px(p[0], p[1]);
      const kind = hot.get(tr.id);
      ctx.lineWidth = 2; ctx.strokeStyle = 'white';
      ctx.fillStyle = kind ? color('--red') : color('--ink');
      ctx.beginPath(); ctx.arc(x, y, kind ? 9 : 5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      if (kind) {
        ctx.fillStyle = color('--red'); ctx.lineWidth = 3;
        ctx.strokeText(LABEL[kind], x + 12, y + 4); ctx.fillText(LABEL[kind], x + 12, y + 4);
      }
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
    renderEvents(); renderZones();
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

  // ---- zone drawing (top-down only) ----
  function setDrawing(on) {
    drawing = on ? [] : null; naming = false;
    $('site-map-draw').setAttribute('aria-pressed', String(on));
    $('site-map-draw').hidden = on;
    $('site-map-finish').hidden = $('site-map-cancel').hidden = !on;
    $('site-map-name-form').hidden = true;
    canvas.style.cursor = on ? 'crosshair' : '';
    if (on) status.textContent = 'Drawing zone: click the map to add corners, then Finish or Enter.';
    redraw();
  }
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
    if (!drawing || naming || !view2) return;
    const r = canvas.getBoundingClientRect();
    const [x, y] = view2.inv((ev.clientX - r.left) * canvas.width / r.width, (ev.clientY - r.top) * canvas.height / r.height);
    drawing.push([Math.round(x * 100) / 100, Math.round(y * 100) / 100]);
    redraw();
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
    gl = { renderer, scene, cam, yaw: -Math.PI / 2, pitch: 0.9, dist: 150, target: new THREE.Vector3(), dots: new Map(), dynamic: [] };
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

  function label(text) {
    const c = document.createElement('canvas'); c.width = 128; c.height = 40;
    const g = c.getContext('2d'); g.font = '600 26px sans-serif'; g.lineWidth = 6; g.strokeStyle = 'white';
    g.strokeText(text, 4, 28); g.fillStyle = '#222'; g.fillText(text, 4, 28);
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), depthTest: false }));
    sp.scale.set(12.8, 4, 1); return sp;
  }

  function fill3d() {
    build3d();
    const { scene } = gl;
    scene.clear();
    const [x0, y0, x1, y1] = data.bounds;
    const zs = data.cameras.filter(c => c.height_above_ground_m != null).map(c => c.center[2] - c.height_above_ground_m);
    const gz = zs.length ? zs.reduce((a, b) => a + b) / zs.length : 0;
    gl.gz = gz;
    const tex = new THREE.Texture(ground); tex.needsUpdate = true; tex.colorSpace = THREE.SRGBColorSpace;
    const plane = new THREE.Mesh(new THREE.PlaneGeometry(x1 - x0, y1 - y0), new THREE.MeshBasicMaterial({ map: tex, transparent: true, side: THREE.DoubleSide }));
    plane.position.set((x0 + x1) / 2, (y0 + y1) / 2, gz); scene.add(plane);
    const xs = data.cameras.map(c => c.center[0]), ys = data.cameras.map(c => c.center[1]);
    gl.target.set((Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2, gz);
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
    gl.dots.clear();
    for (const tr of data.tracks) {
      const d = new THREE.Mesh(new THREE.SphereGeometry(0.6, 10, 8), new THREE.MeshBasicMaterial({ color: 0x222222 }));
      scene.add(d); gl.dots.set(tr.id, d);
    }
  }

  function render3d() {
    if (!gl) return;
    const { renderer, scene, cam, target } = gl;
    const w = el3.clientWidth, h = el3.clientHeight || w;
    if (!w) return;
    renderer.setSize(w, h, false);
    cam.aspect = w / h; cam.updateProjectionMatrix();
    cam.position.set(target.x + gl.dist * Math.cos(gl.pitch) * Math.cos(gl.yaw), target.y + gl.dist * Math.cos(gl.pitch) * Math.sin(gl.yaw), target.z + gl.dist * Math.sin(gl.pitch));
    cam.lookAt(target);
    const hot = new Set(activeEvents().map(e => e.track_id));
    for (const tr of data.tracks) {
      const d = gl.dots.get(tr.id), p = at(tr, t);
      d.visible = !!p;
      if (!p) continue;
      d.position.set(p[0], p[1], p[2] + 0.6);
      d.scale.setScalar(hot.has(tr.id) ? 2.2 : 1);
      d.material.color.set(hot.has(tr.id) ? 0xa33a32 : 0x222222);
    }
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
    redraw();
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
    selected = null;
    duration = Math.max(0, ...data.tracks.flatMap(tr => tr.points.map(p => p[0])));
    t = keepTime ? Math.min(t, duration) : 0;
    play(false);
    seek.max = duration; seek.disabled = playBtn.disabled = !duration;
    document.getElementById('site-map-source').textContent = data.source_note;
    status.textContent = `${data.cameras.length} cameras, ${data.tracks.length} tracks, ${data.events.length} candidate events in slot ${data.slot}.`
      + (duration ? '' : ' No track data for this slot yet, so replay is off.');
    renderSide();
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
