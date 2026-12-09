// Top-down site map: ground, camera coverage, blind spots. Model strings are set as text, never HTML.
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
    return { x0, y1, s, px: (x, y) => [(x - x0) * s, (y1 - y) * s] };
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
    const v = view();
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
    // 10 m scale bar
    const bar = 10 * v.s;
    ctx.fillStyle = color('--ink');
    ctx.fillRect(16, canvas.height - 24, bar, 4);
    ctx.fillText('10 m', 16, canvas.height - 30);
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
  }

  async function load(slot) {
    status.textContent = `Loading slot ${slot}…`;
    const res = await fetch(`/api/site-map/${encodeURIComponent(slot)}`);
    if (!res.ok) { status.textContent = `Slot ${slot} is not available (HTTP ${res.status}).`; return; }
    data = await res.json();
    selected = null;
    document.getElementById('site-map-source').textContent = data.source_note;
    status.textContent = `${data.cameras.length} cameras in slot ${data.slot}.`;
    renderSide();
    draw();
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
    ground.onload = draw;
    ground.src = '/api/site-map/ground.png';
    await load(info.slots[0]);
  }

  init().catch(() => { status.textContent = 'The site map could not load.'; });
})();
