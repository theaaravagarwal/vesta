(() => {
  const button = document.getElementById('replay-annotations');
  if (!button) return;
  const status = document.getElementById('annotation-job-status');
  const base = '/api/videos/' + encodeURIComponent(button.dataset.videoId);
  let timer;
  async function poll() {
    try {
      const response = await fetch(base + '/annotation-job');
      if (!response.ok) throw new Error('Job status unavailable');
      const {job} = await response.json();
      const active = job && ['queued','processing'].includes(job.status);
      button.disabled = !!active;
      status.textContent = !job ? 'No annotated replay has been requested.' : job.status === 'done' ? 'Tracking replay complete. Reload this page to view the new annotations.' : `${job.status} · ${job.progress || 0}%${job.error ? ' · ' + job.error : ''}`;
      if (active) timer = setTimeout(poll, 2000);
    } catch (error) { status.textContent = error.message; button.disabled = false; }
  }
  button.addEventListener('click', async () => {
    clearTimeout(timer); button.disabled = true;
    try { const response = await fetch(base + '/annotations/replay', {method:'POST'}); const body = await response.json(); if (!response.ok) throw new Error(body.error || 'Could not queue replay'); await poll(); }
    catch (error) { status.textContent = error.message; button.disabled = false; }
  });
  window.addEventListener('pagehide', () => clearTimeout(timer));
  poll();
})();
