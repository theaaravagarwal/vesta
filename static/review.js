(() => {
  'use strict';
  const q = (selector, root = document) => root.querySelector(selector);
  const el = {
    uploadForm:q('#upload-form'),
    videoFile:q('#video-file'),
    uploadSubmit:q('#upload-submit'),
    videoList:q('#video-list'),
    videoCount:q('#video-count'),
    webcamPreview:q('#webcam-preview'),
    webcamOpen:q('#webcam-open'),
    webcamClose:q('#webcam-close'),
    webcamRecord:q('#webcam-record'),
    webcamStop:q('#webcam-stop'),
    webcamAnalyze:q('#webcam-analyze'),
    webcamStatus:q('#webcam-status'),
    cameraMonitorPreview:q('#camera-monitor-preview'),
    cameraMonitorStart:q('#camera-monitor-start'),
    cameraMonitorStop:q('#camera-monitor-stop'),
    cameraMonitorStatus:q('#camera-monitor-status'),
    empty:q('#empty-stage'),
    detail:q('#detail-stage'),
    name:q('#video-name'),
    meta:q('#video-meta'),
    source:q('#source-video'),
    unavailable:q('#video-unavailable'),
    unavailableDetail:q('#video-unavailable-detail'),
    reanalyze:q('#reanalyze-button'),
    cancel:q('#cancel-button'),
    job:q('#job-panel'),
    jobTitle:q('#job-title'),
    jobStage:q('#job-stage'),
    jobProgress:q('#job-progress'),
    jobPercent:q('#job-percent'),
    jobError:q('#job-error'),
    timeline:q('#timeline'),
    timelineHint:q('#timeline-hint'),
    timelineDuration:q('#timeline-duration'),
    events:q('#event-list'),
    storage:q('#storage-banner'),
    storageCopy:q('#storage-copy'),
    system:q('#system-state'),
    sceneCard:q('#scene-card'),
    sceneStatus:q('#scene-status'),
    sceneBadge:q('#scene-badge'),
    sceneEmpty:q('#scene-empty'),
    sceneEditor:q('#scene-editor'),
    sceneFrame:q('#scene-frame'),
    sceneSvg:q('#scene-svg'),
    sceneHandles:q('#scene-handles'),
    suggest:q('#suggest-scene'),
    newRegion:q('#new-region'),
    redraw:q('#redraw-region'),
    suggestionMessage:q('#scene-suggestion-message'),
    regionList:q('#region-list'),
    scheduleEnable:q('#schedule-enable'),
    scheduleInputs:q('#schedule-inputs'),
    scheduleStart:q('#schedule-start'),
    scheduleEnd:q('#schedule-end'),
    scheduleTz:q('#schedule-timezone'),
    scheduleGuidance:q('#schedule-guidance'),
    saveScene:q('#save-scene'),
    outbox:q('#outbox-list'),
    toast:q('#toast-region')
  };
  const state = {
    videos:[],
    selectedId:null,
    detail:null,
    regions:[],
    selectedRegionId:null,
    drawing:null,
    sceneDirty:false,
    correctionDrafts:new Map(),
    media:{
      id:null,
      ready:false,
      error:false,
      retriedReady:false
    },
    poll:null,
    requestId:0,
    frameLoadedFor:null,
    renderAcknowledged:new Set(),
    renderAcknowledging:new Set()
  };
  function createRemoteFrame(id, alt, parent, before) {
    const image=document.createElement('img');
    image.id=id;
    image.alt=alt;
    image.hidden=true;
    parent.insertBefore(image,before);
    return image;
  }
  // Privacy: campus footage is blurred full-frame by CSS ([data-privacy-blur]) until a reviewer opts in per surface.
  // The choice lives only in this page session (no storage), so a reload blurs again.
  function guardPrivacy(node) {
    if(node.dataset.privacyGuarded)return;
    node.dataset.privacyGuarded='1';
    node.setAttribute('data-privacy-blur','');
    const button=document.createElement('button');
    button.type='button';
    button.className='privacy-reveal';
    button.textContent='Show unblurred (reviewer)';
    button.setAttribute('aria-pressed','false');
    button.addEventListener('click',()=>{
      const open=node.toggleAttribute('data-unblurred');
      button.setAttribute('aria-pressed',String(open));
    });
    node.before(button);
    const sync=()=>{ button.hidden=node.hidden; };
    sync();
    new MutationObserver(sync).observe(node,{attributes:true,attributeFilter:['hidden']});
  }
  const monitorFrame=createRemoteFrame('monitor-frame','Latest available camera frame',q('#monitor-preview'),q('#monitor-frame-empty'));
  const setupReferenceFrame=createRemoteFrame('setup-reference-frame','Available reference frame for calibration',q('#line-drawer'),q('#line-drawer-svg'));
  const monitorFrameEmpty=q('#monitor-frame-empty'),
  setupReferenceEmpty=q('#setup-reference-empty');
  [monitorFrame,setupReferenceFrame].forEach(guardPrivacy);
  document.querySelectorAll('[data-privacy-blur]').forEach(guardPrivacy);
  monitorFrame.addEventListener('error',()=>{
    monitorFrame.hidden=true;
    monitorFrameEmpty.hidden=false;
    monitorFrameEmpty.textContent='Latest preview frame could not be loaded. Refresh after the collector publishes another frame.';
  });
  monitorFrame.addEventListener('load',()=>{
    monitorFrame.hidden=false;
    monitorFrameEmpty.hidden=true;
  });
  setupReferenceFrame.addEventListener('error',()=>{
    setupReferenceFrame.hidden=true;
    setupReferenceEmpty.hidden=false;
    setupReferenceEmpty.textContent='Reference frame could not be loaded. Capture a new reference view before proposing it.';
  });
  setupReferenceFrame.addEventListener('load',()=>{
    setupReferenceFrame.hidden=false;
    setupReferenceEmpty.hidden=true;
    renderLineDrawing();
  });
  const active = new Set(['queued','processing']);
  const webcam = {
    stream:null,
    recorder:null,
    chunks:[],
    file:null,
    url:null,
    timer:null,
    startedAt:null
  };
  const monitor = {
    stream:null,
    recorder:null,
    cameraId:null,
    sessionId:null,
    inFlight:null,
    pending:null,
    uploading:false,
    controller:null,
    retryTimer:null,
    chunkTimer:null,
    running:false,
    paused:false,
    stopping:false,
    lost:false
  };
  const CAMERA_CHUNK_MS = 10000;

  function formatDate(value) {
    if (!value) return 'Capture time unknown';
    const date = new Date(value);
    return Number.isNaN(date.valueOf()) ? 'Capture time unknown' : date.toLocaleString([], {
      dateStyle:'medium',
      timeStyle:'short'
    });
  }
  function formatSeconds(seconds) {
    if (!Number.isFinite(Number(seconds))) return '—';
    const total = Math.max(0, Math.round(Number(seconds)));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${m}:${String(s).padStart(2,'0')}`;
  }
  function message(text, error = false) {
    const node = document.createElement('div');
    node.className = `toast${error ? ' error' : ''}`;
    node.textContent = text;
    el.toast.append(node);
    window.setTimeout(() => node.remove(), 4500);
  }
  function apiError(error, fallback) {
    return error && error.message ? error.message : fallback;
  }
  function cameraCapturePrerequisite(label) {
    if (!window.isSecureContext) return `${label} is unavailable because this page is not secure. Open the Vesta dashboard at its HTTPS Tailscale address (or localhost), then try again.`;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return `${label} requires a browser that supports camera access.`;
    if (!window.MediaRecorder) return `${label} requires a browser that supports video recording.`;
    return '';
  }
  async function api(url, options = {}) {
    const response = await fetch(url, {
      headers:{
        Accept:'application/json',
        ...(options.headers || {})
      },
      ...options
    });
    let body = null;
    try {
      body = await response.json();
    } catch (_) {
      /* source endpoints do not return JSON */
    }
    if (!response.ok) {
      const error = new Error((body && body.error) || `Request failed (${response.status})`);
      error.status=response.status;
      error.retryAfter=Number((body && body.retry_after_s) || response.headers.get('Retry-After') || 0);
      throw error;
    }
    return body;
  }
  function setText(node, text) {
    node.textContent = text || '';
  }
  function clear(node) {
    node.replaceChildren();
  }
  function setBadge(node, status, label) {
    node.className = `badge ${status || 'muted'}`;
    node.textContent = label;
  }
  function statusCopy(status) {
    return ({
      queued:'Queued',
      processing:'Analyzing',
      done:'Ready',
      error:'Needs attention',
      cancelled:'Cancelled',
      evicted:'Evicted'
    })[status] || 'Unknown';
  }
  function isActiveDetail(detail) {
    return Boolean(detail && ((detail.job && active.has(detail.job.status)) || (detail.scene && active.has(detail.scene.status))));
  }

  async function loadSystem() {
    try {
      const data = await api('/api/system');
      const storage = data.storage || {};
      const worker = data.worker || {};
      const parts = [];
      if (storage.paused || Number(storage.used_percent) >= 85) {
        el.storage.hidden = false;
        setText(el.storageCopy, storage.message || 'Storage is under pressure. Uploading or analysis may be paused.');
      } else el.storage.hidden = true;
      parts.push(worker.alive ? 'Review worker ready' : 'Review worker unavailable');
      if (data.model) parts.push(`Model: ${data.model}`);
      setText(el.system, parts.join(' · '));
      el.system.className = `system-state ${worker.alive ? (storage.paused ? 'warning' : 'ready') : 'error'}`;
    } catch (err) {
      setText(el.system, `Service status unavailable: ${apiError(err, 'retry later')}`);
      el.system.className = 'system-state error';
    }
  }
  async function loadOutbox() {
    try {
      const data = await api('/api/outbox');
      loadAlertChannel();
      clear(el.outbox);
      const items = Array.isArray(data.items) ? data.items : [];
      if (!items.length) {
        const p = document.createElement('p');
        p.className = 'quiet';
        p.textContent = 'No notifications are waiting.';
        el.outbox.append(p);
        return;
      }
      items.forEach(item => {
        const row = document.createElement('div');
        row.className = 'outbox-item';
        const title = document.createElement('strong');
        title.textContent = item.kind === 'camera_stale' ? `Camera not reporting: ${item.camera_id || 'unknown camera'}` : (item.action || 'Event notification');
        const meta = document.createElement('span');
        meta.textContent = `${outboxStatusText(item)} · ${formatDate(item.created_at)}`;
        row.append(title, meta);
        el.outbox.append(row);
      });
    } catch (err) {
      clear(el.outbox);
      const p = document.createElement('p');
      p.className = 'quiet';
      p.textContent = `Outbox unavailable: ${apiError(err, 'retry later')}`;
      el.outbox.append(p);
    }
  }
  async function loadVideos(keepSelection = true) {
    try {
      const data = await api('/api/videos');
      state.videos = Array.isArray(data.videos) ? data.videos : [];
      renderVideos();
      const linked = !state.selectedId && new URLSearchParams(location.search).get('video');
      if (linked && state.videos.some(v => v.id === linked)) await selectVideo(linked);
      else if (!keepSelection && state.videos[0]) await selectVideo(state.videos[0].id);
    } catch (err) {
      clear(el.videoList);
      const p = document.createElement('p');
      p.className = 'video-list-empty';
      p.textContent = `Video list unavailable: ${apiError(err, 'retry later')}`;
      el.videoList.append(p);
      setText(el.videoCount, 'Video list unavailable');
    }
  }
  function renderVideos() {
    clear(el.videoList);
    setText(el.videoCount, state.videos.length ? `${state.videos.length} video${state.videos.length === 1 ? '' : 's'}` : 'No uploaded videos');
    if (!state.videos.length) {
      const p = document.createElement('p');
      p.className = 'video-list-empty';
      p.textContent = 'Your uploaded videos will appear here.';
      el.videoList.append(p);
      return;
    }
    state.videos.forEach(video => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `video-row${video.id === state.selectedId ? ' selected' : ''}`;
      button.setAttribute('aria-pressed', String(video.id === state.selectedId));
      const dot = document.createElement('span');
      dot.className = `dot ${video.status || ''}`;
      dot.setAttribute('aria-hidden','true');
      const copy = document.createElement('span');
      const title = document.createElement('strong');
      title.textContent = video.name || 'Untitled video';
      const meta = document.createElement('span');
      meta.textContent = `${statusCopy(video.status)} · ${formatDate(video.captured_at || video.created_at)}`;
      copy.append(title,meta);
      button.append(dot,copy);
      button.addEventListener('click', () => selectVideo(video.id));
      el.videoList.append(button);
    });
  }
  async function selectVideo(id) {
    if (!id) return;
    state.selectedId = id;
    state.sceneDirty = false;
    state.correctionDrafts.clear();
    state.media = {
      id:null,
      ready:false,
      error:false,
      retriedReady:false
    };
    state.requestId += 1;
    stopPolling();
    renderVideos();
    el.empty.hidden = true;
    el.detail.hidden = false;
    setText(el.name, 'Loading video…');
    setText(el.meta, 'Retrieving review details');
    clear(el.events);
    clear(el.timeline);
    try {
      const detail = await api(`/api/videos/${encodeURIComponent(id)}`);
      if (id !== state.selectedId) return;
      state.detail = detail;
      renderDetail(detail, false);
      startPollingIfNeeded();
    } catch (err) {
      setText(el.name, 'Unable to load video');
      setText(el.meta, apiError(err,'Try choosing the video again.'));
      message(apiError(err,'Unable to load video'), true);
    }
  }
  function renderDetail(detail, fromPoll) {
    const video = detail.video || {};
    const inspect=document.getElementById('annotated-review-link');
    if(inspect){
      inspect.href='/videos/'+encodeURIComponent(video.id)+'/inspect';
      inspect.hidden=!video.id;
    }
    const job = detail.job || {};
    const replay=video.replay_source&&video.replay_source.source_kind==='replay';
    setText(el.name, video.name || 'Untitled video');
    const capture=replay ? (video.captured_at||video.created_at ? 'Played back '+formatDate(video.captured_at||video.created_at) : 'Playback time unknown') : video.captured_at ? 'Captured '+formatDate(video.captured_at) : 'Capture time unknown';
    const source=replay ? 'REPLAY — recorded clip' : video.source_kind==='browser_camera' ? 'Browser camera chunk · analysis may be delayed' : video.source_kind==='boundary_collector' ? 'Boundary collector evidence' : video.source_kind==='boundary_test_capture' ? 'Boundary test capture' : 'Uploaded video';
    setText(el.meta, source+' · '+capture+' · '+formatSeconds(video.duration_s)+' · '+statusCopy(video.status));
    renderJob(job, video);
    renderMedia(video, fromPoll);
    renderTimeline(Array.isArray(detail.events) ? detail.events : [], video.duration_s);
    renderEvents(Array.isArray(detail.events) ? detail.events : []);
    renderScene(detail.scene || {
      status:'empty',
      regions:[]
    }, video);
    el.reanalyze.disabled = active.has(job.status) || active.has(video.status);
    el.cancel.hidden = !active.has(job.status);
    el.reanalyze.title = (job.status === 'error' && job.error) ? job.error : '';
  }
  function renderJob(job, video) {
    const running = active.has(job.status);
    const failure = job.status === 'error' || video.status === 'error';
    el.job.hidden = !(running || failure || job.status === 'cancelled');
    setText(el.jobTitle, running ? `Analysis ${job.status}` : failure ? (video.source_kind === 'browser_camera' ? 'Inference failed' : 'Analysis could not finish') : 'Analysis cancelled');
    setText(el.jobStage, job.stage || (failure ? 'Review the error and try again when ready.' : ''));
    const progress = Number.isFinite(Number(job.progress)) ? Math.max(0, Math.min(100, Number(job.progress))) : 0;
    el.jobProgress.style.setProperty('--progress', String(progress / 100));
    setText(el.jobPercent, running ? `${Math.round(progress)}%` : '');
    const error = job.error || video.error;
    el.jobError.hidden = !error;
    setText(el.jobError, error || '');
  }
  function renderMedia(video, fromPoll) {
    const url = video.media_url || (video.id ? `/api/videos/${encodeURIComponent(video.id)}/media` : '');
    if (video.status === 'evicted' || !url) {
      el.source.pause();
      el.source.removeAttribute('src');
      el.source.load();
      el.unavailable.hidden = false;
      setText(el.unavailableDetail, video.error || 'The source media is no longer retained.');
      return;
    }
    const ready = typeof video.media_ready === 'boolean' ? video.media_ready : video.status === 'done';
    const changedVideo = state.media.id !== video.id;
    const becameReady = !changedVideo && !state.media.ready && ready;
    const retryAfterError = !changedVideo && state.media.error && ready && !state.media.retriedReady;
    const showingCurrentSource = el.source.dataset.videoId === String(video.id);
    if (changedVideo || !fromPoll || !showingCurrentSource || becameReady || retryAfterError) {
      const savedTime = showingCurrentSource ? el.source.currentTime : 0;
      state.media = {
        id:video.id,
        ready,
        error:false,
        retriedReady:retryAfterError
      };
      el.source.dataset.videoId = String(video.id);
      el.source.src = url;
      el.source.load();
      if (savedTime > 0) el.source.addEventListener('loadedmetadata', () => {
        el.source.currentTime = savedTime;
      }, {
        once:true
      });
    } else state.media.ready = ready;
    if (!state.media.error) el.unavailable.hidden = true;
  }
  function renderTimeline(events, duration) {
    clear(el.timeline);
    setText(el.timelineDuration, Number.isFinite(Number(duration)) ? formatSeconds(duration) : 'Duration unknown');
    setText(el.timelineHint, events.length ? 'Select a mark to seek the source video.' : 'Candidate events appear here after analysis.');
    if (!events.length || !Number.isFinite(Number(duration)) || Number(duration) <= 0) {
      const p = document.createElement('span');
      p.className = 'timeline-empty';
      p.textContent = events.length ? 'The video duration is unavailable, so events cannot be placed on the timeline.' : 'No candidate events yet.';
      el.timeline.append(p);
      return;
    }
    events.forEach(event => {
      const start = Math.max(0, Number(event.start_s) || 0);
      const end = Math.max(start, Number(event.end_s) || start);
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `timeline-item ${event.review_status || ''}`;
      button.style.left = `${Math.min(98, (start / duration) * 100)}%`;
      button.style.width = `${Math.max(.9, Math.min(100 - (start / duration) * 100, ((end - start) / duration) * 100))}%`;
      button.title = `${event.action || 'Candidate event'} at ${formatSeconds(start)}`;
      button.setAttribute('aria-label', `${event.action || 'Candidate event'}, ${formatSeconds(start)} to ${formatSeconds(end)}`);
      button.addEventListener('click', () => seekTo(start));
      el.timeline.append(button);
    });
  }
  function seekTo(seconds) {
    if (!el.source.src) return;
    el.source.currentTime = Math.max(0, Number(seconds) || 0);
    el.source.play().catch(() => {});
    el.source.focus();
  }
  function renderEvents(events) {
    const ids = new Set(events.map(event => event.id));
    for (const id of state.correctionDrafts.keys()) if (!ids.has(id)) state.correctionDrafts.delete(id);
    clear(el.events);
    if (!events.length) {
      const empty = document.createElement('div');
      empty.className = 'event-empty';
      empty.textContent = 'There are no candidate events to review yet.';
      el.events.append(empty);
      return;
    }
    events.sort((a,b) => Number(a.start_s || 0) - Number(b.start_s || 0)).forEach(event => {
      const card=makeEventCard(event);
      card.dataset.eventId=event.id;
      el.events.append(card);
    });
  }
  function makeButton(label, className, onClick) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `button ${className || ''}`;
    button.textContent = label;
    button.addEventListener('click', onClick);
    return button;
  }
  function makeEventCard(event) {
    const card = document.createElement('article');
    card.className = 'event-card';
    const head = document.createElement('div');
    head.className = 'event-head';
    const main = document.createElement('div');
    const titleRow = document.createElement('div');
    titleRow.className = 'event-title-row';
    const title = document.createElement('h3');
    title.className = 'event-title';
    title.textContent = event.action || 'Candidate event';
    titleRow.append(title);
    if (event.review_status && event.review_status !== 'unreviewed') {
      const b = document.createElement('span');
      setBadge(b,event.review_status,event.review_status);
      titleRow.append(b);
    }
    if (event.pinned) {
      const b = document.createElement('span');
      setBadge(b,'pinned','Pinned');
      titleRow.append(b);
    }
    const desc = document.createElement('p');
    desc.className = 'event-description';
    desc.textContent = event.description || 'No model description was returned.';
    main.append(titleRow,desc);
    const time = document.createElement('span');
    time.className = 'event-time';
    time.textContent = `${formatSeconds(event.start_s)}–${formatSeconds(event.end_s)}`;
    head.append(main,time);
    card.append(head);
    const evidence = document.createElement('div');
    evidence.className = 'evidence-block';
    const evidenceTitle = document.createElement('strong');
    evidenceTitle.textContent = 'Evidence';
    const list = document.createElement('ul');
    const rows = Array.isArray(event.evidence) ? event.evidence : [];
    if (rows.length) rows.forEach(text => {
      const li = document.createElement('li');
      li.textContent = text;
      list.append(li);
    });
    else {
      const li = document.createElement('li');
      li.textContent = 'No evidence notes were returned.';
      list.append(li);
    }
    evidence.append(evidenceTitle,list);
    card.append(evidence);
    const uncertainty = document.createElement('div');
    uncertainty.className = 'uncertainty-block';
    const uncertaintyTitle = document.createElement('strong');
    uncertaintyTitle.textContent = 'Uncertainty';
    const uncertaintyCopy = document.createElement('p');
    uncertaintyCopy.textContent = event.uncertainty || 'No uncertainty explanation was returned.';
    uncertainty.append(uncertaintyTitle,uncertaintyCopy);
    card.append(uncertainty);
    appendAiDescription(card,event);
    const actions = document.createElement('div');
    actions.className = 'event-actions';
    actions.append(makeButton('Seek source','secondary',() => seekTo(event.start_s)), makeButton(event.review_status === 'confirmed' ? 'Confirmed' : 'Confirm', event.review_status === 'confirmed' ? 'primary' : 'secondary', () => updateEvent(event.id,{
      review_status:'confirmed'
    })), makeButton(event.review_status === 'dismissed' ? 'Dismissed' : 'Dismiss', event.review_status === 'dismissed' ? 'danger' : 'secondary', () => updateEvent(event.id,{
      review_status:'dismissed'
    })), makeButton(event.pinned ? 'Unpin' : 'Pin','secondary',() => updateEvent(event.id,{
      pinned:!event.pinned
    })));
    if (event.clip_url) actions.append(makeButton('Play evidence clip','secondary clip-button',() => playClip(event.clip_url,event)));
    card.append(actions);
    const correction = document.createElement('div');
    correction.className = 'correction-row';
    const input = document.createElement('input');
    input.type = 'text';
    input.value = state.correctionDrafts.has(event.id) ? state.correctionDrafts.get(event.id) : (event.correction || '');
    input.placeholder = 'Add a reviewer correction';
    input.setAttribute('aria-label',`Correction for ${event.action || 'event'}`);
    input.addEventListener('input', () => state.correctionDrafts.set(event.id, input.value));
    const save = makeButton('Save correction','secondary',() => updateEvent(event.id,{
      correction:input.value.trim()
    }));
    correction.append(input,save);
    card.append(correction);
    const model = document.createElement('p');
    model.className = 'event-model';
    model.textContent = event.model ? `Model: ${event.model}${event.config_version ? ` · config ${event.config_version}` : ''}` : 'Model details unavailable';
    card.append(model);
    return card;
  }
  async function updateEvent(id, payload) {
    try {
      await api(`/api/events/${encodeURIComponent(id)}`,{
        method:'PATCH',
        headers:{
          'Content-Type':'application/json'
        },
        body:JSON.stringify(payload)
      });
      if (Object.hasOwn(payload,'correction')) state.correctionDrafts.delete(id);
      message('Review decision saved.');
      await refreshDetail();
      await loadOutbox();
    } catch (err) {
      message(apiError(err,'Unable to save review decision'),true);
    }
  }
  function playClip(url, event) {
    if (!url) return;
    el.source.src = url;
    el.source.dataset.videoId = `clip:${event.id}`;
    el.source.load();
    el.source.play().catch(() => {});
    message('Playing compressed evidence clip. Seek source to return to the original video.');
  }
  function sceneStatusLabel(scene) {
    return ({
      empty:'No scene',
      queued:'Suggestion queued',
      processing:'Suggesting',
      suggested:'Suggested',
      approved:'Approved',
      error:'Needs attention'
    })[scene.status] || 'Unknown';
  }
  function renderScene(scene, video) {
    const hasVideo = Boolean(video && video.id);
    el.sceneEditor.hidden = !hasVideo;
    el.sceneEmpty.hidden = hasVideo;
    setText(el.sceneStatus, hasVideo ? (scene.error || (scene.approved ? 'Approved geometry is advisory context, not proof of crossing.' : 'Draw or review regions before approval.')) : 'Select a video to annotate its scene.');
    setBadge(el.sceneBadge,scene.status === 'approved' ? 'confirmed' : scene.status === 'error' ? 'dismissed' : scene.status === 'suggested' ? 'pinned' : 'muted',sceneStatusLabel(scene));
    if (!hasVideo) return;
    const incoming = Array.isArray(scene.regions) ? scene.regions : [];
    if (!state.sceneDirty) {
      state.regions = incoming.map(normalizeRegion);
      if (!state.regions.some(region => region.id === state.selectedRegionId)) state.selectedRegionId = state.regions[0] ? state.regions[0].id : null;
      state.drawing = null;
    }
    if (state.frameLoadedFor !== video.id) {
      el.sceneFrame.src = video.frame_url || `/api/videos/${encodeURIComponent(video.id)}/frame`;
      el.sceneFrame.alt = `Representative frame from ${video.name || 'selected video'}`;
      state.frameLoadedFor = video.id;
    }
    const schedule = scene.schedule || null;
    if (!state.sceneDirty) {
      el.scheduleEnable.checked = Boolean(schedule);
      el.scheduleInputs.hidden = !schedule;
      el.scheduleStart.value = schedule && schedule.start || '';
      el.scheduleEnd.value = schedule && schedule.end || '';
      el.scheduleTz.value = schedule && schedule.timezone || video.timezone || '';
    }
    setText(el.scheduleGuidance, video.captured_at ? 'A schedule is optional. Set its time zone explicitly.' : 'Capture time is unknown. No schedule is inferred; add one only if you can provide its time zone.');
    showSceneMessage(scene.error || '', Boolean(scene.error));
    renderPolygons();
    renderRegions();
  }
  function normalizeRegion(region) {
    return {
      id:String(region.id || crypto.randomUUID()),
      label:String(region.label || 'Untitled region'),
      kind:['fence','entrance','restricted','other'].includes(region.kind) ? region.kind : 'other',
      points:Array.isArray(region.points) ? region.points.map(p => [clamp(p[0]),clamp(p[1])]).filter(p => p.length === 2) : []
    };
  }
  function clamp(value) {
    const n = Number(value);
    return Number.isFinite(n) ? Math.max(0,Math.min(1,n)) : 0;
  }
  function renderPolygons() {
    clear(el.sceneSvg);
    clear(el.sceneHandles);
    state.regions.forEach(region => {
      if (region.points.length < 2) return;
      const poly = document.createElementNS('http://www.w3.org/2000/svg','polygon');
      poly.setAttribute('points',region.points.map(p => `${p[0]*1000},${p[1]*562.5}`).join(' '));
      poly.setAttribute('class',`scene-polygon${region.id === state.selectedRegionId ? ' selected' : ''}`);
      poly.addEventListener('click',event => {
        event.stopPropagation();
        state.selectedRegionId = region.id;
        renderPolygons();
        renderRegions();
      });
      el.sceneSvg.append(poly);
      if (region.id === state.selectedRegionId) region.points.forEach((point,index) => {
        const handle = document.createElement('button');
        handle.type='button';
        handle.className='scene-handle';
        handle.style.left=`${point[0]*100}%`;
        handle.style.top=`${point[1]*100}%`;
        handle.setAttribute('aria-label',`Move vertex ${index+1} of ${region.label}`);
        handle.addEventListener('pointerdown',event => dragVertex(event,region.id,index));
        el.sceneHandles.append(handle);
      });
    });
    if (state.drawing && state.drawing.points.length) {
      const line = document.createElementNS('http://www.w3.org/2000/svg','polyline');
      line.setAttribute('points',state.drawing.points.map(p => `${p[0]*1000},${p[1]*562.5}`).join(' '));
      line.setAttribute('class','scene-draft');
      el.sceneSvg.append(line);
    }
    el.redraw.disabled = !state.selectedRegionId;
    el.newRegion.textContent = state.drawing && state.drawing.type === 'new' ? 'Finish drawing' : 'Add region';
    el.redraw.textContent = state.drawing && state.drawing.type === 'redraw' ? 'Finish redraw' : 'Redraw';
  }
  function renderRegions() {
    clear(el.regionList);
    if (!state.regions.length) {
      const p=document.createElement('p');
      p.className='quiet';
      p.textContent='No regions yet. Add one or request an editable suggestion.';
      el.regionList.append(p);
      return;
    }
    state.regions.forEach(region => {
      const row=document.createElement('div');
      row.className='region-item';
      const label=document.createElement('input');
      label.value=region.label;
      label.setAttribute('aria-label','Region label');
      label.addEventListener('input',()=>{
        state.sceneDirty=true;
        region.label=label.value
      });
      label.addEventListener('focus',()=>{
        state.selectedRegionId=region.id;
        renderPolygons();
      });
      const kind=document.createElement('select');
      kind.setAttribute('aria-label','Region kind');
      ['fence','entrance','restricted','other'].forEach(option=>{
        const opt=document.createElement('option');
        opt.value=option;
        opt.textContent=option;
        opt.selected=region.kind===option;
        kind.append(opt)
      });
      kind.addEventListener('change',()=>{
        state.sceneDirty=true;
        region.kind=kind.value
      });
      const remove=document.createElement('button');
      remove.type='button';
      remove.className='icon-button';
      remove.textContent='×';
      remove.setAttribute('aria-label',`Remove ${region.label}`);
      remove.addEventListener('click',()=>{
        state.sceneDirty=true;
        state.regions=state.regions.filter(item=>item.id!==region.id);
        if(state.selectedRegionId===region.id)state.selectedRegionId=state.regions[0]&&state.regions[0].id;
        renderPolygons();
        renderRegions();
      });
      row.addEventListener('click',()=>{
        state.selectedRegionId=region.id;
        renderPolygons();
        renderRegions();
      });
      row.append(label,kind,remove);
      el.regionList.append(row);
    });
  }
  function framePoint(event) {
    const rect = el.sceneSvg.getBoundingClientRect();
    return [clamp((event.clientX - rect.left) / rect.width),clamp((event.clientY - rect.top) / rect.height)];
  }
  function addDrawingPoint(event) {
    if (!state.drawing) return;
    event.preventDefault();
    state.sceneDirty = true;
    state.drawing.points.push(framePoint(event));
    renderPolygons();
  }
  function finishDrawing() {
    if (!state.drawing) return;
    if (state.drawing.points.length < 3) {
      showSceneMessage('A region needs at least three points.',true);
      return;
    }
    const target=state.regions.find(region=>region.id===state.drawing.id);
    if (target) target.points=state.drawing.points;
    state.drawing=null;
    showSceneMessage('Region geometry is ready to approve.',false);
    renderPolygons();
    renderRegions();
  }
  function startDrawing(type) {
    if (state.drawing) {
      finishDrawing();
      return;
    }
    let region;
    if (type==='new') {
      region=normalizeRegion({
        label:`Region ${state.regions.length+1}`,
        kind:'other',
        points:[]
      });
      state.regions.push(region);
      state.selectedRegionId=region.id;
    } else region=state.regions.find(item=>item.id===state.selectedRegionId);
    if (!region) return;
    state.sceneDirty = true;
    state.drawing={
      type,
      id:region.id,
      points:[]
    };
    showSceneMessage('Click the frame to place at least three vertices, then choose Finish drawing.',false);
    renderPolygons();
    renderRegions();
  }
  function dragVertex(event, regionId, pointIndex) {
    event.preventDefault();
    const move = next => {
      const region=state.regions.find(item=>item.id===regionId);
      if(!region)return;
      state.sceneDirty=true;
      region.points[pointIndex]=framePoint(next);
      renderPolygons();
    };
    const end=()=>{
      window.removeEventListener('pointermove',move);
      window.removeEventListener('pointerup',end);
    };
    window.addEventListener('pointermove',move);
    window.addEventListener('pointerup',end);
  }
  function showSceneMessage(text, error) {
    el.suggestionMessage.hidden = !text;
    el.suggestionMessage.className = `inline-message${error ? ' error' : ''}`;
    setText(el.suggestionMessage,text);
  }
  async function saveScene() {
    if (!state.selectedId) return;
    const invalid=state.regions.find(region=>region.points.length<3);
    if(invalid){
      showSceneMessage(`“${invalid.label || 'This region'}” needs at least three vertices.`,true);
      return;
    }
    let schedule=null;
    if(el.scheduleEnable.checked){
      const start=el.scheduleStart.value;
      const end=el.scheduleEnd.value;
      const timezone=el.scheduleTz.value.trim();
      if(!start||!end||!timezone){
        showSceneMessage('A schedule needs a start, end, and time zone.',true);
        return;
      }
      schedule={
        start,
        end,
        timezone
      };
    }
    try{
      el.saveScene.disabled=true;
      await api(`/api/videos/${encodeURIComponent(state.selectedId)}/scene`,{
        method:'PUT',
        headers:{
          'Content-Type':'application/json'
        },
        body:JSON.stringify({
          approved:true,
          regions:state.regions.map(region=>({
            id:region.id,
            label:region.label.trim()||'Untitled region',
            kind:region.kind,
            points:region.points
          })),
          schedule
        })
      });
      state.sceneDirty=false;
      message('Scene context approved.');
      await refreshDetail();
    }catch(err){
      showSceneMessage(apiError(err,'Unable to save scene context.'),true);
    }finally{
      el.saveScene.disabled=false;
    }
  }
  async function suggestScene() {
    if (!state.selectedId) return;
    try {
      el.suggest.disabled=true;
      await api(`/api/videos/${encodeURIComponent(state.selectedId)}/scene/suggest`,{
        method:'POST'
      });
      showSceneMessage('Suggestion queued. Existing human edits remain in place.',false);
      await refreshDetail();
    } catch(err){
      showSceneMessage(apiError(err,'Unable to queue a scene suggestion.'),true);
    }finally{
      el.suggest.disabled=false;
    }
  }
  async function refreshDetail() {
    if (!state.selectedId) return;
    const token=++state.requestId;
    try{
      const detail=await api(`/api/videos/${encodeURIComponent(state.selectedId)}`);
      if(token!==state.requestId||detail.video.id!==state.selectedId)return;
      state.detail=detail;
      renderDetail(detail,true);
      renderVideos();
      startPollingIfNeeded();
    }catch(err){
      message(apiError(err,'Unable to refresh video'),true);
    }
  }
  function stopPolling(){
    if(state.poll){
      clearTimeout(state.poll);
      state.poll=null;
    }
  }
  function startPollingIfNeeded(){
    stopPolling();
    if(!isActiveDetail(state.detail))return;
    state.poll=window.setTimeout(async()=>{
      await refreshDetail();
    },1800);
  }
  function webcamMessage(text) {
    setText(el.webcamStatus,text);
  }
  function releaseWebcam() {
    if(webcam.stream){
      webcam.stream.getTracks().forEach(track=>track.stop());
      webcam.stream=null;
    }
    el.webcamPreview.srcObject=null;
  }
  function clearWebcamRecording() {
    webcam.file=null;
    if(webcam.url){
      URL.revokeObjectURL(webcam.url);
      webcam.url=null;
    }
    el.webcamAnalyze.hidden=true;
  }
  async function openWebcam() {
    const prerequisite=cameraCapturePrerequisite('This device\'s camera');
    if(prerequisite){
      webcamMessage(prerequisite);
      return;
    }
    el.webcamOpen.disabled=true;
    try {
      clearWebcamRecording();
      webcam.stream=await navigator.mediaDevices.getUserMedia({
        video:{
          width:{
            ideal:1280
          },
          height:{
            ideal:720
          },
          frameRate:{
            ideal:15
          }
        },
        audio:false
      });
      el.webcamPreview.hidden=false;
      el.webcamPreview.controls=false;
      el.webcamPreview.muted=true;
      el.webcamPreview.autoplay=true;
      el.webcamPreview.srcObject=webcam.stream;
      await el.webcamPreview.play();
      el.webcamOpen.hidden=true;
      el.webcamClose.hidden=false;
      el.webcamRecord.hidden=false;
      webcamMessage('This device\'s camera is on. Choose Record when ready.');
    } catch(err) {
      releaseWebcam();
      webcamMessage(`This device\'s camera is unavailable: ${apiError(err,'check this browser\'s camera permission and try again.')}`);
    }
    finally {
      el.webcamOpen.disabled=false;
    }
  }
  function closeWebcam(){
    if(webcam.recorder){
      stopWebcamRecording();
      return;
    }
    releaseWebcam();
    el.webcamClose.hidden=true;
    el.webcamRecord.hidden=true;
    el.webcamOpen.hidden=false;
    el.webcamPreview.hidden=true;
    webcamMessage('This device\'s camera is off.');
  }
  function startWebcamRecording() {
    if(!webcam.stream || webcam.recorder)return;
    const mime=['video/webm;codecs=vp8','video/webm','video/mp4'].find(type=>MediaRecorder.isTypeSupported(type));
    if(!mime){
      webcamMessage('This browser does not support a recording format the service accepts.');
      return;
    }
    clearWebcamRecording();
    webcam.chunks=[];
    webcam.startedAt=new Date();
    try {
      webcam.recorder=new MediaRecorder(webcam.stream,{
        mimeType:mime
      });
    }
    catch(err) {
      webcamMessage(`Recording unavailable: ${apiError(err,'try another browser.')}`);
      return;
    }
    webcam.recorder.ondataavailable=event=>{
      if(event.data && event.data.size)webcam.chunks.push(event.data);
    };
    webcam.recorder.onerror=()=>{
      webcamMessage('Recording failed. Please try again.');
      stopWebcamRecording();
    };
    webcam.recorder.onstop=()=>{
      if(webcam.timer){
        clearTimeout(webcam.timer);
        webcam.timer=null;
      }
      const type=webcam.recorder.mimeType || mime;
      const blob=new Blob(webcam.chunks,{
        type
      });
      webcam.recorder=null;
      webcam.chunks=[];
      releaseWebcam();
      el.webcamRecord.hidden=true;
      el.webcamStop.hidden=true;
      el.webcamClose.hidden=true;
      el.webcamOpen.hidden=false;
      if(!blob.size){
        webcamMessage('No video was recorded. Try again.');
        return;
      }
      const ext=type.startsWith('video/mp4')?'mp4':'webm';
      webcam.file=new File([blob],`webcam-${webcam.startedAt.toISOString().replace(/[:.]/g,'-')}.${ext}`,{
        type
      });
      webcam.url=URL.createObjectURL(webcam.file);
      el.webcamPreview.src=webcam.url;
      el.webcamPreview.controls=true;
      el.webcamPreview.muted=false;
      el.webcamPreview.autoplay=false;
      el.webcamPreview.load();
      el.webcamAnalyze.hidden=false;
      webcamMessage(`Recording ready (${Math.max(1,Math.round(blob.size/1024))} KB). Review it, then choose Analyze recording.`);
    };
    try {
      webcam.recorder.start(1000);
    }
    catch(err) {
      webcam.recorder=null;
      webcamMessage(`Recording could not start: ${apiError(err,'try again.')}`);
      return;
    }
    el.webcamRecord.hidden=true;
    el.webcamClose.hidden=true;
    el.webcamStop.hidden=false;
    webcam.timer=setTimeout(stopWebcamRecording,60000);
    webcamMessage('Recording… choose Stop, or recording ends after 60 seconds.');
  }
  function stopWebcamRecording(){
    if(webcam.recorder && webcam.recorder.state!=='inactive')webcam.recorder.stop();
  }
  async function analyzeWebcamRecording(){
    if(!webcam.file)return;
    const form=new FormData();
    form.set('video',webcam.file);
    form.set('captured_at',webcam.startedAt.toISOString());
    const zone=Intl.DateTimeFormat().resolvedOptions().timeZone;
    if(zone)form.set('timezone',zone);
    el.webcamAnalyze.disabled=true;
    el.webcamAnalyze.textContent='Uploading…';
    try {
      const data=await api('/api/videos',{
        method:'POST',
        body:form
      });
      webcamMessage('Webcam clip uploaded. Analysis is queued.');
      message('Webcam clip uploaded and analysis queued.');
      el.webcamPreview.pause();
      el.webcamPreview.removeAttribute('src');
      el.webcamPreview.hidden=true;
      clearWebcamRecording();
      await loadVideos();
      if(data.video&&data.video.id)await selectVideo(data.video.id);
      await loadSystem();
    }
    catch(err){
      webcamMessage(apiError(err,'Unable to upload webcam recording.'));
      message(apiError(err,'Unable to upload webcam recording.'),true);
    }
    finally{
      el.webcamAnalyze.disabled=false;
      el.webcamAnalyze.textContent='Analyze recording';
    }
  }
  function monitorMessage(text) {
    setText(el.cameraMonitorStatus,text);
  }
  function monitorCameraId() {
    try {
      const existing=localStorage.getItem('vesta.camera_id');
      if(/^cam_[A-Za-z0-9_-]{8,64}$/.test(existing || '')) return existing;
      const id=`cam_${crypto.randomUUID().replace(/-/g,'')}`;
      localStorage.setItem('vesta.camera_id',id);
      return id;
    } catch (_) {
      return `cam_${crypto.randomUUID().replace(/-/g,'')}`;
    }
  }
  function pauseMonitor() {
    monitor.paused=true;
    if(monitor.chunkTimer){
      clearTimeout(monitor.chunkTimer);
      monitor.chunkTimer=null;
    }
    if(monitor.recorder && monitor.recorder.state!=='inactive')monitor.recorder.stop();
  }
  function resumeMonitor() {
    if(!monitor.running) return;
    monitor.paused=false;
    if(!monitor.recorder) startMonitorChunk();
  }
  function scheduleMonitorRetry(delay) {
    if(monitor.retryTimer) clearTimeout(monitor.retryTimer);
    monitor.retryTimer=setTimeout(()=>{
      monitor.retryTimer=null;
      drainMonitor();
    },Math.max(1000,delay));
  }
  function queueMonitorBlob(blob) {
    if(!blob || !blob.size) return;
    if(!monitor.running || monitor.stopping) {
      monitor.lost=true;
      return;
    }
    const chunk={
      id:`chunk_${crypto.randomUUID().replace(/-/g,'')}`,
      blob
    };
    if(!monitor.inFlight) {
      monitor.inFlight=chunk;
      drainMonitor();
      return;
    }
    if(!monitor.pending) {
      monitor.pending=chunk;
      pauseMonitor();
      monitorMessage('Capture is paused while one chunk uploads and one chunk waits locally.');
      return;
    }
    monitor.lost=true;
    pauseMonitor();
    monitorMessage('Capture paused: local chunk capacity was reached. Some coverage was not queued.');
  }
  function startMonitorChunk() {
    if(!monitor.running || monitor.paused || monitor.recorder || !monitor.stream) return;
    const mime=['video/webm;codecs=vp8','video/webm','video/mp4'].find(type=>MediaRecorder.isTypeSupported(type));
    if(!mime){
      monitorMessage('Capture failed: this browser has no supported video recording format.');
      stopMonitor('Monitoring stopped after a recording-format failure.');
      return;
    }
    let recorder;
    try {
      recorder=new MediaRecorder(monitor.stream,{
        mimeType:mime
      });
    }
    catch(err) {
      monitorMessage(`Capture failed: ${apiError(err,'the browser could not start recording.')}`);
      stopMonitor('Monitoring stopped after a recorder failure.');
      return;
    }
    monitor.recorder=recorder;
    recorder.ondataavailable=event=>queueMonitorBlob(event.data);
    recorder.onerror=()=>{
      monitorMessage('Capture failed: the browser recorder stopped unexpectedly.');
      stopMonitor('Monitoring stopped after a recorder failure.');
    };
    recorder.onstop=()=>{
      if(monitor.recorder===recorder)monitor.recorder=null;
      if(monitor.chunkTimer){
        clearTimeout(monitor.chunkTimer);
        monitor.chunkTimer=null;
      }
      if(monitor.running && !monitor.paused)startMonitorChunk();
    };
    recorder.start();
    monitor.chunkTimer=setTimeout(()=>{
      if(recorder.state!=='inactive')recorder.stop();
    },CAMERA_CHUNK_MS);
  }
  async function drainMonitor() {
    if(!monitor.running || monitor.uploading) return;
    if(!monitor.inFlight) {
      monitor.inFlight=monitor.pending;
      monitor.pending=null;
    }
    if(!monitor.inFlight) {
      resumeMonitor();
      return;
    }
    monitor.uploading=true;
    monitor.controller=new AbortController();
    const type=monitor.inFlight.blob.type || 'video/webm';
    const ext=type.startsWith('video/mp4') ? 'mp4' : 'webm';
    const form=new FormData();
    form.set('video',new File([monitor.inFlight.blob],`camera-chunk.${ext}`,{
      type
    }));
    form.set('capture_session_id',monitor.sessionId);
    form.set('chunk_id',monitor.inFlight.id);
    try {
      const data=await api(`/api/cameras/${encodeURIComponent(monitor.cameraId)}/chunks`,{
        method:'POST',
        body:form,
        signal:monitor.controller.signal
      });
      monitor.inFlight=null;
      const health=data.camera || {};
      monitorMessage(health.last_error ? `Chunk queued for review. Last camera analysis error: ${health.last_error}` : `Chunk queued for review. ${health.last_received_at ? 'Server receipt recorded.' : ''}`);
      await loadVideos();
      resumeMonitor();
      drainMonitor();
    } catch(err) {
      if(!monitor.running || err.name==='AbortError') return;
      pauseMonitor();
      if(err.status===429) {
        const wait=Math.max(1,err.retryAfter || 10);
        monitorMessage(`Backpressure: queue is full. Capture is paused; this chunk will retry in ${wait} seconds.`);
        scheduleMonitorRetry(wait*1000);
      }
      else if(!err.status) {
        monitorMessage('Disconnected: this chunk is retained locally and capture is paused while the service is retried.');
        scheduleMonitorRetry(5000);
      }
      else monitorMessage(`Capture failed: ${apiError(err,'the chunk was not accepted')}. The chunk remains local; stop monitoring ends it.`);
    } finally {
      monitor.uploading=false;
      monitor.controller=null;
    }
  }
  async function startMonitor() {
    if(monitor.running) return;
    const prerequisite=cameraCapturePrerequisite('Monitoring this device\'s camera');
    if(prerequisite){
      monitorMessage(prerequisite);
      return;
    }
    const mime=['video/webm;codecs=vp8','video/webm','video/mp4'].find(type=>MediaRecorder.isTypeSupported(type));
    if(!mime){
      monitorMessage('Capture failed: this browser has no supported video recording format.');
      return;
    }
    el.cameraMonitorStart.disabled=true;
    try {
      monitor.stream=await navigator.mediaDevices.getUserMedia({
        video:{
          width:{
            ideal:1280
          },
          height:{
            ideal:720
          },
          frameRate:{
            ideal:15
          }
        },
        audio:false
      });
      monitor.cameraId=monitorCameraId();
      monitor.sessionId=`sess_${crypto.randomUUID().replace(/-/g,'')}`;
      monitor.stopping=false;
      monitor.lost=false;
      monitor.running=true;
      monitor.paused=false;
      el.cameraMonitorPreview.hidden=false;
      el.cameraMonitorPreview.srcObject=monitor.stream;
      await el.cameraMonitorPreview.play();
      startMonitorChunk();
      el.cameraMonitorStart.hidden=true;
      el.cameraMonitorStop.hidden=false;
      monitorMessage('Monitoring is on for this device. Video-only chunks are closed and sent about every 10 seconds; short rollover gaps can occur. Choose Stop to turn this device\'s camera off.');
    } catch(err) {
      releaseMonitor();
      monitor.running=false;
      monitorMessage(`Capture failed for this device\'s camera: ${apiError(err,'check this browser\'s camera permission and try again.')}`);
    }
    finally {
      el.cameraMonitorStart.disabled=false;
    }
  }
  function releaseMonitor() {
    if(monitor.stream){
      monitor.stream.getTracks().forEach(track=>track.stop());
      monitor.stream=null;
    }
    el.cameraMonitorPreview.srcObject=null;
  }
  function stopMonitor(reason='Monitoring stopped. This device\'s camera is off.') {
    const unfinished=Boolean(monitor.inFlight || monitor.pending);
    monitor.running=false;
    monitor.stopping=true;
    if(monitor.retryTimer){
      clearTimeout(monitor.retryTimer);
      monitor.retryTimer=null;
    }
    if(monitor.chunkTimer){
      clearTimeout(monitor.chunkTimer);
      monitor.chunkTimer=null;
    }
    if(monitor.controller)monitor.controller.abort();
    if(monitor.recorder && monitor.recorder.state!=='inactive')monitor.recorder.stop();
    releaseMonitor();
    monitor.inFlight=null;
    monitor.pending=null;
    monitor.uploading=false;
    monitor.paused=false;
    el.cameraMonitorPreview.hidden=true;
    el.cameraMonitorStop.hidden=true;
    el.cameraMonitorStart.hidden=false;
    monitorMessage(unfinished || monitor.lost ? `${reason} An unfinished chunk was not queued.` : reason);
  }
  async function upload(event) {
    event.preventDefault();
    const file=el.videoFile.files[0];
    if(!file){
      message('Choose a video before uploading.',true);
      return;
    }
    const form=new FormData(el.uploadForm);
    const capturedAt=q('#captured-at').value.trim();
    const tz=q('#timezone').value.trim();
    if(capturedAt && !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.test(capturedAt)){
      message('Capture time must be ISO 8601 with an offset, for example 2026-09-15T19:00:00-07:00.',true);
      return;
    }
    if(!capturedAt) form.delete('captured_at');
    else form.set('captured_at',capturedAt);
    if(!tz) form.delete('timezone');
    el.uploadSubmit.disabled=true;
    el.uploadSubmit.textContent='Uploading…';
    try{
      const data=await api('/api/videos',{
        method:'POST',
        headers:{},
        body:form
      });
      message('Video uploaded and analysis queued.');
      el.uploadForm.reset();
      await loadVideos();
      const id=data.video&&data.video.id;
      if(id)await selectVideo(id);
      await loadSystem();
    }catch(err){
      message(apiError(err,'Unable to upload video'),true);
    }finally{
      el.uploadSubmit.disabled=false;
      el.uploadSubmit.textContent='Upload and analyze';
    }
  }
  async function cancelAnalysis(){
    if(!state.selectedId)return;
    if(!confirm('Cancel this analysis job? Work in progress will be discarded.'))return;
    try{
      el.cancel.disabled=true;
      await api(`/api/videos/${encodeURIComponent(state.selectedId)}/cancel`,{
        method:'POST'
      });
      message('Analysis cancellation requested.');
      await refreshDetail();
      await loadVideos();
    }catch(err){
      message(apiError(err,'Unable to cancel analysis'),true);
    }finally{
      el.cancel.disabled=false;
    }
  }
  async function reanalyze(){
    if(!state.selectedId)return;
    if(!confirm('Reanalyze this video? This queues a new compute-heavy run and may replace the current candidate events.'))return;
    try{
      el.reanalyze.disabled=true;
      await api(`/api/videos/${encodeURIComponent(state.selectedId)}/analyze`,{
        method:'POST'
      });
      message('Reanalysis queued.');
      await refreshDetail();
      await loadVideos();
    }catch(err){
      message(apiError(err,'Unable to queue reanalysis'),true);
    }finally{
      el.reanalyze.disabled=false;
    }
  }
  const dashboard = {
    cameras:[],
    selectedId:null,
    detail:null,
    proposedRevision:null,
    drawPoints:[],
    activeTestSession:null,
    poll:null,
    polling:false
  };
  const MONITOR_POLL_MS = 1000;
  function dashboardNode(selector) {
    return q(selector);
  }
  function collectorLabel(collector) {
    return ({
      running:'Collecting',
      connecting:'Connecting',
      reconnecting:'Reconnecting',
      queued:'Start requested',
      stopped:'Stopped',
      paused:'Paused',
      disconnected:'Disconnected',
      failed:'Failed',
      error:'Error',
      unavailable:'Unavailable'
    })[collector && collector.state] || 'Unavailable';
  }
  function viewLabel(camera, collector) {
    if (!camera) return 'Unknown';
    if (collector && collector.state === 'unavailable') return 'Unavailable';
    if (!camera.active_revision_id) return 'No approved view';
    if (collector && collector.state === 'paused') return 'Paused';
    return 'Approved';
  }
  function setWorkspace(name) {
    document.querySelectorAll('[data-workspace]').forEach(panel => {
      panel.hidden = panel.dataset.workspace !== name;
    });
    document.querySelectorAll('[data-view]').forEach(tab => {
      const on = tab.dataset.view === name;
      tab.setAttribute('aria-selected',String(on));
      tab.tabIndex = on ? 0 : -1;
    });
    // --- workspace deep link ---
    try { const u = new URL(location.href); u.searchParams.set('workspace', name); history.replaceState(null, '', u); } catch (e) { /* ignore */ }
    if (name === 'review' && state.detail) renderEvents(Array.isArray(state.detail.events)?state.detail.events:[]);
    if (name === 'monitor' || name === 'setup') loadCameras();
  }
  function setDashboardText(selector, value) {
    const node=dashboardNode(selector);
    if(!node)return;
    if('value' in node && /^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName))node.value=value || '';
    else node.textContent=value;
  }
  function renderCameraSelect() {
    const select=dashboardNode('#camera-select');
    if(!select)return;
    const prior=dashboard.selectedId || select.value;
    clear(select);
    const blank=document.createElement('option');
    blank.value='';
    blank.textContent='No camera selected';
    select.append(blank);
    dashboard.cameras.forEach(item=>{
      const camera=item.camera || item;
      const option=document.createElement('option');
      option.value=camera.id;
      option.textContent=camera.name || camera.id;
      select.append(option);
    });
    if(dashboard.cameras.some(item=>(item.camera||item).id===prior)){
      select.value=prior;
      dashboard.selectedId=prior;
    }
    renderFenceSetupLink();
  }
  function renderFenceSetupLink() {
    const link=dashboardNode('#fence-setup-link');
    if(!link)return;
    const id=dashboard.selectedId;
    link.hidden=!id;
    link.href=id?'/cameras/'+encodeURIComponent(id)+'/fences/setup':'#';
  }
  function finitePoint(value) {
    const number=Number(value);
    return Number.isFinite(number)&&number>=0&&number<=1?number:null;
  }
  function newLine(line={}) {
    return {
      id:line.id||'',
      label:line.label||'',
      start:Array.isArray(line.start)?line.start:[0,0],
      end:Array.isArray(line.end)?line.end:[1,1],
      direction:line.direction||'either',
      enabled:line.enabled!==false
    };
  }
  function renderLines(lines) {
    const list=dashboardNode('#line-list');
    if(!list)return;
    clear(list);
    const clean=(lines||[]).map(newLine);
    dashboard.detail=dashboard.detail||{};
    dashboard.detail.camera=dashboard.detail.camera||{};
    dashboard.detail.camera.lines=clean;
    if(!clean.length){
      const p=document.createElement('p');
      p.className='empty-results';
      p.textContent='No crossing lines are configured.';
      list.append(p);
      return;
    }
    clean.forEach((line,index)=>{
      const row=document.createElement('fieldset');
      row.className='line-editor';
      row.dataset.index=String(index);
      row.dataset.lineId=line.id;
      const legend=document.createElement('legend');
      legend.className='line-editor-head';
      const title=document.createElement('span');
      title.textContent=`Line ${index+1}`;
      const remove=makeButton('Remove','danger ghost',()=>{
        clean.splice(index,1);
        renderLines(clean);
      });
      legend.append(title,remove);
      row.append(legend);
      const grid=document.createElement('div');
      grid.className='line-editor-grid';
      const field=(label,value,key)=>{
        const wrap=document.createElement('label');
        wrap.textContent=label;
        const input=document.createElement('input');
        input.value=value;
        input.dataset.key=key;
        wrap.append(input);
        return wrap;
      };
      grid.append(field('Label',line.label,'label'));
      const direction=document.createElement('label');
      direction.textContent='Direction';
      const select=document.createElement('select');
      select.dataset.key='direction';
      [['either','Either direction'],['a_to_b','A to B'],['b_to_a','B to A']].forEach(([value,text])=>{
        const opt=document.createElement('option');
        opt.value=value;
        opt.textContent=text;
        opt.selected=line.direction===value;
        select.append(opt);
      });
      direction.append(select);
      grid.append(direction);
      const endpoints=document.createElement('div');
      endpoints.className='line-endpoints';
      [['A x',line.start[0],'start-x'],['A y',line.start[1],'start-y'],['B x',line.end[0],'end-x'],['B y',line.end[1],'end-y']].forEach(([label,value,key])=>endpoints.append(field(label,value,key)));
      grid.append(endpoints);
      const enabled=document.createElement('label');
      enabled.textContent='Enabled';
      const check=document.createElement('input');
      check.type='checkbox';
      check.checked=line.enabled;
      check.dataset.key='enabled';
      enabled.append(check);
      grid.append(enabled);
      row.append(grid);
      list.append(row);
    });
  }
  function linesFromEditor() {
    return [...document.querySelectorAll('.line-editor')].map(row=>{
      const get=key=>row.querySelector(`[data-key="${key}"]`);
      const start=[finitePoint(get('start-x').value),finitePoint(get('start-y').value)],
      end=[finitePoint(get('end-x').value),finitePoint(get('end-y').value)];
      if(!get('label').value.trim()||start.includes(null)||end.includes(null)||start[0]===end[0]&&start[1]===end[1])throw new Error('Each line needs a label and two different endpoints between 0 and 1.');
      return {
        ...(row.dataset.lineId?{
          id:row.dataset.lineId
        }:{}),
        label:get('label').value.trim(),
        start,
        end,
        direction:get('direction').value,
        enabled:get('enabled').checked
      };
    });
  }
  function stopMonitorPolling(){
    if(dashboard.poll!==null){
      window.clearTimeout(dashboard.poll);
      dashboard.poll=null;
    }
  }
  function scheduleMonitorPolling(){
    if(!monitorVisible()||!dashboard.selectedId||dashboard.poll!==null||dashboard.polling)return;
    dashboard.poll=window.setTimeout(async()=>{
      dashboard.poll=null;
      if(!monitorVisible()||!dashboard.selectedId||dashboard.polling)return;
      dashboard.polling=true;
      try{
        await loadCameraDetail(dashboard.selectedId);
      }finally{
        dashboard.polling=false;
        scheduleMonitorPolling();
      }
    },MONITOR_POLL_MS);
  }
  el.source.addEventListener('error',()=>{
    if(el.source.dataset.videoId===String(state.selectedId)){
      state.media.error=true;
      el.unavailable.hidden=false;
      setText(el.unavailableDetail,'Source playback is preparing. It will retry when normalized media is ready.');
    }
  });
  el.source.addEventListener('loadeddata',()=>{
    if(el.source.dataset.videoId===String(state.selectedId)){
      state.media.error=false;
      el.unavailable.hidden=true;
    }
  });
  el.uploadForm.addEventListener('submit',upload);
  el.webcamOpen.addEventListener('click',openWebcam);
  el.webcamClose.addEventListener('click',closeWebcam);
  el.webcamRecord.addEventListener('click',startWebcamRecording);
  el.webcamStop.addEventListener('click',stopWebcamRecording);
  el.webcamAnalyze.addEventListener('click',analyzeWebcamRecording);
  el.cameraMonitorStart.addEventListener('click',startMonitor);
  el.cameraMonitorStop.addEventListener('click',()=>stopMonitor());
  window.addEventListener('beforeunload',()=>{
    stopMonitorPolling();
    stopMonitor('Monitoring stopped because this page is closing.');
    releaseWebcam();
    clearWebcamRecording();
  });
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden)stopMonitorPolling();
    else scheduleMonitorPolling();
  });
  el.cancel.addEventListener('click',cancelAnalysis);
  el.reanalyze.addEventListener('click',reanalyze);
  el.suggest.addEventListener('click',suggestScene);
  el.newRegion.addEventListener('click',()=>startDrawing('new'));
  el.redraw.addEventListener('click',()=>startDrawing('redraw'));
  el.sceneSvg.addEventListener('click',addDrawingPoint);
  el.sceneSvg.addEventListener('dblclick',event=>{
    if(state.drawing){
      event.preventDefault();
      finishDrawing();
    }
  });
  el.scheduleEnable.addEventListener('change',()=>{
    state.sceneDirty=true;
    el.scheduleInputs.hidden=!el.scheduleEnable.checked;
  });
  el.scheduleStart.addEventListener('input',()=>state.sceneDirty=true);
  el.scheduleEnd.addEventListener('input',()=>state.sceneDirty=true);
  el.scheduleTz.addEventListener('input',()=>state.sceneDirty=true);
  el.saveScene.addEventListener('click',saveScene);
  window.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&state.drawing){
      state.drawing=null;
      showSceneMessage('Drawing cancelled.',false);
      renderPolygons();
    }
  });

  function monitorVisible(){
    const panel=dashboardNode('#monitor-panel');
    return Boolean(panel&&!panel.hidden&&!document.hidden);
  }
  function dashboardDate(value){
    if(value==null)return null;
    if(typeof value==='number'&&Number.isFinite(value))return new Date(value*1000);
    const date=new Date(value);
    return Number.isNaN(date.valueOf())?null:date;
  }
  function utcSeconds(value){
    const date=dashboardDate(value);
    return date?date.toLocaleString([],{
      dateStyle:'medium',
      timeStyle:'medium',
      timeZone:'UTC'
    })+' UTC':'Unknown';
  }
  function replaySource(camera,collector){
    return collector&&collector.source_kind||camera&&camera.source_kind||camera&&camera.source&&camera.source.kind||'rtsp';
  }
  function replayLabel(camera,collector){
    return replaySource(camera,collector)==='replay'?'REPLAY — registered clip':'RTSP stream';
  }
  function setReplayMetrics(collector){
    const metrics=collector&&collector.metrics||{},
    visible=replaySource(null,collector)==='replay',
    panel=dashboardNode('#replay-metrics'),
    number=value=>value!==null&&value!==undefined&&Number.isFinite(Number(value));
    if(panel)panel.hidden=!visible;
    if(!visible)return;
    const value=(key,fallback='Unknown')=>number(metrics[key])?String(metrics[key]):fallback;
    setDashboardText('#replay-media-time',number(metrics.media_timestamp_s)?formatSeconds(metrics.media_timestamp_s):'Unknown');
    setDashboardText('#replay-frame-counts',value('frames_read')+' / '+value('frames_dropped'));
    setDashboardText('#replay-evidence-counts',value('evidence_dropped')+' / '+(metrics.partial_evidence===true?'partial':metrics.partial_evidence===false?'complete':'unknown'));
  }
  function renderMonitor(detail){
    const camera=detail&&detail.camera,
    collector=detail&&detail.collector||camera&&camera.collector||{},
    preview=camera&&camera.preview,
    desired=detail&&detail.desired_state||camera&&camera.desired_state,
    replay=replaySource(camera,collector)==='replay',
    eof=replay&&collector.state==='stopped'&&(collector.metrics&&collector.metrics.eof===true||collector.reason==='replay reached end of file'||collector.reason==='replay_eof'),
    label=eof?'Replay completed':collectorLabel(collector);
    setDashboardText('#monitor-camera-name',camera?(camera.name||camera.id):'No camera selected');
    setBadge(dashboardNode('#collector-state'),eof?'confirmed':collector.state||'muted',label);
    setDashboardText('#collector-health',label);
    setDashboardText('#collector-session',collector.session_id||'Unknown');
    setDashboardText('#monitor-source-kind',camera?replayLabel(camera,collector):'Unknown');
    setDashboardText('#monitor-source-note',replay?'REPLAY uses a registered evidence clip. End of file is completed, not disconnected.':'Collection runs where the configured RTSP source is reachable. Browser controls do not open a remote webcam.');
    let reason=collector.reason||collector.last_error||'No collector reason is available.';
    if(desired&&desired!==collector.state&&collector.state!=='unavailable')reason+=' Requested state: '+desired+'.';
    setDashboardText('#collector-reason',reason);
    const last=dashboardDate(collector.last_frame_at);
    setDashboardText('#monitor-last-frame',last?utcSeconds(collector.last_frame_at):'Unknown');
    setDashboardText('#monitor-view-validity',viewLabel(camera,collector));
    setReplayMetrics(collector);
    const image=dashboardNode('#monitor-frame'),
    empty=dashboardNode('#monitor-frame-empty');
    if(preview&&preview.frame_url){
      image.src=preview.frame_url;
      image.hidden=false;
      empty.hidden=true;
    }else{
      image.hidden=true;
      empty.hidden=false;
      empty.textContent=camera?'No preview frame is available.':'Camera state is not available.';
    }
    liveUpdate(camera,collector);
    dashboardNode('#collector-start').disabled=!(camera&&camera.calibration_state==='calibrated'&&camera.active_revision_id&&collector.state!=='running');
    dashboardNode('#collector-stop').disabled=!(['running','connecting','reconnecting','paused'].includes(collector.state)||desired==='running'||desired==='setup');
  }
  function renderSetup(detail){
    const camera=detail&&detail.camera,
    collector=detail&&detail.collector||camera&&camera.collector,
    preview=camera&&camera.preview,
    replay=replaySource(camera,collector)==='replay';
    setDashboardText('#camera-id',camera&&camera.id||'');
    setDashboardText('#camera-name',camera&&camera.name||'');
    const kind=dashboardNode('#camera-source-kind');
    if(kind)kind.value=replay?'replay':'rtsp';
    toggleReplayAssetField();
    const asset=dashboardNode('#replay-asset-id');
    if(asset&&camera&&camera.replay_asset_id)asset.value=camera.replay_asset_id;
    setDashboardText('#camera-setup-status',camera?(replay?'REPLAY source uses a registered clip. ':'RTSP source is '+(camera.rtsp_configured?'configured. ':'not configured. '))+viewLabel(camera,collector)+'.':'Camera configuration is not available.');
    ['#camera-setup-capture','#lines-save','#line-add','#line-draw'].forEach(id=>dashboardNode(id).disabled=!camera);
    dashboardNode('#reference-propose').disabled=!(camera&&preview);
    dashboardNode('#reference-register').disabled=!(camera&&preview&&camera.active_revision_id);
    dashboard.proposedRevision=(camera&&camera.revisions||[]).find(revision=>revision.status==='proposed')||null;
    dashboardNode('#reference-approve').disabled=!dashboard.proposedRevision;
    const image=dashboardNode('#setup-reference-frame'),
    empty=dashboardNode('#setup-reference-empty');
    if(preview&&preview.frame_url){
      image.src=preview.frame_url;
      image.hidden=false;
      empty.hidden=true;
    }else{
      image.hidden=true;
      empty.hidden=false;
    }
    const registration=camera&&camera.registration;
    setDashboardText('#reference-status',registration?'Registration '+(registration.state||'requested')+(registration.summary?': '+registration.summary:'')+'. It still requires explicit approval.':dashboard.proposedRevision?'A reference view is proposed and awaits explicit approval.':camera&&camera.active_revision_id?'The active reference view is approved.':'No reference view is approved.');
    renderLines(camera&&camera.lines);
    renderLineDrawing();
  }
  function renderLineDrawing(){
    const svg=dashboardNode('#line-drawer-svg'),
    image=dashboardNode('#setup-reference-frame'),
    width=image.naturalWidth||1000,
    height=image.naturalHeight||562.5,
    lines=dashboard.detail&&dashboard.detail.camera&&dashboard.detail.camera.lines||[];
    svg.setAttribute('viewBox','0 0 '+width+' '+height);
    svg.setAttribute('preserveAspectRatio','xMidYMid meet');
    clear(svg);
    const line=(item,style)=>{
      const node=document.createElementNS('http://www.w3.org/2000/svg','line');
      node.setAttribute('x1',item.start[0]*width);
      node.setAttribute('y1',item.start[1]*height);
      node.setAttribute('x2',item.end[0]*width);
      node.setAttribute('y2',item.end[1]*height);
      node.setAttribute('class',style);
      svg.append(node);
    };
    lines.forEach(item=>line(item,'line-drawer-line existing'));
    dashboard.drawPoints.forEach(point=>{
      const node=document.createElementNS('http://www.w3.org/2000/svg','circle');
      node.setAttribute('cx',point[0]*width);
      node.setAttribute('cy',point[1]*height);
      node.setAttribute('r',Math.max(width,height)*.012);
      node.setAttribute('class','line-drawer-point');
      svg.append(node);
    });
  }
  async function loadCameraDetail(id){
    if(!id){
      dashboard.detail=null;
      renderMonitor(null);
      renderSetup(null);
      stopMonitorPolling();
      return;
    }
    try{
      const detail=await api(`/api/cameras/${encodeURIComponent(id)}`);
      if(id!==dashboard.selectedId)return;
      dashboard.detail=detail;
      renderMonitor(detail);
      renderSetup(detail);
      if(monitorVisible())await loadMonitorEvents();
    }catch(err){
      dashboard.detail=null;
      renderMonitor(null);
      renderSetup(null);
      setDashboardText('#camera-setup-status','Camera status unavailable: '+apiError(err,'retry later'));
    }finally{
      scheduleMonitorPolling();
    }
  }
  function toggleReplayAssetField(){
    const replay=dashboardNode('#camera-source-kind')&&dashboardNode('#camera-source-kind').value==='replay',
    field=dashboardNode('#replay-asset-field');
    if(field)field.hidden=!replay;
  }
  function renderReplayAssets(assets){
    const select=dashboardNode('#replay-asset-id'),
    prior=select&&select.value;
    if(!select)return;
    clear(select);
    const blank=document.createElement('option');
    blank.value='';
    blank.textContent=assets.length?'Choose a registered clip':'No registered clips are available';
    select.append(blank);
    assets.forEach(asset=>{
      const option=document.createElement('option');
      option.value=asset.id;
      const details=[Number.isFinite(Number(asset.duration_s))?formatSeconds(asset.duration_s):null,Number.isFinite(Number(asset.fps))?String(asset.fps)+' fps':null].filter(Boolean).join(' · ');
      option.textContent=(asset.name||asset.id)+(details?' · '+details:'');
      select.append(option);
    });
    if(assets.some(asset=>asset.id===prior))select.value=prior;
  }
  async function loadReplayAssets(){
    try{
      const data=await api('/api/replay-assets');
      renderReplayAssets(Array.isArray(data.assets)?data.assets:[]);
      setDashboardText('#replay-asset-note','Replay accepts only a registered clip; this browser never sends a file path or URL.');
    }catch(err){
      renderReplayAssets([]);
      setDashboardText('#replay-asset-note','Registered clips are unavailable: '+apiError(err,'retry later'));
    }
  }
  async function saveCameraSource(){
    const id=dashboardNode('#camera-id').value.trim(),
    name=dashboardNode('#camera-name').value.trim(),
    source_kind=dashboardNode('#camera-source-kind').value,
    replay_asset_id=dashboardNode('#replay-asset-id').value;
    if(!id){
      message('Enter a camera ID before saving its source.',true);
      return;
    }
    if(source_kind==='replay'&&!replay_asset_id){
      message('Choose a registered replay clip before saving.',true);
      return;
    }
    const button=dashboardNode('#camera-source-save');
    button.disabled=true;
    try{
      await api('/api/cameras/'+encodeURIComponent(id),{
        method:'PUT',
        headers:{
          'Content-Type':'application/json'
        },
        body:JSON.stringify({
          ...(name?{
            name
          }:{}),
          source_kind,
          ...(source_kind==='replay'?{
            replay_asset_id
          }: {
            replay_asset_id:null
          })
        })
      });
      dashboard.selectedId=id;
      message(source_kind==='replay'?'Replay source saved. Capture and approve a new reference view before starting.':'RTSP source saved.');
      await loadCameras();
    }catch(err){
      message(apiError(err,'Unable to save camera source'),true);
    }finally{
      button.disabled=false;
    }
  }
  async function loadCameras(){
    try{
      const data=await api('/api/cameras');
      dashboard.cameras=Array.isArray(data.cameras)?data.cameras:[];
      renderCameraSelect();
      const ids=dashboard.cameras.map(item=>(item.camera||item).id);
      const linkedCamera=new URLSearchParams(location.search).get('camera');
      if(!dashboard.selectedId&&linkedCamera&&ids.includes(linkedCamera))dashboard.selectedId=linkedCamera;
      if(!dashboard.selectedId&&ids.length)dashboard.selectedId=ids[0];
      if(dashboard.selectedId&&!ids.includes(dashboard.selectedId))dashboard.selectedId=null;
      await loadCameraDetail(dashboard.selectedId);
    }catch(err){
      dashboard.cameras=[];
      renderCameraSelect();
      renderMonitor(null);
      renderSetup(null);
      setDashboardText('#camera-setup-status','Camera list unavailable: '+apiError(err,'retry later'));
    }
  }
  async function cameraAction(path,body){
    if(!dashboard.selectedId)return;
    try{
      await api('/api/cameras/'+encodeURIComponent(dashboard.selectedId)+path,{
        method:'POST',
        headers:body?{
          'Content-Type':'application/json'
        }:undefined,
        body:body?JSON.stringify(body):undefined
      });
      await loadCameraDetail(dashboard.selectedId);
    }catch(err){
      message(apiError(err,'Camera action could not be completed'),true);
    }
  }
  function acknowledgeMonitorEvent(event,card){
    const provenance=event&&event.boundary_provenance||{},
    cameraId=provenance.camera_id||event&&event.camera_id,
    evidenceUrl=event&&event.clip_url;
    if(!cameraId||!event||!event.id||!evidenceUrl||provenance.evidence_partial||state.renderAcknowledged.has(event.id)||state.renderAcknowledging.has(event.id)||!monitorVisible())return;
    const currentCard=()=>[...document.querySelectorAll('#monitor-events [data-event-id]')].find(node=>node.dataset.eventId===event.id)||null;
    const viewportVisible=node=>{
      if(!node||!node.isConnected)return false;
      const box=node.getBoundingClientRect(),
      width=Math.max(0,Math.min(box.right,window.innerWidth)-Math.max(box.left,0)),
      height=Math.max(0,Math.min(box.bottom,window.innerHeight)-Math.max(box.top,0));
      return box.width>0&&box.height>0&&(width*height)/(box.width*box.height)>=.25;
    };
    const ready=()=>currentCard()===card&&document.visibilityState==='visible'&&navigator.onLine!==false&&monitorVisible()&&viewportVisible(card);
    requestAnimationFrame(()=>{
      if(!card||!ready())return;
      const observer=new IntersectionObserver(rows=>{
        if(!rows.some(row=>row.isIntersecting&&row.intersectionRatio>=.25)||!ready())return;
        observer.disconnect();
        state.renderAcknowledging.add(event.id);
        const evidence=document.createElement('video');
        let timeout;
        const cleanup=()=>{
          window.clearTimeout(timeout);
          evidence.removeAttribute('src');
          evidence.load();
          state.renderAcknowledging.delete(event.id);
        };
        const send=async()=>{
          if(!ready()||state.renderAcknowledged.has(event.id)){
            cleanup();
            return;
          }
          try{
            await api('/api/cameras/'+encodeURIComponent(cameraId)+'/events/'+encodeURIComponent(event.id)+'/rendered',{
              method:'POST'
            });
            state.renderAcknowledged.add(event.id);
          }catch(_){}finally{
            cleanup();
          }
        };
        evidence.preload='auto';
        evidence.muted=true;
        evidence.addEventListener('canplay',send,{
          once:true
        });
        evidence.addEventListener('error',cleanup,{
          once:true
        });
        timeout=window.setTimeout(cleanup,10000);
        evidence.src=evidenceUrl;
        evidence.load();
      },{
        threshold:.25
      });
      observer.observe(card);
    });
  }
  async function loadMonitorEvents(){
    const target=dashboardNode('#monitor-events'),
    cameraId=dashboard.selectedId;
    if(!cameraId)return;
    try{
      const data=await api('/api/cameras/'+encodeURIComponent(cameraId)+'/events');
      if(cameraId!==dashboard.selectedId)return;
      const events=Array.isArray(data.events)?data.events:[],
      shown=events.slice(0,3),
      fingerprint=shown.map(event=>{
        const provenance=event.boundary_provenance||{};
        return [event.id,event.camera_id,event.action,event.clip_url,provenance.source_observed_at_s,provenance.direction,provenance.evidence_partial,provenance.dashboard_render_ack_received_at_s,event.enrichment_status].join('|');
      }).join('~');
      if(target.dataset.eventsFingerprint===fingerprint){
        shown.forEach(event=>acknowledgeMonitorEvent(event,target.querySelector('[data-event-id=\"'+CSS.escape(event.id)+'\"]')));
        return;
      }
      target.dataset.eventsFingerprint=fingerprint;
      clear(target);
      if(!shown.length){
        const empty=document.createElement('p');
        empty.className='event-empty';
        empty.textContent='No candidate events are available.';
        target.append(empty);
        return;
      }
      shown.forEach(event=>{
        const card=document.createElement('article');
        card.className='event-card';
        card.dataset.eventId=event.id;
        const heading=document.createElement('h3');
        heading.className='event-title';
        heading.textContent=event.action||'Boundary candidate';
        const copy=document.createElement('p');
        copy.className='event-description';
        const provenance=event.boundary_provenance||{},
        replay=provenance.source_kind==='replay';
        copy.textContent=(replay?'REPLAY — recorded clip · Played back ':'')+utcSeconds(provenance.source_observed_at_s)+' · '+(provenance.direction||'Direction unknown');
        card.append(heading,copy,makeButton('View evidence','secondary',async()=>{
          setWorkspace('review');
          if(event.video_id)await selectVideo(event.video_id);
        }));
        appendAiDescription(card,event);
        target.append(card);
        acknowledgeMonitorEvent(event,card);
      });
    }catch(err){
      if(cameraId===dashboard.selectedId){
        delete target.dataset.eventsFingerprint;
        target.textContent='Candidates unavailable: '+apiError(err,'retry later');
      }
    }
  }
  function referencePoint(event){
    const drawer=dashboardNode('#line-drawer'),
    image=dashboardNode('#setup-reference-frame'),
    box=drawer.getBoundingClientRect(),
    width=image.naturalWidth,
    height=image.naturalHeight;
    if(!width||!height)return null;
    const scale=Math.min(box.width/width,box.height/height),
    left=box.left+(box.width-width*scale)/2,
    top=box.top+(box.height-height*scale)/2,
    x=(event.clientX-left)/(width*scale),
    y=(event.clientY-top)/(height*scale);
    return x<0||x>1||y<0||y>1?null:[x,y];
  }
  function syncLineDrawing(){
    const lines=[...document.querySelectorAll('.line-editor')].map(row=>{
      const get=key=>row.querySelector('[data-key=\"'+key+'\"]');
      return {
        ...newLine({
          id:row.dataset.lineId,
          label:get('label').value,
          direction:get('direction').value,
          enabled:get('enabled').checked
        }),
        start:[finitePoint(get('start-x').value),finitePoint(get('start-y').value)],
        end:[finitePoint(get('end-x').value),finitePoint(get('end-y').value)]
      };
    });
    if(lines.every(line=>!line.start.includes(null)&&!line.end.includes(null))){
      dashboard.detail.camera.lines=lines;
      renderLineDrawing();
    }
  }
  function testPath(suffix=''){
    return dashboard.selectedId&&dashboard.activeTestSession?'/api/cameras/'+encodeURIComponent(dashboard.selectedId)+'/test-sessions/'+encodeURIComponent(dashboard.activeTestSession.id)+suffix:'';
  }
  function testNumber(selector){
    const raw=dashboardNode(selector).value.trim(),
    value=Number(raw);
    if(!raw||!Number.isFinite(value)||value<0)throw new Error('Enter a non-negative finite time.');
    return value;
  }
  function qualificationLabel(status){
    return ({
      not_evaluated:'Not evaluated',
      running:'Running',
      incomplete:'Incomplete',
      failed:'Failed',
      passed:'Passed public benchmark',
      stale:'Stale'
    })[status]||'Incomplete';
  }
  function qualificationBadge(status){
    return ({
      passed:'confirmed',
      failed:'dismissed',
      incomplete:'dismissed',
      stale:'dismissed',
      running:'pinned'
    })[status]||'muted';
  }
  function qualificationNumber(value,fallback='Unknown'){
    return Number.isFinite(Number(value))?String(value):fallback;
  }
  function qualificationPercent(value){
    return Number.isFinite(Number(value))?(Number(value)*100).toFixed(1)+'%':'Unknown';
  }
  function renderQualification(report){
    const status=report&&report.status||'incomplete',
    global=report&&report.global||{},
    views=Array.isArray(report&&report.views)?report.views:[],
    binding=report&&report.binding||{},
    hasMetrics=Number.isFinite(Number(global.expected_crossings));
    setBadge(dashboardNode('#qualification-status'),qualificationBadge(status),qualificationLabel(status));
    setDashboardText('#qualification-reason',(report&&report.reason)||'Qualification report is unavailable.');
    const summary=dashboardNode('#qualification-global');
    clear(summary);
    [['Distinct episodes',qualificationNumber(global.expected_crossings)],['Recall',qualificationPercent(global.recall)],['Latency failures',qualificationNumber(global.latency_failures)]].forEach(([term,value])=>{
      const row=document.createElement('div'),
      dt=document.createElement('dt'),
      dd=document.createElement('dd');
      dt.textContent=term;
      dd.textContent=value;
      row.append(dt,dd);
      summary.append(row);
    });
    const target=dashboardNode('#qualification-views');
    clear(target);
    if(!views.length){
      const empty=document.createElement('p');
      empty.className='empty-results';
      empty.textContent='No per-view public qualification metrics are available.';
      target.append(empty);
    }else{
      views.forEach(view=>{
        const row=document.createElement('article');
        row.className='qualification-view';
        const name=document.createElement('h3');
        name.textContent=view.view_id||'Unnamed view';
        const facts=document.createElement('p');
        const interval=view.recall_wilson_95;
        facts.textContent='Crossings '+qualificationNumber(view.matched_crossings)+'/'+qualificationNumber(view.expected_crossings)+' · Recall '+qualificationPercent(view.recall)+(interval?' · sample interval '+qualificationPercent(interval.lower)+'–'+qualificationPercent(interval.upper):'')+' · Ordinary '+qualificationNumber(view.ordinary_valid_hours)+' h · Ordinary alerts/h '+qualificationNumber(view.ordinary_unmatched_false_alerts_per_valid_hour);
        row.append(name,facts);
        target.append(row);
      });
    }
    const model=binding.model_sha256,
    config=binding.config_sha256;
    setDashboardText('#qualification-provenance',!hasMetrics?'This version has not been matched to a completed benchmark.':binding.current&&model&&config?'Current detector and configuration match the frozen report.':'Current detector binding is unverified or differs from the report.');
    setDashboardText('#qualification-caveat',hasMetrics?(report&&report.caveat)||'Recall intervals describe this reviewed sample only; correlated scenes do not support a population-performance claim.':'Accuracy and delivery have not been established.');
  }
  async function loadQualification(){
    try{
      renderQualification(await api('/api/qualification'));
    }catch(err){
      renderQualification({
        status:'incomplete',
        reason:'Qualification report unavailable: '+apiError(err,'retry later')
      });
    }
  }
  function renderTest(session){
    dashboard.activeTestSession=session;
    setText(dashboardNode('#test-session-detail'),(session.name||session.id)+' · '+session.state+' · '+session.expected_crossings.length+' observed crossings · '+session.ordinary_intervals.length+' ordinary intervals · '+session.segments.length+' retained segments'+(session.frozen_at?' · annotations frozen':''));
    dashboardNode('#test-annotations').hidden=Boolean(session.frozen_at);
    dashboardNode('#test-session-actions').hidden=!session.frozen_at;
    dashboardNode('#test-session-stop').disabled=session.state!=='running';
    setText(dashboardNode('#test-score-result'),'');
  }
  async function refreshTest(){
    if(!testPath())return;
    try{
      renderTest(await api(testPath()));
    }catch(err){
      message(apiError(err,'Unable to load test session'),true);
    }
  }
  async function loadSessions(){
    const target=dashboardNode('#test-sessions');
    if(!dashboard.selectedId){
      target.textContent='Select a configured camera to view test sessions.';
      return;
    }
    try{
      const data=await api('/api/cameras/'+encodeURIComponent(dashboard.selectedId)+'/test-sessions'),
      sessions=Array.isArray(data.sessions)?data.sessions:[];
      clear(target);
      if(!sessions.length){
        target.textContent='No supervised test sessions are available.';
        return;
      }
      sessions.forEach(session=>{
        const button=document.createElement('button');
        button.type='button';
        button.className='video-row';
        button.textContent=(session.name||session.id)+' · '+session.state+' · '+session.expected_crossings.length+' human observations';
        button.addEventListener('click',()=>renderTest(session));
        target.append(button);
      });
      renderTest(sessions.find(session=>dashboard.activeTestSession&&session.id===dashboard.activeTestSession.id)||sessions[0]);
    }catch(err){
      target.textContent='Test sessions unavailable: '+apiError(err,'retry later');
    }
  }
  async function testRequest(path,body,success){
    try{
      await api(testPath(path),{
        method:'POST',
        headers:body?{
          'Content-Type':'application/json'
        }:undefined,
        body:body?JSON.stringify(body):undefined
      });
      await refreshTest();
      if(success)message(success);
    }catch(err){
      message(apiError(err,'Test action could not be completed'),true);
    }
  }
  document.querySelectorAll('[data-view]').forEach(tab=>tab.addEventListener('click',async()=>{
    setWorkspace(tab.dataset.view);
    const testing=tab.dataset.view==='test';
    dashboardNode('#test-operator').hidden=!testing;
    if(testing){
      await Promise.all([loadCameras(),loadSessions(),loadQualification()]);
    }
  }));
  // --- tab keyboard + deep link ---
  (function initTabs(){
    const tabs=[...document.querySelectorAll('[role="tab"][data-view]')];
    tabs.forEach((tab,i)=>tab.addEventListener('keydown',event=>{
      const next={ArrowRight:(i+1)%tabs.length,ArrowLeft:(i-1+tabs.length)%tabs.length,Home:0,End:tabs.length-1}[event.key];
      if(next===undefined)return;
      event.preventDefault();
      tabs[next].focus();
      tabs[next].click();
    }));
    const wanted=new URLSearchParams(location.search).get('workspace');
    const match=tabs.find(tab=>tab.dataset.view===wanted);
    if(match&&wanted!=='monitor')match.click();
  })();
  document.querySelectorAll('[data-open-review]').forEach(button=>button.addEventListener('click',()=>setWorkspace('review')));
  dashboardNode('#monitor-refresh').addEventListener('click',loadCameras);
  dashboardNode('#camera-select').addEventListener('change',event=>{
    dashboard.selectedId=event.target.value||null;
    renderFenceSetupLink();
    loadCameraDetail(dashboard.selectedId);
  });
  dashboardNode('#camera-source-kind').addEventListener('change',toggleReplayAssetField);
  dashboardNode('#camera-source-save').addEventListener('click',saveCameraSource);
  dashboardNode('#collector-start').addEventListener('click',()=>cameraAction('/collector/start'));
  dashboardNode('#collector-stop').addEventListener('click',()=>cameraAction('/collector/stop'));
  dashboardNode('#camera-setup-capture').addEventListener('click',()=>cameraAction('/setup'));
  dashboardNode('#reference-propose').addEventListener('click',()=>{
    const preview=dashboard.detail&&dashboard.detail.camera&&dashboard.detail.camera.preview;
    if(!preview){
      message('No captured reference image is available to propose.',true);
      return;
    }
    try{
      cameraAction('/reference-views',{
        preview_id:preview.id,
        lines:linesFromEditor()
      });
    }catch(err){
      message(apiError(err,'Unable to propose reference view'),true);
    }
  });
  dashboardNode('#reference-register').addEventListener('click',()=>{
    const preview=dashboard.detail&&dashboard.detail.camera&&dashboard.detail.camera.preview;
    if(preview)cameraAction('/reference-views/register',{
      preview_id:preview.id
    });
  });
  dashboardNode('#reference-approve').addEventListener('click',()=>{
    if(dashboard.proposedRevision)cameraAction('/reference-views/'+encodeURIComponent(dashboard.proposedRevision.id)+'/approve');
  });
  dashboardNode('#line-add').addEventListener('click',()=>{
    const lines=dashboard.detail&&dashboard.detail.camera&&dashboard.detail.camera.lines||[];
    renderLines([...lines,newLine({
      label:'Line '+(lines.length+1)
    })]);
  });
  dashboardNode('#line-draw').addEventListener('click',()=>{
    dashboard.drawPoints=[];
    dashboardNode('#line-drawer').classList.add('drawing');
    dashboardNode('#line-draw').textContent='Click two endpoints';
    renderLineDrawing();
  });
  dashboardNode('#line-drawer').addEventListener('click',event=>{
    const drawer=dashboardNode('#line-drawer');
    if(!drawer.classList.contains('drawing'))return;
    const point=referencePoint(event);
    if(!point){
      message('Choose an endpoint inside the displayed reference image.',true);
      return;
    }
    dashboard.drawPoints.push(point);
    if(dashboard.drawPoints.length===2){
      const lines=dashboard.detail.camera.lines||[];
      renderLines([...lines,newLine({
        label:'Line '+(lines.length+1),
        start:dashboard.drawPoints[0],
        end:dashboard.drawPoints[1]
      })]);
      dashboard.drawPoints=[];
      drawer.classList.remove('drawing');
      dashboardNode('#line-draw').textContent='Draw line endpoints';
    }
    renderLineDrawing();
  });
  dashboardNode('#line-list').addEventListener('input',syncLineDrawing);
  dashboardNode('#line-list').addEventListener('change',syncLineDrawing);
  dashboardNode('#lines-save').addEventListener('click',async()=>{
    try{
      const lines=linesFromEditor();
      await api('/api/cameras/'+encodeURIComponent(dashboard.selectedId),{
        method:'PUT',
        headers:{
          'Content-Type':'application/json'
        },
        body:JSON.stringify({
          lines
        })
      });
      message('Line draft saved as a proposed reference view. Detection remains paused until approval.');
      await loadCameraDetail(dashboard.selectedId);
    }catch(err){
      message(apiError(err,'Unable to save lines'),true);
    }
  });
  dashboardNode('#test-session-start').addEventListener('click',async()=>{
    try{
      const data=await api('/api/cameras/'+encodeURIComponent(dashboard.selectedId)+'/test-sessions/start',{
        method:'POST',
        headers:{
          'Content-Type':'application/json'
        },
        body:JSON.stringify({
          name:dashboardNode('#test-session-name').value.trim()||undefined
        })
      });
      renderTest(data.session);
      message('Supervised test requested. Collector state remains a separate heartbeat.');
    }catch(err){
      message(apiError(err,'Unable to start supervised test'),true);
    }
  });
  dashboardNode('#test-session-stop').addEventListener('click',()=>testRequest('/stop',null,'Stop requested. Retained source segments remain available for annotation.'));
  dashboardNode('#expected-add').addEventListener('click',()=>{
    try{
      const start_s=testNumber('#expected-start'),
      end_s=testNumber('#expected-end');
      if(end_s<=start_s)throw new Error('End must be after start.');
      testRequest('/expected-crossings',{
        line_id:dashboardNode('#expected-line').value.trim(),
        start_s,
        end_s,
        direction:dashboardNode('#expected-direction').value
      },'Observed crossing saved independently of candidate alerts.');
    }catch(err){
      message(err.message,true);
    }
  });
  dashboardNode('#ordinary-add').addEventListener('click',()=>{
    try{
      const start_s=testNumber('#ordinary-start'),
      end_s=testNumber('#ordinary-end');
      if(end_s<=start_s)throw new Error('End must be after start.');
      testRequest('/ordinary-intervals',{
        start_s,
        end_s
      },'Ordinary interval saved independently of candidate alerts.');
    }catch(err){
      message(err.message,true);
    }
  });
  dashboardNode('#test-freeze').addEventListener('click',()=>testRequest('/freeze',null,'Annotations frozen for export and scoring.'));
  dashboardNode('#test-score').addEventListener('click',async()=>{
    try{
      const result=await api(testPath('/score'),{
        method:'POST'
      }),
      outcome=result.passed===true?'passed':result.passed===false?'not passed':'unknown';
      setText(dashboardNode('#test-score-result'),'Score: '+outcome+'. '+(result.note||'Review the exported artifact.'));
    }catch(err){
      message(apiError(err,'Unable to score session'),true);
    }
  });
  dashboardNode('#test-export').addEventListener('click',async()=>{
    try{
      const data=await api(testPath('/export')),
      blob=new Blob([JSON.stringify(data,null,2)],{
        type:'application/json'
      }),
      url=URL.createObjectURL(blob),
      anchor=document.createElement('a');
      anchor.href=url;
      anchor.download=dashboard.activeTestSession.id+'-pilot.json';
      anchor.click();
      URL.revokeObjectURL(url);
    }catch(err){
      message(apiError(err,'Unable to export session'),true);
    }
  });
  const renderReviewDetail=renderDetail;
  renderDetail=(detail,fromPoll)=>{
    renderReviewDetail(detail,fromPoll);
    if(detail&&detail.video&&detail.video.source_kind==='boundary_collector'){
      el.reanalyze.hidden=true;
      el.reanalyze.disabled=true;
      el.reanalyze.title='Tracking event; model reanalysis unavailable.';
    }
  };
  // --- cameras overview ---
  const overview={timer:null};
  const HEALTH_LABEL={active:'Active',stale:'Stale',offline:'Offline',not_configured:'Setup incomplete'};
  function overviewVisible(){
    const panel=q('#monitor-panel');
    return panel&&!panel.hidden&&!document.hidden;
  }
  function overviewOpen(id){
    dashboard.selectedId=id;
    renderCameraSelect();
    loadCameraDetail(id);
  }
  function renderOverview(data){
    const list=q('#cameras-overview-list'),summary=q('#cameras-overview-summary');
    clear(list);
    const cams=Array.isArray(data.cameras)?data.cameras:[];
    if(!cams.length){
      summary.textContent='No cameras configured yet — add one in Camera setup.';
      const li=document.createElement('li'),b=document.createElement('button');
      b.type='button';b.className='button secondary';b.textContent='Go to Camera setup';
      b.addEventListener('click',()=>setWorkspace('setup'));
      li.append(b);list.append(li);
      return;
    }
    const counts=data.counts||{};
    const parts=Object.keys(HEALTH_LABEL).filter(k=>counts[k]).map(k=>counts[k]+' '+HEALTH_LABEL[k].toLowerCase());
    summary.textContent=cams.length+(cams.length===1?' camera: ':' cameras: ')+parts.join(', ');
    cams.forEach(cam=>{
      const li=document.createElement('li');
      li.className='camera-overview-row';
      const name=document.createElement('strong');
      name.textContent=cam.name||cam.id;
      const badge=document.createElement('span');
      badge.className='health-badge health-'+cam.health;
      badge.textContent=(HEALTH_LABEL[cam.health]||cam.health)+(cam.health==='active'?'':' — '+cam.reason);
      const meta=document.createElement('span');
      meta.className='quiet';
      meta.textContent='Last event: '+(cam.last_event_at?new Date(cam.last_event_at).toLocaleString():'none yet')+' · Unreviewed: '+cam.unreviewed_count;
      const open=document.createElement('button');
      open.type='button';open.className='button secondary';open.textContent='Open';
      open.setAttribute('aria-label','Open '+(cam.name||cam.id));
      open.addEventListener('click',()=>overviewOpen(cam.id));
      li.append(name,badge,meta,open);
      list.append(li);
    });
  }
  async function loadOverview(){
    if(!overviewVisible())return;
    try{
      renderOverview(await api('/api/cameras/overview'));
    }catch(err){
      q('#cameras-overview-summary').textContent='Camera overview unavailable: '+apiError(err,'retry later');
    }
  }
  document.querySelectorAll('[data-view]').forEach(tab=>tab.addEventListener('click',()=>setTimeout(loadOverview,0)));
  overview.timer=setInterval(loadOverview,10000);
  loadOverview();
  // --- end cameras overview ---

  // --- live view ---
  // Low-fps monitoring aid. Not a recording; a missing frame never means a clear scene.
  const live={started:0,camera:null,paused:false,retry:null,delay:1000,tick:null};
  function liveWanted(camera,collector){
    return Boolean(camera&&collector&&collector.state==='running'&&monitorVisible()&&!live.paused);
  }
  function liveSet(text){
    const status=dashboardNode('#live-status'),img=dashboardNode('#live-img');
    if(!status||!img)return;
    status.textContent=text;
    status.hidden=!text;
    img.hidden=Boolean(text);
  }
  function liveStop(){
    const img=dashboardNode('#live-img');
    clearTimeout(live.retry);live.retry=null;
    if(img&&img.getAttribute('src'))img.removeAttribute('src');
  }
  function liveStart(){
    const img=dashboardNode('#live-img');
    if(!img||!live.camera)return;
    liveStop();
    liveSet('Connecting to live view...');
    live.started=Date.now();
    img.src='/api/cameras/'+encodeURIComponent(live.camera)+'/live.mjpg?t='+Date.now();
  }
  function liveUpdate(camera,collector){
    const panel=dashboardNode('#live-view'),toggle=dashboardNode('#live-toggle');
    if(!panel||!toggle)return;
    panel.hidden=!camera;
    if(!camera){live.camera=null;liveStop();return;}
    const changed=live.camera!==camera.id;
    live.camera=camera.id;
    toggle.textContent=live.paused?'Resume live view':'Pause live view';
    const img=dashboardNode('#live-img');
    if(liveWanted(camera,collector)){
      if(changed||!img.getAttribute('src')&&!live.retry){live.delay=1000;liveStart();}
    }else{
      liveStop();
      liveSet(live.paused?'Live view is paused.':collector&&collector.state==='running'?'Live view is off.':'Live view is offline: the collector is not running. No frame does not mean the scene is clear.');
    }
  }
  (function wireLive(){
    const img=dashboardNode('#live-img'),toggle=dashboardNode('#live-toggle');
    if(!img||!toggle)return;
    img.addEventListener('load',()=>{live.delay=1000;liveSet('');});
    img.addEventListener('error',()=>{
      if(!img.getAttribute('src'))return;
      img.removeAttribute('src');
      liveSet('Live view unavailable (the collector may be offline or the viewer limit reached). Retrying.');
      live.retry=setTimeout(()=>{live.retry=null;if(!live.paused&&monitorVisible())liveStart();},live.delay);
      live.delay=Math.min(10000,live.delay*2);
    });
    toggle.addEventListener('click',()=>{
      live.paused=!live.paused;
      toggle.textContent=live.paused?'Resume live view':'Pause live view';
      if(live.paused){liveStop();liveSet('Live view is paused.');}else{live.delay=1000;liveStart();}
    });
    document.addEventListener('visibilitychange',()=>{if(document.hidden)liveStop();});
    // Free the server stream when the Monitor tab is left, and reconnect before the 10 min server cap.
    setInterval(()=>{
      if(!monitorVisible()){if(img.getAttribute('src')){liveStop();liveSet('Live view is off.');}}
      else if(img.getAttribute('src')&&Date.now()-live.started>9*60*1000)liveStart();
      else if(img.getAttribute('src')&&live.camera&&Date.now()-live.started>6000){
        // A cleanly ended multipart stream fires no error event; check freshness so a frozen frame is never shown as live.
        fetch('/api/cameras/'+encodeURIComponent(live.camera)+'/live.jpg',{method:'HEAD',cache:'no-store'}).then(r=>{
          if(r.ok||!img.getAttribute('src'))return;
          liveStop();
          liveSet('No recent live frame. Retrying.');
          live.retry=setTimeout(()=>{live.retry=null;if(!live.paused&&monitorVisible())liveStart();},live.delay);
          live.delay=Math.min(10000,live.delay*2);
        }).catch(()=>{});
      }
    },3000);
  })();
  // --- end live view ---
  // --- crossing enrichment ---
  // Advisory VLM description of crossing evidence. Model text is set via textContent only.
  function appendAiDescription(card,event){
    const status=event&&event.enrichment_status;
    if(!status||status==='none')return;
    const block=document.createElement('div');
    block.className='uncertainty-block ai-description';
    const title=document.createElement('strong');
    title.textContent='AI description (advisory, not reviewed)';
    block.append(title);
    const line=text=>{
      const p=document.createElement('p');
      p.textContent=text;
      block.append(p);
    };
    const ai=event.ai_description;
    if(status==='queued')line('Description pending…');
    else if(status==='done'&&ai&&typeof ai==='object'){
      line(String(ai.description||''));
      const details=Array.isArray(ai.visible_details)?ai.visible_details:[];
      if(details.length){
        const list=document.createElement('ul');
        details.forEach(text=>{
          const li=document.createElement('li');
          li.textContent=String(text);
          list.append(li);
        });
        block.append(list);
      }
      if(ai.uncertainty)line('Uncertainty: '+String(ai.uncertainty));
    }else line('Description unavailable ('+(event.enrichment_error||'no description returned')+')');
    card.append(block);
  }
  // --- alert delivery (outbox) ---
  function outboxStatusText(item) {
    switch (item.status) {
      case 'sent': return `Sent at ${formatDate(item.sent_at)}`;
      case 'retrying': return `Retrying (${item.attempts || 0})`;
      case 'failed': return `Failed: ${item.last_error || 'delivery error'}`;
      case 'suppressed': return `Suppressed (${item.last_error || 'cooldown'})`;
      default: return 'Pending integration';
    }
  }
  async function loadAlertChannel() {
    const channel = q('#outbox-channel'), button = q('#outbox-test'), note = q('#outbox-test-note');
    try {
      const alerts = (await api('/api/system')).alerts || {};
      button.disabled = !alerts.configured;
      if (alerts.configured) {
        setText(channel, 'Advisory needs-review notices are delivered through ntfy. An item shows as sent only after ntfy confirms receipt.');
        setText(note, alerts.last_sent_at ? `Channel: ntfy · last sent ${formatDate(alerts.last_sent_at)}` : 'Channel: ntfy · nothing sent yet');
      } else {
        setText(channel, 'Items wait here until an integration is connected.');
        setText(note, 'No alert channel is configured, so test alerts are unavailable. Set VESTA_NTFY_URL on the host to enable delivery.');
      }
    } catch (err) {
      button.disabled = true;
      setText(note, `Alert channel unavailable: ${apiError(err, 'retry later')}`);
    }
  }
  q('#outbox-test').addEventListener('click', async () => {
    const button = q('#outbox-test');
    button.disabled = true;
    try {
      const result = await api('/api/outbox/test', {method:'POST'});
      message(`Test alert accepted by ntfy (HTTP ${result.status_code}).`);
    } catch (err) {
      message(`Test alert not delivered: ${apiError(err, 'delivery error')}`, true);
    } finally {
      loadAlertChannel();
    }
  });
  // --- end alert delivery ---
  Promise.all([loadSystem(),loadOutbox(),loadVideos(),loadCameras(),loadReplayAssets(),loadQualification()]);
})();
