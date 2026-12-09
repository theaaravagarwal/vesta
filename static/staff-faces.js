(() => {
  const status = document.getElementById('staff-status');
  const list = document.getElementById('staff-list');
  const say = text => { status.textContent = text; };

  async function load() {
    const res = await fetch('/api/staff-faces');
    const data = await res.json();
    document.getElementById('threshold-note').textContent = data.threshold_recorded
      ? '' : 'No match threshold is recorded, so no one is shown as a staff match yet.';
    list.replaceChildren();
    if (!data.people.length) { const li = document.createElement('li'); li.textContent = 'No one enrolled.'; list.append(li); return; }
    for (const p of data.people) {
      const li = document.createElement('li');
      const label = document.createElement('span');
      label.textContent = `${p.name} · enrolled ${p.enrolled_at.slice(0, 10)} · opt-in recorded`;
      const del = document.createElement('button');
      del.type = 'button'; del.className = 'button secondary'; del.textContent = 'Delete';
      del.setAttribute('aria-label', `Delete ${p.name}`);
      del.addEventListener('click', async () => {
        const r = await fetch(`/api/staff-faces/${encodeURIComponent(p.id)}`, { method: 'DELETE' });
        say(r.ok ? `Deleted ${p.name}.` : 'Delete failed.');
        load();
      });
      li.append(label, del); list.append(li);
    }
  }

  document.getElementById('enroll-form').addEventListener('submit', async event => {
    event.preventDefault();
    const form = new FormData();
    form.set('name', document.getElementById('staff-name').value);
    form.set('photo', document.getElementById('staff-photo').files[0]);
    form.set('opt_in', document.getElementById('staff-optin').checked ? 'true' : '');
    say('Enrolling…');
    const r = await fetch('/api/staff-faces', { method: 'POST', body: form });
    const body = await r.json().catch(() => ({}));
    if (r.ok) { event.target.reset(); say('Enrolled. The photo was discarded.'); } else say(`Not enrolled: ${body.error || r.status}`);
    load();
  });
  load();
})();
