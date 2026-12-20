/* Parakeet — local transcription UI (vanilla JS, no build step, no network beyond 127.0.0.1). */
'use strict';

(function () {
  const TOKEN_KEY = 'parakeet-token';
  const EXPIRED_MSG = 'This page has expired. Close it and run `parakeet-batch ui` again.';
  const OFFLINE_MSG = 'Can’t reach Parakeet. It may have been stopped — run `parakeet-batch ui` again.';
  const OTHER_MODEL = '__other__';
  const FORMAT_ORDER = ['txt', 'srt', 'json'];
  const FINAL_STATES = new Set(['done', 'error', 'cancelled']);
  const VIDEO_EXTS = new Set(['.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v', '.wmv', '.flv', '.mpg', '.mpeg', '.3gp', '.ogv', '.ts', '.mts', '.m2ts']);
  const ICONS = {
    audio: '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V6l11-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/></svg>',
    video: '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="6" width="13" height="12" rx="2.5"/><path d="m16 10.5 5-3v9l-5-3"/></svg>',
  };

  const $ = (sel) => document.querySelector(sel);

  const state = {
    token: '',
    nativeDialogs: false,
    mediaExts: new Set(),
    settings: { model_path: null, output_dir: '', formats: ['txt', 'srt'] },
    models: [],
    modelsLoaded: false,
    jobs: [],
    busy: false,
    local: new Map(),        // key -> pending item that is not a server job yet (uploading / held / failed)
    rows: new Map(),         // key -> rendered row refs
    lastStates: new Map(),   // job id -> state, for screen reader announcements
    localSeq: 0,
    expired: false,
    offline: false,
    dialogOpen: false,
    statusLoaded: false,
    pollTimer: 0,
    renderQueued: false,
  };

  // ---------------------------------------------------------------- helpers

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

  function extOf(name) {
    const i = name.lastIndexOf('.');
    return i > 0 ? name.slice(i).toLowerCase() : '';
  }

  function baseName(path) { return String(path).split(/[\\/]/).pop(); }

  function isMedia(name) { return state.mediaExts.size === 0 || state.mediaExts.has(extOf(name)); }

  function middleEllipsis(text, max) {
    if (!text || text.length <= max) return text || '';
    const keep = max - 1;
    const head = Math.ceil(keep * 0.45);
    return text.slice(0, head) + '…' + text.slice(text.length - (keep - head));
  }

  function fmtSeconds(s) {
    if (s < 60) return (s < 10 ? s.toFixed(1) : Math.round(s)) + 's';
    const m = Math.floor(s / 60);
    const rest = Math.round(s % 60);
    return m + 'm ' + String(rest).padStart(2, '0') + 's';
  }

  function announce(message) {
    const live = $('#live');
    live.textContent = '';
    setTimeout(() => { live.textContent = message; }, 30);
  }

  function toast(message, kind) {
    kind = kind || 'error';
    const box = $('#toasts');
    const node = el('div', 'toast toast-' + kind);
    node.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    node.append(el('p', null, message));
    const close = el('button', 'icon-btn icon-btn-sm', '×');
    close.type = 'button';
    close.setAttribute('aria-label', 'Dismiss');
    close.addEventListener('click', () => node.remove());
    node.append(close);
    box.append(node);
    while (box.children.length > 3) box.firstElementChild.remove();
    setTimeout(() => node.remove(), kind === 'error' ? 9000 : 5000);
  }

  // Show an API error, except the ones that already have their own banner.
  function report(err) {
    if (!err || err.status === 0 || (err.status === 403 && state.expired)) return;
    toast(err.message || 'Something went wrong.', 'error');
  }

  // ---------------------------------------------------------------- API

  class ApiError extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }

  function errorText(data, status) {
    if (data && typeof data.error === 'string' && data.error) return data.error;
    return 'Something went wrong (HTTP ' + status + ').';
  }

  function initToken() {
    const url = new URL(location.href);
    const fromUrl = url.searchParams.get('t');
    let saved = null;
    try {
      if (fromUrl) sessionStorage.setItem(TOKEN_KEY, fromUrl);
      saved = sessionStorage.getItem(TOKEN_KEY);
    } catch (_) { /* storage disabled: keep the token in memory only */ }
    if (fromUrl) {
      url.searchParams.delete('t');
      history.replaceState(null, '', url.pathname + url.search + url.hash);
    }
    return fromUrl || saved || '';
  }

  async function request(method, path, body) {
    const opts = { method, cache: 'no-store', headers: { 'X-Parakeet-Token': state.token } };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (_) {
      setOffline(true);
      throw new ApiError(OFFLINE_MSG, 0);
    }
    setOffline(false);
    let data = null;
    try { data = await res.json(); } catch (_) { /* empty or non-JSON body */ }
    if (!res.ok) throw new ApiError(errorText(data, res.status), res.status);
    return data || {};
  }

  // 403 can mean "bad token" or "path not allowed" (/api/open); probe /api/status to tell them apart.
  async function tokenRejected(path) {
    if (path === '/api/status') return true;
    try { await request('GET', '/api/status'); return false; } catch (err) { return err.status === 403; }
  }

  async function api(method, path, body) {
    if (state.expired) throw new ApiError(EXPIRED_MSG, 403);
    try {
      return await request(method, path, body);
    } catch (err) {
      if (err.status === 403 && await tokenRejected(path)) {
        markExpired();
        throw new ApiError(EXPIRED_MSG, 403);
      }
      throw err;
    }
  }

  function uploadFile(entry, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      entry.abort = () => xhr.abort();
      xhr.open('POST', '/api/upload?name=' + encodeURIComponent(entry.file.name));
      xhr.setRequestHeader('X-Parakeet-Token', state.token);
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.upload.onprogress = (e) => { if (e.lengthComputable && e.total) onProgress(e.loaded / e.total); };
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
        if (xhr.status >= 200 && xhr.status < 300 && data) resolve(data);
        else reject(new ApiError(errorText(data, xhr.status), xhr.status));
      };
      xhr.onerror = () => { setOffline(true); reject(new ApiError(OFFLINE_MSG, 0)); };
      xhr.onabort = () => reject(new ApiError('Cancelled', -1));
      xhr.send(entry.file);
    });
  }

  // ---------------------------------------------------------------- banners

  function markExpired() {
    if (state.expired) return;
    state.expired = true;
    clearTimeout(state.pollTimer);
    document.body.classList.add('is-expired');
    $('#expired-banner').hidden = false;
    $('#offline-banner').hidden = true;
    announce(EXPIRED_MSG);
  }

  function setOffline(flag) {
    if (state.offline === flag || state.expired) return;
    state.offline = flag;
    $('#offline-banner').hidden = !flag;
  }

  function renderFfmpeg(ffmpeg) {
    const ok = !ffmpeg || ffmpeg.ok !== false;
    $('#ffmpeg-banner').hidden = ok;
    if (!ok) setText($('#ffmpeg-install'), ffmpeg.install || 'brew install ffmpeg');
  }

  // ---------------------------------------------------------------- status & settings

  function applySettings(s) {
    if (!s) return;
    if (s.model_path !== undefined) state.settings.model_path = s.model_path;
    if (s.output_dir) state.settings.output_dir = s.output_dir;
    if (Array.isArray(s.formats) && s.formats.length) state.settings.formats = s.formats.slice();
    renderOutput();
    renderFormats();
  }

  async function loadStatus() {
    const s = await api('GET', '/api/status');
    state.nativeDialogs = !!s.native_dialogs;
    state.mediaExts = new Set((s.media_exts || []).map((x) => x.toLowerCase()));
    const exts = Array.from(state.mediaExts).join(',');
    $('#file-input').accept = 'audio/*,video/*' + (exts ? ',' + exts : '');
    if (!state.settings.output_dir) state.settings.output_dir = s.default_output_dir || '';
    applySettings(s.settings);
    renderFfmpeg(s.ffmpeg);
    state.statusLoaded = true;
    return s;
  }

  async function saveSettings(patch) {
    const res = await api('POST', '/api/settings', patch);
    applySettings(res.settings);
  }

  function renderOutput() {
    const node = $('#output-path');
    const path = state.settings.output_dir || '';
    const max = Math.max(18, Math.floor((node.clientWidth || 360) / 7.6));
    setText(node, middleEllipsis(path, max));
    node.title = path;
  }

  function renderFormats() {
    document.querySelectorAll('.chip[data-format]').forEach((chip) => {
      chip.setAttribute('aria-pressed', String(state.settings.formats.includes(chip.dataset.format)));
    });
  }

  async function toggleFormat(fmt) {
    const prev = state.settings.formats;
    const next = prev.includes(fmt) ? prev.filter((f) => f !== fmt) : prev.concat(fmt);
    if (!next.length) { toast('Keep at least one format selected.', 'info'); return; }
    state.settings.formats = FORMAT_ORDER.filter((f) => next.includes(f));
    renderFormats();
    try {
      await saveSettings({ formats: state.settings.formats });
    } catch (err) {
      state.settings.formats = prev;
      renderFormats();
      report(err);
    }
  }

  async function changeOutputFolder() {
    if (state.dialogOpen) return;
    if (state.nativeDialogs) {
      state.dialogOpen = true;
      try {
        const res = await api('POST', '/api/dialog/folder', { initial: state.settings.output_dir });
        if (res.path) await saveSettings({ output_dir: res.path });
        return;
      } catch (err) {
        if (err.status !== 501) { report(err); return; }
        state.nativeDialogs = false;
      } finally {
        state.dialogOpen = false;
      }
    }
    const input = $('#output-input');
    input.value = state.settings.output_dir || '';
    $('#output-form').hidden = false;
    input.focus();
    input.select();
  }

  // ---------------------------------------------------------------- models

  function modelLabel(m) {
    const meta = [m.architecture, m.size].filter(Boolean).join(' · ');
    const isDefault = m.path === state.settings.model_path;
    return (m.name || m.file || baseName(m.path)) + (meta ? '  —  ' + meta : '') + (isDefault ? '  (default)' : '');
  }

  function renderModels() {
    const select = $('#model-select');
    const current = state.settings.model_path;
    select.textContent = '';
    if (!current) {
      const placeholder = new Option(state.models.length ? 'Choose a model…' : 'No model selected', '');
      placeholder.disabled = true;
      select.append(placeholder);
    }
    const list = state.models.slice();
    if (current && !list.some((m) => m.path === current)) list.unshift({ path: current, file: baseName(current) });
    list.forEach((m) => {
      const opt = new Option(modelLabel(m), m.path);
      opt.title = m.path;
      select.append(opt);
    });
    select.append(new Option('Choose another .gguf file…', OTHER_MODEL));
    select.value = current || '';
    select.disabled = false;

    const selected = list.find((m) => m.path === current);
    let meta = '';
    if (selected) {
      meta = selected.path;
      if (selected.is_asr === false) meta += ' — this may not be a speech model';
    }
    setText($('#model-meta'), meta);
    $('#model-empty').hidden = !state.modelsLoaded || state.models.length > 0;
  }

  async function loadModels(refresh) {
    const btn = $('#model-rescan');
    btn.disabled = true;
    btn.classList.add('spinning');
    btn.setAttribute('aria-busy', 'true');
    try {
      const data = await api('GET', '/api/models' + (refresh ? '?refresh=1' : ''));
      state.models = data.models || [];
      state.modelsLoaded = true;
      if (!state.settings.model_path && data.default) state.settings.model_path = data.default;
      renderModels();
      if (refresh) announce(state.models.length === 1 ? 'Found 1 model' : 'Found ' + state.models.length + ' models');
    } catch (err) {
      state.modelsLoaded = true;
      renderModels();
      report(err);
    } finally {
      btn.disabled = false;
      btn.classList.remove('spinning');
      btn.removeAttribute('aria-busy');
    }
  }

  async function selectModel(path) {
    try {
      const res = await api('POST', '/api/models/select', { path, save_default: true });
      const model = res.model;
      state.settings.model_path = model.path;
      const i = state.models.findIndex((m) => m.path === model.path);
      if (i >= 0) state.models[i] = model; else state.models.unshift(model);
      renderModels();
      clearNeedModel();
      if (res.warning) toast(res.warning, 'warn');
      flushHeld();
      return true;
    } catch (err) {
      renderModels();
      report(err);
      return false;
    }
  }

  async function chooseOtherModel() {
    if (state.dialogOpen) return;
    if (state.nativeDialogs) {
      state.dialogOpen = true;
      try {
        const res = await api('POST', '/api/dialog/model');
        if (res.path) await selectModel(res.path);
        return;
      } catch (err) {
        if (err.status !== 501) { report(err); return; }
        state.nativeDialogs = false;
      } finally {
        state.dialogOpen = false;
      }
    }
    $('#model-path-form').hidden = false;
    $('#model-path-input').focus();
  }

  function onModelChange() {
    const value = $('#model-select').value;
    if (value === OTHER_MODEL) {
      $('#model-select').value = state.settings.model_path || '';
      chooseOtherModel();
    } else if (value && value !== state.settings.model_path) {
      selectModel(value);
    }
  }

  function needModel() {
    $('#model-field').classList.add('needs-model');
    $('#model-hint').hidden = false;
    $('#model-select').focus();
    announce('Choose a model first');
  }

  function clearNeedModel() {
    $('#model-field').classList.remove('needs-model');
    $('#model-hint').hidden = true;
  }

  // ---------------------------------------------------------------- adding files

  function addLocal(props) {
    const key = 'l' + (++state.localSeq);
    const entry = Object.assign({ key, progress: 0, error: null, removed: false }, props);
    state.local.set(key, entry);
    return entry;
  }

  function removeLocal(entry) {
    entry.removed = true;
    if (entry.phase === 'uploading' && entry.abort) entry.abort();
    state.local.delete(entry.key);
    scheduleRender();
  }

  function failLocal(entry, message) {
    if (entry.removed) return;
    entry.phase = 'failed';
    entry.error = message;
    scheduleRender();
    announce(entry.name + ' failed');
  }

  function showSkipped(names) {
    if (!names.length) return;
    let text;
    if (names.length === 1) text = 'Skipped ' + names[0] + ' — not an audio or video file';
    else if (names.length <= 3) text = 'Skipped ' + names.join(', ') + ' — not audio or video files';
    else text = 'Skipped ' + names.length + ' files that aren’t audio or video (' + names.slice(0, 2).join(', ') + ', …)';
    setText($('#skipped-text'), text);
    $('#skipped').hidden = false;
    clearTimeout(showSkipped.timer);
    showSkipped.timer = setTimeout(() => { $('#skipped').hidden = true; }, 10000);
  }

  function splitMedia(items, nameOf) {
    const accepted = [];
    const skipped = [];
    items.forEach((it) => (isMedia(nameOf(it)) ? accepted : skipped).push(it));
    showSkipped(skipped.map(nameOf));
    return accepted;
  }

  async function addFiles(files) {
    if (state.expired) return;
    const accepted = splitMedia(files, (f) => f.name);
    const entries = accepted.map((file) => addLocal({ name: file.name, phase: 'uploading', file }));
    scheduleRender();
    for (const entry of entries) {   // one at a time keeps the queue in drop order
      if (entry.removed || state.expired) continue;
      try {
        const res = await uploadFile(entry, (p) => { entry.progress = p; scheduleRender(); });
        entry.file = null;
        entry.item = { upload_id: res.upload_id };
        await submitEntries([entry]);
      } catch (err) {
        if (err.status === -1 || entry.removed) continue;
        if (err.status === 403 && await tokenRejected('/api/upload')) { markExpired(); return; }
        failLocal(entry, err.message);
      }
    }
  }

  function addPaths(paths) {
    const accepted = splitMedia(paths, baseName);
    if (!accepted.length) return;
    const entries = accepted.map((path) => addLocal({ name: baseName(path), phase: 'submitting', item: { path } }));
    submitEntries(entries);
  }

  async function submitEntries(entries) {
    entries = entries.filter((e) => !e.removed);
    if (!entries.length) return;
    if (!state.settings.model_path) {
      entries.forEach((e) => { e.phase = 'held'; });
      scheduleRender();
      needModel();
      return;
    }
    entries.forEach((e) => { e.phase = 'submitting'; });
    scheduleRender();
    try {
      await api('POST', '/api/jobs', {
        items: entries.map((e) => e.item),
        model_path: state.settings.model_path,
        output_dir: state.settings.output_dir,
        formats: state.settings.formats,
      });
    } catch (err) {
      entries.forEach((e) => failLocal(e, err.message));
      return;
    }
    // Swap the local rows for the real job rows in one render, without a gap.
    let jobs = null;
    try { jobs = await api('GET', '/api/jobs'); } catch (_) { /* next poll will catch up */ }
    entries.forEach((e) => state.local.delete(e.key));
    if (jobs) applyJobs(jobs); else scheduleRender();
    schedulePoll(500);
  }

  function flushHeld() {
    const held = Array.from(state.local.values()).filter((e) => e.phase === 'held');
    if (held.length) submitEntries(held);
  }

  async function browse() {
    if (state.expired || state.dialogOpen) return;
    if (!state.nativeDialogs) { $('#file-input').click(); return; }
    const zone = $('#dropzone');
    state.dialogOpen = true;
    zone.classList.add('is-waiting');
    zone.setAttribute('aria-busy', 'true');
    try {
      const res = await api('POST', '/api/dialog/files');
      addPaths(res.paths || []);
    } catch (err) {
      if (err.status === 501) {
        state.nativeDialogs = false;
        $('#file-input').click();
      } else {
        report(err);
      }
    } finally {
      state.dialogOpen = false;
      zone.classList.remove('is-waiting');
      zone.removeAttribute('aria-busy');
    }
  }

  // Dropped folders are walked recursively (hidden files skipped).
  function filesFromDrop(dt) {
    const items = dt.items ? Array.from(dt.items) : [];
    const entries = items.map((it) => (it.kind === 'file' && it.webkitGetAsEntry ? it.webkitGetAsEntry() : null));
    if (!entries.length || entries.some((e) => !e)) return Promise.resolve(Array.from(dt.files || []));
    const out = [];
    return entries.reduce((p, e) => p.then(() => walkEntry(e, out)), Promise.resolve()).then(() => out);
  }

  function walkEntry(entry, out) {
    if (entry.name.startsWith('.')) return Promise.resolve();
    if (entry.isFile) {
      return new Promise((resolve) => entry.file((f) => { out.push(f); resolve(); }, () => resolve()));
    }
    if (!entry.isDirectory) return Promise.resolve();
    const reader = entry.createReader();
    const children = [];
    return new Promise((resolve) => {
      const next = () => reader.readEntries((batch) => {
        if (!batch.length) { resolve(); return; }
        children.push(...batch);
        next();
      }, () => resolve());
      next();
    }).then(() => {
      children.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
      return children.reduce((p, c) => p.then(() => walkEntry(c, out)), Promise.resolve());
    });
  }

  function bindDragAndDrop() {
    let depth = 0;
    const hasFiles = (e) => !!e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
    const reset = () => { depth = 0; document.body.classList.remove('is-dragging'); };
    window.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      if (!state.expired) document.body.classList.add('is-dragging');
    });
    window.addEventListener('dragleave', (e) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) reset();
    });
    window.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = state.expired ? 'none' : 'copy';
    });
    window.addEventListener('drop', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();   // never let the browser navigate to the dropped file
      reset();
      if (!state.expired) filesFromDrop(e.dataTransfer).then(addFiles);
    });
    window.addEventListener('blur', reset);
  }

  // ---------------------------------------------------------------- jobs

  async function cancelJob(id) {
    try { await api('POST', '/api/jobs/' + encodeURIComponent(id) + '/cancel'); } catch (err) { report(err); }
    poll();
  }

  async function openPath(path) {
    try { await api('POST', '/api/open', { path }); } catch (err) { report(err); }
  }

  async function clearFinished() {
    Array.from(state.local.values()).filter((e) => e.phase === 'failed').forEach(removeLocal);
    try { await api('POST', '/api/jobs/clear'); } catch (err) { report(err); }
    poll();
  }

  function applyJobs(data) {
    state.jobs = data.jobs || [];
    state.busy = !!data.busy;
    state.jobs.forEach((j) => {
      const before = state.lastStates.get(j.id);
      if (before && before !== j.state) {
        if (j.state === 'done') announce(j.name + ' is done');
        else if (j.state === 'error') announce(j.name + ' failed');
      }
      state.lastStates.set(j.id, j.state);
    });
    scheduleRender();
  }

  function isActive() {
    return state.busy || state.jobs.some((j) => !FINAL_STATES.has(j.state));
  }

  function schedulePoll(delay) {
    clearTimeout(state.pollTimer);
    if (!state.expired) state.pollTimer = setTimeout(poll, delay);
  }

  async function poll() {
    clearTimeout(state.pollTimer);
    if (!state.statusLoaded) {   // the first status call failed (e.g. server still starting): retry quietly
      try { await loadStatus(); if (!state.modelsLoaded) loadModels(false); } catch (_) { /* keep polling */ }
    }
    try { applyJobs(await api('GET', '/api/jobs')); } catch (_) { /* banners cover offline/expired */ }
    schedulePoll(isActive() ? 500 : 3000);
  }

  // ---------------------------------------------------------------- queue rendering

  function jobView(j) {
    const v = { key: 'j:' + j.id, name: j.name, tone: 'active', progress: j.progress || 0, outputs: [], error: null, action: null };
    switch (j.state) {
      case 'queued':
        Object.assign(v, { status: 'Waiting', tone: 'idle', progress: null });
        v.action = { label: 'Cancel', run: () => cancelJob(j.id) };
        break;
      case 'loading_model': Object.assign(v, { status: 'Loading model…', progress: -1 }); break;
      case 'decoding': v.status = 'Reading audio…'; break;
      case 'transcribing': {
        const pct = Math.round(Math.min(1, Math.max(0, ((j.progress || 0.1) - 0.1) / 0.85)) * 100);
        v.status = 'Transcribing ' + pct + '%';
        break;
      }
      case 'writing': v.status = 'Saving…'; break;
      case 'done':
        Object.assign(v, { status: j.elapsed_s != null ? 'Done in ' + fmtSeconds(j.elapsed_s) : 'Done', tone: 'done', progress: null });
        v.outputs = j.outputs || [];
        break;
      case 'error':
        Object.assign(v, { status: 'Failed', tone: 'error', progress: null, error: j.message || 'Something went wrong.' });
        break;
      case 'cancelled': Object.assign(v, { status: 'Cancelled', tone: 'idle', progress: null }); break;
      default: v.status = String(j.state || '');
    }
    return v;
  }

  function localView(e) {
    const v = { key: e.key, name: e.name, tone: 'active', progress: null, outputs: [], error: null, action: null };
    const remove = (label) => ({ label, run: () => removeLocal(e) });
    if (e.phase === 'uploading') Object.assign(v, { status: 'Uploading ' + Math.round(e.progress * 100) + '%', progress: e.progress, action: remove('Cancel') });
    else if (e.phase === 'held') Object.assign(v, { status: 'Choose a model first', tone: 'warn', action: remove('Remove') });
    else if (e.phase === 'submitting') Object.assign(v, { status: 'Adding to queue…', progress: -1 });
    else Object.assign(v, { status: 'Failed', tone: 'error', error: e.error, action: remove('Dismiss') });
    return v;
  }

  function createRow(v) {
    const li = el('li', 'job');
    const icon = el('span', 'job-icon');
    icon.innerHTML = VIDEO_EXTS.has(extOf(v.name)) ? ICONS.video : ICONS.audio;
    const main = el('div', 'job-main');
    const top = el('div', 'job-top');
    const name = el('span', 'job-name', v.name);
    name.title = v.name;
    const status = el('span', 'job-status');
    top.append(name, status);
    const bar = el('div', 'bar');
    bar.append(el('span'));
    const outputs = el('div', 'job-outputs');
    const error = el('pre', 'job-error');
    main.append(top, bar, outputs, error);
    const remove = el('button', 'icon-btn job-remove', '×');
    remove.type = 'button';
    li.append(icon, main, remove);
    const row = { el: li, status, bar, fill: bar.firstChild, outputs, error, remove, action: null, outputsKey: null };
    remove.addEventListener('click', () => { if (row.action) row.action.run(); });
    return row;
  }

  function updateRow(row, v) {
    row.el.dataset.tone = v.tone;
    setText(row.status, v.status);
    row.bar.hidden = v.progress == null;
    row.bar.classList.toggle('indeterminate', v.progress === -1);
    if (v.progress != null && v.progress >= 0) row.fill.style.transform = 'scaleX(' + Math.min(1, v.progress) + ')';

    const outputsKey = v.outputs.join('\n');
    if (outputsKey !== row.outputsKey) {
      row.outputsKey = outputsKey;
      row.outputs.textContent = '';
      v.outputs.forEach((path) => {
        const btn = el('button', 'out-btn', (extOf(path).slice(1) || 'file').toUpperCase());
        btn.type = 'button';
        btn.title = 'Show ' + path;
        btn.setAttribute('aria-label', 'Show ' + baseName(path) + ' in its folder');
        btn.addEventListener('click', () => openPath(path));
        row.outputs.append(btn);
      });
    }
    row.outputs.hidden = !v.outputs.length;

    row.error.hidden = !v.error;
    if (v.error) setText(row.error, v.error);

    row.action = v.action;
    row.remove.hidden = !v.action;
    if (v.action) row.remove.setAttribute('aria-label', v.action.label + ' ' + v.name);
  }

  function scheduleRender() {
    if (state.renderQueued) return;
    state.renderQueued = true;
    requestAnimationFrame(() => { state.renderQueued = false; renderJobs(); });
  }

  function renderJobs() {
    const list = $('#job-list');
    const views = state.jobs.map(jobView).concat(Array.from(state.local.values()).map(localView));
    const seen = new Set();
    let prev = null;
    views.forEach((v) => {
      seen.add(v.key);
      let row = state.rows.get(v.key);
      if (!row) { row = createRow(v); state.rows.set(v.key, row); }
      updateRow(row, v);
      const expected = prev ? prev.nextSibling : list.firstChild;
      if (expected !== row.el) list.insertBefore(row.el, expected);
      prev = row.el;
    });
    state.rows.forEach((row, key) => {
      if (!seen.has(key)) { row.el.remove(); state.rows.delete(key); }
    });

    $('#queue-empty').hidden = views.length > 0;
    const finished = state.jobs.filter((j) => FINAL_STATES.has(j.state)).length
      + Array.from(state.local.values()).filter((e) => e.phase === 'failed').length;
    $('#clear-finished').hidden = finished === 0;
    const waiting = views.length - finished;
    setText($('#queue-count'), views.length ? (waiting ? waiting + ' in progress' : 'All done') : '');
  }

  // ---------------------------------------------------------------- wiring

  function bindForm(formSel, inputSel, onSubmit) {
    const form = $(formSel);
    const close = () => { form.hidden = true; };
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const value = $(inputSel).value.trim();
      if (value && await onSubmit(value)) close();
    });
    form.querySelector('[data-cancel]').addEventListener('click', close);
    form.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
  }

  function bindEvents() {
    bindDragAndDrop();
    $('#dropzone').addEventListener('click', browse);
    $('#file-input').addEventListener('change', (e) => {
      const files = Array.from(e.target.files || []);
      e.target.value = '';
      addFiles(files);
    });
    $('#skipped-close').addEventListener('click', () => { $('#skipped').hidden = true; });
    $('#ffmpeg-recheck').addEventListener('click', async () => {
      try {
        const s = await loadStatus();
        if (s.ffmpeg && s.ffmpeg.ok) toast('ffmpeg found. You’re all set.', 'info');
        else toast('Still can’t find ffmpeg. After installing it, click Check again.', 'warn');
      } catch (err) { report(err); }
    });

    $('#model-select').addEventListener('change', onModelChange);
    $('#model-rescan').addEventListener('click', () => loadModels(true));
    bindForm('#model-path-form', '#model-path-input', selectModel);

    $('#output-change').addEventListener('click', changeOutputFolder);
    bindForm('#output-form', '#output-input', async (value) => {
      try { await saveSettings({ output_dir: value }); return true; } catch (err) { report(err); return false; }
    });

    document.querySelectorAll('.chip[data-format]').forEach((chip) => {
      chip.addEventListener('click', () => toggleFormat(chip.dataset.format));
    });

    $('#open-output').addEventListener('click', () => openPath(state.settings.output_dir));
    $('#clear-finished').addEventListener('click', clearFinished);

    let resizeTimer = 0;
    window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderOutput, 100); });
  }

  async function init() {
    state.token = initToken();
    bindEvents();
    renderFormats();
    renderJobs();
    if (!state.token) { markExpired(); return; }
    try { await loadStatus(); } catch (err) { report(err); }
    if (state.expired) return;
    loadModels(false);
    poll();
  }

  init();
})();
