// Husnexa mobile UI. Talks to the same Python engine API as the desktop app (window.pywebview.api).
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const api = window.pywebview.api;
  const URL_RE = /https?:\/\/[^\s<>"]+/g;

  // Old WebViews ignore "gap" between flex items; app.css then uses margins (.no-gap).
  (function () {
    const box = document.createElement('div');
    box.style.cssText = 'position:absolute;visibility:hidden;display:flex;flex-direction:column;row-gap:1px';
    box.appendChild(document.createElement('div'));
    box.appendChild(document.createElement('div'));
    document.body.appendChild(box);
    if (box.scrollHeight !== 1) document.documentElement.classList.add('no-gap');
    document.body.removeChild(box);
  })();

  const state = {
    view: 'download',
    settings: {},
    single: null,        // result of analyze_url
    batch: null,         // result of analyze_bulk
    type: 'video',       // single: 'video' | 'audio'
    quality: 'best',     // single video height or 'best'
    audio: 'MP3',
    bType: 'video',      // batch: 'video' | 'MP3' | 'M4A'
    downloading: false,
    paused: false,
    lastFile: null,
    lastDismissedClip: '',
    announced: new Set(),
    queueActive: false,
    ready: false,        // the engine has started
  };

  // ------------------------------------------------------------ helpers

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  const show = (el, on = true) => el.classList.toggle('hidden', !on);

  let toastTimer = null;
  function toast(msg, kind = '', ms = 3200) {
    const t = $('toast');
    t.textContent = msg;
    t.className = 'toast show ' + kind;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.className = 'toast ' + kind; }, ms);
  }

  function confirmSheet(text, okLabel = 'OK', noLabel = 'Cancel', danger = true) {
    $('sheetNo').textContent = noLabel;
    $('sheetYes').className = 'btn grow ' + (danger ? 'danger' : 'primary');
    return new Promise((resolve) => {
      $('sheetText').textContent = text;
      $('sheetYes').textContent = okLabel;
      const wrap = $('sheetWrap');
      wrap.classList.add('show');
      const done = (v) => {
        wrap.classList.remove('show');
        $('sheetYes').onclick = $('sheetNo').onclick = wrap.onclick = null;
        resolve(v);
      };
      $('sheetYes').onclick = (e) => { e.stopPropagation(); done(true); };
      $('sheetNo').onclick = (e) => { e.stopPropagation(); done(false); };
      wrap.onclick = (e) => { if (e.target === wrap) done(false); };
    });
  }

  function isPlaylistUrl(u) {
    try {
      const url = new URL(u);
      const p = url.pathname.toLowerCase();
      // A Snapchat profile (snapchat.com/@user or /add/user) lists that user's story videos.
      if (/(^|\.)snapchat\.com$/.test(url.hostname) && /^\/(@[^/]+|add\/[^/]+)\/?$/.test(p)) return true;
      return p.includes('/playlist') || p.includes('/sets/') || (url.searchParams.has('list') && !url.searchParams.has('v'));
    } catch (e) { return false; }
  }

  function fileName(path) { return String(path || '').split('/').pop(); }

  const ICON = {
    play: '<svg viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></svg>',
    folder: '<svg viewBox="0 0 24 24"><path d="M3 6h6l2 2h10v11H3z"/></svg>',
    trash: '<svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
    x: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  };

  // ------------------------------------------------------------ navigation

  const TITLES = { download: 'Video & Status Saver', status: 'Status Saver', queue: 'Queue', history: 'History', settings: 'Settings' };

  function go(view) {
    state.view = view;
    document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === 'view-' + view));
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('on', t.dataset.view === view));
    $('viewTitle').textContent = TITLES[view];
    updateActionBar();
    if (view === 'status') loadStatus();
    else show($('waBar'), false);
    if (view === 'history') loadHistory();
    if (view === 'settings') loadSettingsView();
    window.scrollTo(0, 0);
  }
  document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => go(t.dataset.view)));

  // Android back button: close a sheet, go back to Download, or leave the app.
  window.__hxBack = function () {
    if ($('sheetWrap').classList.contains('show')) { $('sheetNo').click(); return true; }
    if (state.view !== 'download') { go('download'); return true; }
    return false;
  };

  // ------------------------------------------------------------ theme

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    document.querySelectorAll('#themeSeg button').forEach((b) => b.classList.toggle('on', b.dataset.theme === theme));
    api.set_system_bars(theme);
  }
  function setTheme(theme) {
    applyTheme(theme);
    state.settings.theme = theme;
    api.save_settings({ theme });
  }
  $('themeBtn').addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'));
  document.querySelectorAll('#themeSeg button').forEach((b) => b.addEventListener('click', () => setTheme(b.dataset.theme)));

  // ------------------------------------------------------------ link input

  const input = $('linkInput');
  function autoGrow() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight + 2, 160) + 'px'; }
  input.addEventListener('input', autoGrow);
  // A link pasted into the empty box is read right away, without pressing Analyze.
  input.addEventListener('paste', (e) => {
    const text = ((e.clipboardData && e.clipboardData.getData('text')) || '').trim();
    if (input.value.trim() || !/^https?:\/\/\S+$/i.test(text)) return;
    setTimeout(() => { if (input.value.trim() === text) analyze(); }, 0);
  });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !input.value.includes('\n')) { e.preventDefault(); analyze(); } });

  $('pasteBtn').addEventListener('click', async () => {
    const text = (await api.get_clipboard_text()) || '';
    if (!text.trim()) { toast('Nothing copied yet'); return; }
    input.value = text.trim();
    autoGrow();
    show($('clipChip'), false);
    analyze();
  });

  async function checkClipboard() {
    if (state.downloading || input.value.trim()) return;
    const res = await api.check_clipboard_url();
    if (res && res.has_url && res.url !== state.lastDismissedClip && res.url !== (state.single && state.single.webpage_url)) {
      $('clipUrl').textContent = res.url;
      // Read it ahead: by the time it is tapped, the video is usually there.
      if (!isPlaylistUrl(res.url)) api.prepare_link(res.url).catch(() => {});
      show($('clipChip'), true);
    } else {
      show($('clipChip'), false);
    }
  }
  $('clipChip').addEventListener('click', () => {
    input.value = $('clipUrl').textContent;
    state.lastDismissedClip = input.value;
    show($('clipChip'), false);
    autoGrow();
    analyze();
  });
  window.__hxResume = () => {
    if (state.view === 'download') checkClipboard();
    if (state.view === 'status') loadStatus(); // new statuses after visiting WhatsApp
  };

  // ------------------------------------------------------------ analyze

  let analyzeToken = 0;
  async function analyze() {
    const text = input.value.trim();
    const urls = text.match(URL_RE) || [];
    if (!urls.length) { toast('Paste a link that starts with http', 'error'); return; }
    if (state.downloading) { toast('A download is running. Use + Queue to add more.'); }
    input.blur();
    const token = ++analyzeToken;
    resetResult(true);
    hideError();
    show($('emptyHint'), false);
    show($('busyCard'), true);
    const batch = urls.length > 1 || isPlaylistUrl(urls[0]);
    const reading = batch ? 'Reading the playlist…' : 'Reading the link…';
    $('busyText').textContent = state.ready ? reading : 'Getting the app ready — this takes a moment the first time…';
    if (!state.ready) window.addEventListener('pywebviewready', () => { if (token === analyzeToken) $('busyText').textContent = reading; }, { once: true });
    $('analyzeBtn').disabled = true;
    try {
      const res = batch ? await api.analyze_bulk(text) : await api.analyze_url(urls[0]);
      if (token !== analyzeToken) return;
      if (!res || res.error) throw new Error((res && res.error) || 'Could not read that link');
      if (batch) renderBatch(res); else renderSingle(res);
    } catch (e) {
      if (token !== analyzeToken) return;
      // Keep the failure on screen until the user retries, edits or clears the link.
      showError(String(e.message || e));
    } finally {
      if (token === analyzeToken) {
        show($('busyCard'), false);
        $('analyzeBtn').disabled = false;
      }
    }
  }
  $('analyzeBtn').addEventListener('click', analyze);

  function showError(message) {
    $('errText').textContent = message;
    show($('errorCard'), true);
    show($('emptyHint'), false);
  }
  function hideError() {
    if ($('errorCard').classList.contains('hidden')) return;
    show($('errorCard'), false);
    show($('emptyHint'), !state.downloading && !state.single && !state.batch);
  }
  $('errRetry').addEventListener('click', analyze);
  $('errClear').addEventListener('click', () => {
    input.value = '';
    autoGrow();
    hideError();
    input.focus();
  });
  input.addEventListener('input', hideError);

  // Clears the analysed link. The "Saved" card stays unless hideDone is true.
  function resetResult(hideDone = false) {
    state.single = null;
    state.batch = null;
    show($('resultCard'), false);
    show($('batchCard'), false);
    if (hideDone) show($('doneCard'), false);
    updateActionBar();
  }

  // ---- single

  function renderSingle(data) {
    state.single = data;
    $('rThumb').src = data.thumbnail || '';
    $('rThumb').style.visibility = data.thumbnail ? 'visible' : 'hidden';
    $('rPlatform').textContent = data.platform || '';
    $('rDuration').textContent = data.duration && data.duration !== 'Unknown' ? data.duration : '';
    $('rTitle').textContent = data.title || 'Untitled';
    $('rChannel').textContent = data.channel || '';
    $('clipStart').value = '';
    $('clipEnd').value = '';
    $('optSubs').checked = !!state.settings.embed_subtitles;
    $('optMeta').checked = !!state.settings.embed_metadata;
    const res = data.resolutions || [];
    state.quality = res.length ? String(pickDefaultHeight(res, data.duration_seconds || 0)) : 'best';
    // Only switch to audio for real audio-only links (SoundCloud etc.), not videos of unknown size.
    setType(res.length || data.has_video !== false ? state.type : 'audio');
    show($('resultCard'), true);
    show($('doneCard'), false);
    updateActionBar();
    if (data.sizes_later) {
      api.link_sizes(data.webpage_url).then((sizes) => {
        if (state.single !== data) return;
        res.forEach((r) => { r.filesize_str = r.filesize_str || (sizes || {})[r.height] || null; });
        renderQualities();
      }).catch(() => {});
    }
  }

  // The quality's usual name comes from the short side: a vertical 1080x1920 video is "1080p".
  const shortSide = (r) => (r.width ? Math.min(r.width, r.height) : r.height);
  // MP4s that don't come as H.264 are converted on the phone, which takes time.
  const needsConverting = (r) => !r.h264 && (state.settings.container || 'mp4') !== 'mkv';

  // Default: the best quality up to 1080p. 2K, 4K and 8K must be converted for a long time, so
  // they are only used when chosen. A long video starts at one that needs no converting, if it is HD,
  // and any video does when the ready quality is nearly as good.
  function pickDefaultHeight(res, seconds) {
    const top = (list) => Math.max(...list.map((r) => r.height));
    const usual = res.filter((r) => shortSide(r) <= 1080);
    if (!usual.length) return Math.min(...res.map((r) => r.height));
    const best = usual.find((r) => r.height === top(usual));
    const close = usual.filter((r) => !needsConverting(r) && shortSide(r) >= 0.8 * shortSide(best));
    if (needsConverting(best) && close.length) return top(close);
    if (seconds > 300 && needsConverting(best)) {
      const ready = usual.filter((r) => !needsConverting(r) && shortSide(r) >= 720);
      if (ready.length) return top(ready);
      const hd = usual.filter((r) => shortSide(r) <= 720);
      if (hd.length) return top(hd);
    }
    return top(usual);
  }

  function setType(type) {
    state.type = type;
    document.querySelectorAll('#typeSeg button').forEach((b) => b.classList.toggle('on', b.dataset.type === type));
    renderQualities();
  }
  document.querySelectorAll('#typeSeg button').forEach((b) => b.addEventListener('click', () => setType(b.dataset.type)));

  function renderQualities() {
    const d = state.single;
    if (!d) return;
    let chips;
    if (state.type === 'video') {
      chips = (d.resolutions || []).map((r) => {
        const p = shortSide(r);
        return {
        value: String(r.height),
        label: p >= 4320 ? '8K' : p >= 2880 ? '5K' : p >= 2160 ? '4K' : p >= 1440 ? '2K' : p + 'p',
        sub: [r.fps >= 50 ? Math.round(r.fps) + 'fps' : '', r.filesize_str || ''].filter(Boolean).join(' · ') || ' ',
        slow: p > 1080 && needsConverting(r),
        };
      });
      if (d.fast && (state.settings.container || 'mp4') !== 'mkv') {
        chips.push({ value: 'fast', label: 'Fast', sub: 'Lower quality' });
      }
      if (!chips.length) chips = [{ value: 'best', label: 'Original', sub: 'Best available' }];
    } else {
      chips = [
        { value: 'MP3', label: 'MP3', sub: d.audio_mp3_size || '320 kbps' },
        { value: 'M4A', label: 'M4A', sub: d.audio_m4a_size || 'Original' },
        { value: 'WAV', label: 'WAV', sub: d.audio_wav_size || 'Lossless' },
      ];
    }
    const current = state.type === 'video' ? state.quality : state.audio;
    if (!chips.some((c) => c.value === current)) {
      if (state.type === 'video') state.quality = chips[0].value; else state.audio = chips[0].value;
    }
    const selected = state.type === 'video' ? state.quality : state.audio;
    $('qualityGrid').innerHTML = chips.map((c) =>
      `<button class="q${c.value === selected ? ' on' : ''}" data-v="${esc(c.value)}"><b>${esc(c.label)}</b><span>${esc(c.sub)}</span>${c.slow ? '<span>Slow to convert</span>' : ''}</button>`
    ).join('');
  }
  $('qualityGrid').addEventListener('click', (e) => {
    const btn = e.target.closest('.q');
    if (!btn) return;
    if (state.type === 'video') state.quality = btn.dataset.v; else state.audio = btn.dataset.v;
    $('qualityGrid').querySelectorAll('.q').forEach((q) => q.classList.toggle('on', q === btn));
  });

  // ---- batch

  function renderBatch(data) {
    data.items = (data.items || []).map((it) => Object.assign({ _sel: true }, it));
    state.batch = data;
    $('bTitle').textContent = data.title || 'Playlist';
    renderBatchList();
    setBatchType(state.bType);
    show($('batchCard'), true);
    show($('doneCard'), false);
    updateActionBar();
  }
  function renderBatchList() {
    const items = state.batch.items;
    const n = items.filter((i) => i._sel).length;
    $('bCount').textContent = `${n} of ${items.length} selected`;
    $('bSelectAll').textContent = n === items.length ? 'Select none' : 'Select all';
    $('bList').innerHTML = items.map((it, i) => `
      <div class="item${it._sel ? ' sel' : ''}" data-i="${i}">
        <div class="check"></div>
        <div class="item-body">
          <div class="item-title">${esc(it.title)}</div>
          <div class="item-sub">${esc([it.platform, it.duration !== 'Unknown' ? it.duration : ''].filter(Boolean).join(' · '))}</div>
        </div>
      </div>`).join('');
    updateActionBar();
  }
  $('bList').addEventListener('click', (e) => {
    const row = e.target.closest('.item');
    if (!row) return;
    const it = state.batch.items[+row.dataset.i];
    it._sel = !it._sel;
    row.classList.toggle('sel', it._sel);
    const n = state.batch.items.filter((i) => i._sel).length;
    $('bCount').textContent = `${n} of ${state.batch.items.length} selected`;
    $('bSelectAll').textContent = n === state.batch.items.length ? 'Select none' : 'Select all';
    updateActionBar();
  });
  $('bSelectAll').addEventListener('click', () => {
    const all = state.batch.items.every((i) => i._sel);
    state.batch.items.forEach((i) => { i._sel = !all; });
    renderBatchList();
  });
  function setBatchType(t) {
    state.bType = t;
    document.querySelectorAll('#bTypeSeg button').forEach((b) => b.classList.toggle('on', b.dataset.type === t));
    show($('bCapRow'), t === 'video');
  }
  document.querySelectorAll('#bTypeSeg button').forEach((b) => b.addEventListener('click', () => setBatchType(b.dataset.type)));

  function batchSelection() {
    const items = state.batch ? state.batch.items.filter((i) => i._sel) : [];
    const media = state.bType === 'video' ? 'video' : 'audio';
    const quality = media === 'video' ? $('bCap').value : state.bType;
    return { items: items.map(({ title, url, duration, platform }) => ({ title, url, duration, platform })), media, quality };
  }

  // ------------------------------------------------------------ action bar

  function updateActionBar() {
    const onDownload = state.view === 'download';
    const hasSingle = !!state.single;
    const hasBatch = !!state.batch;
    show($('actionBar'), onDownload && (hasSingle || hasBatch));
    const dl = $('downloadBtn');
    if (hasBatch) {
      const n = state.batch.items.filter((i) => i._sel).length;
      dl.textContent = state.downloading ? 'Downloading…' : `Download ${n}`;
      dl.disabled = state.downloading || n === 0;
      $('queueAddBtn').disabled = n === 0;
    } else {
      dl.textContent = state.downloading ? 'Downloading…' : 'Download';
      dl.disabled = state.downloading;
      $('queueAddBtn').disabled = false;
    }
  }

  // ------------------------------------------------------------ downloading

  $('downloadBtn').addEventListener('click', () => (state.batch ? startBatch() : startSingle()));

  // Android 10 and older: nothing can be saved without the storage permission.
  async function storageAllowed() {
    const r = await api.ensure_storage();
    if (r && r.success) return true;
    toast((r && r.error) || 'Storage permission is needed', 'error', 7000);
    return false;
  }

  const queueLabels = {};
  $('queueAddBtn').addEventListener('click', async () => {
    let added = 0;
    if (!(await storageAllowed())) return;
    if (state.single) {
      const d = state.single;
      const media = state.type;
      const quality = media === 'video' ? state.quality : state.audio;
      const res = await api.enqueue_download(d.webpage_url, media, quality, d.title || '', {
        clip_start: $('clipStart').value.trim(), clip_end: $('clipEnd').value.trim(),
        embed_subtitles: $('optSubs').checked, embed_metadata: $('optMeta').checked,
      }, d.thumbnail || '');
      if (res && res.error) { toast(res.error, 'error'); return; }
      // Show the job with the same quality name as the menu (e.g. "540p" for a vertical 540x960).
      const chip = $('qualityGrid').querySelector('.q.on b');
      if (res && res.job_id && chip) queueLabels[res.job_id] = chip.textContent;
      added = 1;
    } else if (state.batch) {
      const sel = batchSelection();
      for (const it of sel.items) {
        const res = await api.enqueue_download(it.url, sel.media, sel.quality, it.title || '', {}, '');
        if (res && res.success) added++;
      }
    }
    if (added) {
      toast(`Added ${added} to the queue`, 'success');
      resetResult();
      input.value = '';
      autoGrow();
      show($('emptyHint'), !state.downloading);
    }
  });

  function beginProgress(title, thumb) {
    state.downloading = true;
    state.paused = false;
    $('pTitle').textContent = title;
    lastPct = -1;
    $('pThumb').src = thumb || '';
    show($('pThumb'), !!thumb);
    $('pPct').textContent = '0%';
    $('pFill').style.width = '0%';
    $('pSpeed').textContent = $('pEta').textContent = $('pSize').textContent = '';
    $('pBatch').textContent = '';
    $('pauseBtn').textContent = 'Pause';
    $('progressCard').className = 'card downloading';
    show($('doneCard'), false);
    // While downloading, show only the progress (the options can't change any more).
    show($('resultCard'), false);
    show($('batchCard'), false);
    show($('actionBar'), false);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function endProgress(kept) {
    state.downloading = false;
    show($('progressCard'), false);
    // On cancel or failure, bring the options back so the user can try again.
    if (kept === 'single' && state.single) show($('resultCard'), true);
    if (kept === 'batch' && state.batch) show($('batchCard'), true);
    updateActionBar();
  }

  function qualityName(d, quality) {
    if (quality === 'fast') return 'Fast';
    const r = (d.resolutions || []).find((x) => String(x.height) === quality);
    return r ? shortSide(r) + 'p' : 'Best';
  }

  async function startSingle() {
    const d = state.single;
    if (!d || state.downloading || !(await storageAllowed()) || state.downloading) return;
    const media = state.type;
    const quality = media === 'video' ? state.quality : state.audio;
    beginProgress(d.title || 'Downloading…', d.thumbnail);
    let res;
    try {
      res = await api.download_single(
        d.webpage_url, media, quality, state.settings.download_dir || '', state.settings.turbo_enabled !== false,
        $('clipStart').value.trim(), $('clipEnd').value.trim(), $('optSubs').checked, $('optMeta').checked, null,
        // The engine writes the history entry itself, so it is there even if this page is closed.
        {
          title: d.title || '', platform: d.platform || 'Online Video', duration: d.duration || '--', thumbnail: d.thumbnail || '',
          format: media === 'audio' ? state.audio : `${qualityName(d, quality)} ${(state.settings.container || 'mp4').toUpperCase()}`,
        }
      );
    } catch (e) {
      res = { error: String(e) };
    }
    endProgress('single');
    if (res && res.cancelled) { toast('Download cancelled'); return; }
    if (!res || res.error || !res.success) {
      toast('Download failed: ' + ((res && res.error) || 'unknown error'), 'error', 6000);
      return;
    }
    state.lastFile = res.file_path || null;
    api.play_completion_sound();
    showDone(d.title || fileName(res.file_path), res.file_size, media, res.note);
    refreshHistoryCount();
    state.lastDismissedClip = d.webpage_url;
    resetResult();
    input.value = '';
    autoGrow();
  }

  async function startBatch() {
    if (!state.batch || state.downloading) return;
    const sel = batchSelection();
    if (!sel.items.length || !(await storageAllowed()) || state.downloading) return;
    beginProgress(`Item 1 of ${sel.items.length}`);
    let res;
    try {
      res = await api.download_bulk(sel.items, sel.media, sel.quality, state.settings.download_dir || '', state.settings.turbo_enabled !== false);
    } catch (e) {
      res = { error: String(e) };
    }
    endProgress('batch');
    if (!res || res.error) { toast('Download failed: ' + ((res && res.error) || 'unknown error'), 'error', 6000); return; }
    if (res.cancelled) { toast(`Cancelled after ${res.successful} of ${res.total}`); return; }
    api.play_completion_sound();
    const failed = (res.failed || []).length;
    state.lastFile = null;
    showDone(`${res.successful} of ${res.total} downloaded`, null, sel.media, failed ? `${failed} failed — try them again from a new list` : 'Saved in Download/Husnexa');
    resetResult();
    input.value = '';
    autoGrow();
    refreshHistoryCount();
  }

  function showDone(title, bytes, media, sub) {
    $('dTitle').textContent = title;
    $('dSub').textContent = sub || [bytes ? (bytes / 1048576).toFixed(1) + ' MB' : '', 'Download/Husnexa'].filter(Boolean).join(' · ');
    $('playBtn').textContent = media === 'audio' ? 'Play audio' : 'Play video';
    show($('playBtn'), !!state.lastFile);
    show($('doneCard'), true);
    show($('emptyHint'), false);
  }

  $('playBtn').addEventListener('click', async () => {
    const r = await api.play_file(state.lastFile);
    if (r && r.error) toast(r.error, 'error');
  });
  $('folderBtn').addEventListener('click', () => api.open_directory(''));
  $('newBtn').addEventListener('click', () => {
    show($('doneCard'), false);
    show($('emptyHint'), true);
    input.focus();
  });

  $('pauseBtn').addEventListener('click', async () => {
    if (!state.downloading) return;
    if (state.paused) {
      await api.resume_download();
      state.paused = false;
      $('pauseBtn').textContent = 'Pause';
      $('progressCard').className = 'card downloading';
    } else {
      await api.pause_download();
      state.paused = true;
      $('pauseBtn').textContent = 'Resume';
      $('progressCard').className = 'card paused';
      $('pSpeed').textContent = 'Paused';
    }
  });
  $('cancelBtn').addEventListener('click', async () => {
    if (!(await confirmSheet('Cancel this download? The unfinished file will be removed.', 'Cancel download'))) return;
    api.cancel_download();
  });

  // ---- pushed from the engine

  let lastPct = -1;
  window.update_progress = function (percent, speed, eta, downloaded, total, status) {
    if (state.queueActive && !state.downloading) return; // queue rows show their own progress
    if (!state.downloading) return;
    const p = Math.max(0, Math.min(100, Number(percent) || 0));
    if (Math.round(p) !== lastPct) {
      lastPct = Math.round(p);
      $('pPct').textContent = lastPct + '%';
    }
    $('pFill').style.width = p + '%';
    if (!state.paused) {
      $('pSpeed').textContent = speed && speed !== '-- MB/s' ? speed.trim() : '';
      $('pEta').textContent = eta && eta !== '--' ? 'ETA ' + eta.trim() : '';
    }
    $('pSize').textContent = downloaded && total ? `${downloaded} / ${total}` : (downloaded || '');
    if (status && state.single) $('pTitle').textContent = status === 'Downloading...' ? state.single.title : status;
    else if (status && !state.batch) $('pTitle').textContent = status;
    else if (status && state.batch) $('pSpeed').textContent = status.startsWith('Converting') ? 'Converting for all phones' : '';
  };

  window.update_bulk_progress = function (idx, total, title, status) {
    if (!state.downloading) return;
    if (status === 'downloading') {
      $('pTitle').textContent = title;
      $('pBatch').textContent = `Item ${idx} of ${total}`;
      $('pFill').style.width = '0%';
      $('pPct').textContent = '0%';
    } else if (status === 'error') {
      toast(`Couldn't download: ${title}`, 'error');
    }
  };

  // ------------------------------------------------------------ queue

  function queueLine(j) {
    let sub;
    if (j.status === 'downloading') sub = [j.converting ? 'Converting for all phones' : '', j.percent ? j.percent + '%' : (j.converting ? '' : 'Starting…'), j.speed, j.eta ? 'ETA ' + j.eta : ''].filter(Boolean).join(' · ');
    else if (j.status === 'queued') sub = 'Waiting';
    else if (j.status === 'done') sub = '✓ ' + (j.note || 'Saved');
    else if (j.status === 'cancelled') sub = 'Cancelled';
    else sub = j.error || 'Failed';
    const fmt = queueLabels[j.id] || (j.media_type === 'audio' ? j.quality : (j.quality === 'best' ? 'Best' : j.quality === 'fast' ? 'Fast' : j.quality.replace(/p$/, '') + 'p'));
    return `${fmt} · ${sub}`;
  }

  let queueShape = '';
  window.on_queue_update = function (jobs) {
    jobs = jobs || [];
    // Only progress changed: update that row and leave the buttons alone, so a tap is never lost.
    const shape = JSON.stringify(jobs.map((j) => [j.id, j.status, j.title]));
    if (shape === queueShape) {
      jobs.forEach((j, i) => {
        if (j.status !== 'downloading') return;
        const row = $('qList').children[i];
        row.querySelector('.item-sub').textContent = queueLine(j);
        row.querySelector('.mini-bar div').style.width = (Number(j.percent) || 0) + '%';
      });
      return;
    }
    queueShape = shape;
    const active = jobs.filter((j) => j.status === 'queued' || j.status === 'downloading');
    state.queueActive = jobs.some((j) => j.status === 'downloading');
    $('qBadge').textContent = active.length;
    show($('qBadge'), active.length > 0);
    $('qSummary').textContent = active.length ? `${active.length} waiting or downloading` : (jobs.length ? 'All done' : 'Nothing in the queue');
    show($('qClear'), jobs.some((j) => ['done', 'failed', 'cancelled'].includes(j.status)));
    show($('qEmpty'), jobs.length === 0);
    $('qList').innerHTML = jobs.map((j) => {
      const cls = j.status === 'failed' ? ' err' : j.status === 'done' ? ' okc' : '';
      const thumb = j.thumbnail ? `<img class="item-thumb" src="${esc(j.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<div class="item-thumb">${j.media_type === 'audio' ? '🎵' : '🎬'}</div>`;
      const btn = j.status === 'downloading'
        ? `<button class="item-btn" data-act="cancel" aria-label="Cancel">${ICON.x}</button>`
        : `<button class="item-btn" data-act="remove" data-id="${esc(j.id)}" aria-label="Remove">${ICON.trash}</button>`;
      return `<div class="item">${thumb}<div class="item-body">
          <div class="item-title">${esc(j.title || j.url)}</div>
          <div class="item-sub${cls}">${esc(queueLine(j))}</div>
          ${j.status === 'downloading' ? `<div class="mini-bar"><div style="width:${Number(j.percent) || 0}%"></div></div>` : ''}
        </div><div class="item-actions">${btn}</div></div>`;
    }).join('');

    for (const j of jobs) {
      if (state.announced.has(j.id)) continue;
      if (j.status === 'done') {
        state.announced.add(j.id);
        toast(`Saved: ${j.title || 'download'}`, 'success');
        api.play_completion_sound();
        refreshHistoryCount();
      } else if (j.status === 'failed') {
        state.announced.add(j.id);
        toast(`Failed: ${j.title || j.url}`, 'error');
      }
    }
  };
  $('qList').addEventListener('click', async (e) => {
    const b = e.target.closest('.item-btn');
    if (!b) return;
    if (b.dataset.act === 'remove') api.remove_queue_job(b.dataset.id);
    if (b.dataset.act === 'cancel' && (await confirmSheet('Cancel this download?', 'Cancel download'))) api.cancel_download();
  });
  $('qClear').addEventListener('click', () => api.clear_finished_queue_jobs());

  // ------------------------------------------------------------ history

  let historyCache = [];
  async function loadHistory() {
    historyCache = (await api.get_history()) || [];
    const n = historyCache.length;
    $('hSummary').textContent = n ? `${n} download${n === 1 ? '' : 's'}` : 'No downloads yet';
    show($('hClear'), historyCache.length > 0);
    show($('hEmpty'), historyCache.length === 0);
    $('hList').innerHTML = historyCache.map((h, i) => {
      const audio = /mp3|m4a|wav/i.test(h.format || '');
      const thumb = h.thumbnail ? `<img class="item-thumb" src="${esc(h.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<div class="item-thumb">${audio ? '🎵' : '🎬'}</div>`;
      const meta = h.file_exists === false ? 'File moved or deleted' : [h.format, h.size, h.ts ? new Date(h.ts).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : h.timestamp].filter(Boolean).join(' · ');
      return `<div class="item${h.file_exists === false ? ' missing' : ''}" data-i="${i}">${thumb}
        <div class="item-body"><div class="item-title">${esc(h.title)}</div><div class="item-sub">${esc(meta)}</div></div>
        <div class="item-actions">
          ${h.file_exists === false ? '' : `<button class="item-btn" data-act="play" aria-label="Play">${ICON.play}</button>`}
          <button class="item-btn" data-act="delete" aria-label="Remove">${ICON.trash}</button>
        </div></div>`;
    }).join('');
  }
  $('hList').addEventListener('click', async (e) => {
    const row = e.target.closest('.item');
    if (!row) return;
    const h = historyCache[+row.dataset.i];
    const b = e.target.closest('.item-btn');
    if (b && b.dataset.act === 'delete') {
      await api.delete_history_item(h.id || h.file_path);
      loadHistory();
      return;
    }
    if (h.file_exists === false) { toast('That file was moved or deleted'); return; }
    const r = await api.play_file(h.file_path);
    if (r && r.error) toast(r.error, 'error');
  });
  $('hClear').addEventListener('click', async () => {
    if (!(await confirmSheet('Clear the download list? Your files stay on the phone.', 'Clear'))) return;
    await api.clear_history();
    loadHistory();
  });
  async function refreshHistoryCount() { if (state.view === 'history') loadHistory(); }

  // ------------------------------------------------------------ settings

  function bindSetting(id, key) {
    $(id).addEventListener('change', () => {
      state.settings[key] = $(id).checked;
      api.save_settings({ [key]: $(id).checked });
    });
  }
  bindSetting('setTurbo', 'turbo_enabled');
  bindSetting('setSubs', 'embed_subtitles');
  bindSetting('setMeta', 'embed_metadata');
  bindSetting('setPlatformFolders', 'platform_folders');
  bindSetting('setAutoEngine', 'auto_update_engine');
  $('setAutoCookies').addEventListener('change', () => {
    state.settings.auto_cookies = $('setAutoCookies').checked;
    api.set_auto_cookies($('setAutoCookies').checked);
  });
  $('setOpenFolder').addEventListener('click', () => api.open_directory(''));

  function setContainer(c) {
    document.querySelectorAll('#containerSeg button').forEach((b) => b.classList.toggle('on', b.dataset.c === c));
  }
  document.querySelectorAll('#containerSeg button').forEach((b) => b.addEventListener('click', () => {
    state.settings.container = b.dataset.c;
    setContainer(b.dataset.c);
    api.save_settings({ container: b.dataset.c });
  }));

  async function loadSettingsView() {
    const s = state.settings;
    $('setTurbo').checked = s.turbo_enabled !== false;
    $('setSubs').checked = !!s.embed_subtitles;
    $('setMeta').checked = !!s.embed_metadata;
    $('setPlatformFolders').checked = !!s.platform_folders;
    $('setAutoEngine').checked = s.auto_update_engine !== false;
    $('setAutoCookies').checked = s.auto_cookies !== false;
    setContainer(s.container === 'mkv' ? 'mkv' : 'mp4');
    $('setFolder').textContent = (s.download_dir || '').replace(/^\/storage\/emulated\/0\//, '') || 'Download/Husnexa';
    loadSignIns();
  }

  // ---- sign-in

  async function loadSignIns() {
    const r = (await api.signin_list()) || {};
    $('signinList').innerHTML = (r.sites || []).map((s) => `
      <div class="setting-row signin-row">
        <span>${esc(s.label)}<small class="${s.signed_in ? 'ok' : ''}">${s.signed_in ? 'Signed in ✓' : 'Not signed in'}</small></span>
        <button class="btn small ${s.signed_in ? 'ghost' : 'primary'}" data-site="${esc(s.id)}" data-act="${s.signed_in ? 'out' : 'in'}">
          ${s.signed_in ? 'Sign out' : 'Sign in'}</button>
      </div>`).join('');
    $('setCookieState').textContent = r.imported ? 'Imported — used for sign-in' : 'Not imported (optional)';
    show($('setCookieOff'), !!r.imported);
  }
  $('signinList').addEventListener('click', async (e) => {
    const b = e.target.closest('button[data-site]');
    if (!b) return;
    const label = b.closest('.setting-row').querySelector('span').firstChild.textContent.trim();
    if (b.dataset.act === 'out') {
      if (!(await confirmSheet(`Sign out of ${label}? Private posts from it won't download until you sign in again.`, 'Sign out'))) return;
      await api.signin_out(b.dataset.site);
      toast(`Signed out of ${label}`);
    } else {
      const r = await api.signin_start(b.dataset.site);
      if (r && r.signed_in) {
        toast(`Signed in to ${label} ✓`, 'success');
        state.settings.cookie_browser = 'file';
        state.settings.auto_cookies = true;
        $('setAutoCookies').checked = true;
      } else if (r && r.error) toast(r.error, 'error');
      else toast(`Not signed in to ${label}`);
    }
    loadSignIns();
  });

  $('setCookieImport').addEventListener('click', async () => {
    const r = await api.import_cookies();
    if (r && r.success) { toast('cookies.txt imported', 'success'); state.settings.cookie_browser = 'file'; }
    else if (r && r.error && r.error !== 'No file chosen') toast(r.error, 'error');
    loadSignIns();
  });
  $('setCookieOff').addEventListener('click', async () => {
    await api.cookies_clear_imported();
    toast('Imported cookies.txt removed');
    loadSignIns();
  });

  $('setDiag').addEventListener('click', () => api.share_diagnostics());

  // ---- app self-update (APK build)

  let appUpdate = null;
  function applyAppUpdate(app, loud) {
    if (!app || !state.selfUpdate) return;
    appUpdate = app;
    if (app.error) { $('appUpdState').textContent = `Version ${app.current} · couldn't check`; if (loud) toast(app.error, 'error'); return; }
    if (app.update_available) {
      $('appUpdState').textContent = `Version ${app.current} → ${app.latest} available`;
      $('appUpdNotes').textContent = app.notes || '';
      show($('appUpdNotes'), !!app.notes);
      show($('appUpdInstall'), true);
      show($('settingsDot'), true);
      $('homeUpdateVer').textContent = `Husnexa ${app.latest} (you have ${app.current})`;
      show($('homeUpdate'), true);
      if (!loud) offerAppUpdate(app);
    } else {
      $('appUpdState').textContent = `Version ${app.current} · up to date`;
      show($('appUpdInstall'), false);
      show($('appUpdNotes'), false);
      show($('homeUpdate'), false);
      if (loud) toast('Husnexa is up to date', 'success');
    }
  }
  $('appUpdCheck').addEventListener('click', async () => {
    const b = $('appUpdCheck');
    b.disabled = true; b.textContent = 'Checking…';
    try { applyAppUpdate(await api.app_update_check(), true); }
    finally { b.disabled = false; b.textContent = 'Check'; }
  });
  window.update_app_progress = (pct, msg) => {
    $('appUpdFill').style.width = pct + '%';
    if (msg) $('appUpdState').textContent = msg;
  };
  // A new GitHub release was found at start-up: ask once per version, never during a download.
  function offerAppUpdate(app) {
    const key = 'hx_update_asked';
    if (state.downloading || localStorage.getItem(key) === app.latest) return;
    localStorage.setItem(key, app.latest);
    const notes = (app.notes || '').split('\n').map((l) => l.trim()).filter(Boolean).slice(0, 4).join('\n');
    confirmSheet(`Husnexa ${app.latest} is available (you have ${app.current}).${notes ? '\n\n' + notes : ''}`,
      'Update now', 'Later', false).then((yes) => {
      if (!yes) { toast('You can update any time in Settings → Updates'); return; }
      startAppUpdate();
    });
  }

  // Opens Settings at the update box, where the progress shows, and starts the download.
  function startAppUpdate() {
    go('settings');
    $('appUpdInstall').click();
    setTimeout(() => $('appUpdBar').scrollIntoView({ block: 'center' }), 250);
  }

  // The card on the main screen stays until the update is installed.
  $('homeUpdateBtn').addEventListener('click', () => {
    if (state.downloading || state.queueActive) { toast('A download is running. Update when it has finished.'); return; }
    startAppUpdate();
  });

  $('appUpdInstall').addEventListener('click', async () => {
    const b = $('appUpdInstall');
    b.disabled = true; b.textContent = 'Downloading…';
    show($('appUpdBar'), true);
    try {
      const d = await api.app_update_download();
      if (!d || !d.success) { toast((d && d.error) || 'Update download failed', 'error', 6000); return; }
      $('appUpdState').textContent = 'Downloaded — opening the installer…';
      const r = await api.app_update_install(d.file_path);
      if (r && r.error) toast(r.error, r.needs_permission ? '' : 'error', 7000);
      appUpdate = Object.assign({}, appUpdate, { file: d.file_path });
    } finally {
      b.disabled = false; b.textContent = 'Install';
      show($('appUpdBar'), false);
    }
  });

  $('setCheck').addEventListener('click', async () => {
    const btn = $('setCheck');
    btn.disabled = true;
    btn.textContent = 'Checking…';
    try { applyUpdateResult(await api.check_updates(), true); }
    finally { btn.disabled = false; btn.textContent = 'Check'; }
  });
  function applyUpdateResult(res, loud) {
    applyAppUpdate(res && res.app, loud);
    const y = (res && res.ytdlp) || {};
    const msg = $('setUpdateMsg');
    if (y.error) { if (loud) { msg.textContent = y.error; show(msg, true); } return; }
    if (y.update_available) {
      msg.textContent = `New version ${y.latest} is available. Updating keeps YouTube and other sites working.`;
      show(msg, true);
      show($('setUpdate'), true);
    } else if (loud) {
      msg.textContent = 'You have the newest version.';
      show(msg, true);
      show($('setUpdate'), false);
    }
  }
  window.onBackgroundUpdateCheck = (res) => {
    applyUpdateResult(res, false);
    const y = (res && res.ytdlp) || {};
    if (y.update_available && state.settings.auto_update_engine !== false) autoUpdateEngine(y.latest);
  };

  // Updates yt-dlp in the background once nothing is downloading, then restarts only the engine.
  let autoUpdating = false;
  async function autoUpdateEngine(latest) {
    if (autoUpdating) return;
    autoUpdating = true;
    try {
      let r;
      do {
        while (state.downloading || state.queueActive) await new Promise((done) => setTimeout(done, 15000));
        r = await api.update_ytdlp(); // refuses while anything is running
        if (r && r.busy) await new Promise((done) => setTimeout(done, 15000));
      } while (r && r.busy);
      if (r && r.success) {
        $('setYtdlp').textContent = 'Version ' + r.version;
        show($('setUpdate'), false);
        show($('setUpdateMsg'), false);
        toast(`Download engine updated to ${r.version}`, 'success');
      }
    } finally {
      autoUpdating = false;
    }
  }
  window.update_ytdlp_progress = (_p, m) => { if (m) { $('setUpdateMsg').textContent = m; show($('setUpdateMsg'), true); } };
  $('setUpdate').addEventListener('click', async () => {
    const btn = $('setUpdate');
    btn.disabled = true;
    btn.textContent = 'Updating…';
    const r = await api.update_ytdlp();
    if (r && r.success) {
      toast(`Engine updated to ${r.version}`, 'success');
      $('setYtdlp').textContent = 'Version ' + r.version;
      show(btn, false);
      show($('setUpdateMsg'), false);
    } else {
      toast(r && r.busy ? r.error : 'Update failed: ' + ((r && r.error) || 'unknown'), 'error');
      btn.disabled = false;
      btn.textContent = 'Update engine';
    }
  });

  // ------------------------------------------------------------ WhatsApp status saver

  const wa = { app: 'whatsapp', filter: 'all', items: [], loading: false, showHidden: false, hiddenCount: 0 };
  const HIDE_ICON = '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>';
  const SAVE_ICON = '<svg viewBox="0 0 24 24"><path d="M12 4v11m0 0-4-4m4 4 4-4M5 20h14"/></svg>';
  const DONE_ICON = '<svg viewBox="0 0 24 24"><path d="M5 12l5 5 9-10"/></svg>';

  document.querySelectorAll('#waSeg button').forEach((b) => b.addEventListener('click', () => {
    wa.app = b.dataset.app;
    document.querySelectorAll('#waSeg button').forEach((x) => x.classList.toggle('on', x === b));
    loadStatus();
  }));
  document.querySelectorAll('#waFilter button').forEach((b) => b.addEventListener('click', () => {
    wa.filter = b.dataset.f;
    document.querySelectorAll('#waFilter button').forEach((x) => x.classList.toggle('on', x === b));
    renderStatus();
  }));
  $('waRefresh').addEventListener('click', () => loadStatus(true));
  $('waOpenApp').addEventListener('click', async () => {
    const r = await api.status_open_app(wa.app);
    if (!r || !r.success) toast('Could not open WhatsApp', 'error');
  });
  $('waGrant').addEventListener('click', async () => {
    const r = await api.status_grant(wa.app);
    if (r && r.success) { toast('Access allowed', 'success'); loadStatus(); }
    else if (r && r.error && r.error !== 'cancelled') toast(r.error, 'error', 6000);
  });

  async function loadStatus(loud) {
    if (wa.loading) return;
    wa.loading = true;
    try {
      const st = (await api.status_state(wa.app)) || {};
      const label = st.label || 'WhatsApp';
      $('waOpenApp').textContent = 'Open ' + label;
      if (!st.granted) {
        // A dual/cloned WhatsApp may not be detected, so access can still be given by hand.
        $('waSetupTitle').textContent = st.installed === false
          ? `${label} not found on this phone`
          : `Save ${label} statuses`;
        show($('waSteps'), st.needs_picker !== false); // Android 10 and older only ask for a permission
        show($('waGrant'), true);
        show($('waOpenApp'), st.installed !== false);
        show($('waSetup'), true);
        show($('waReady'), false);
        show($('waBar'), false);
        return;
      }
      show($('waSetup'), false);
      show($('waReady'), true);
      const res = (await api.status_list(wa.app, wa.showHidden)) || {};
      if (res.error === 'no_access') { show($('waReady'), false); show($('waSetup'), true); return; }
      if (res.error) { toast(res.error, 'error'); return; }
      wa.items = res.items || [];
      wa.hiddenCount = res.hidden_count || 0;
      if (!wa.hiddenCount) wa.showHidden = false;
      renderStatus();
      if (loud) toast(`${wa.items.length} statuses`);
    } finally {
      wa.loading = false;
    }
  }

  function visibleStatuses() {
    return wa.items.filter((s) => wa.filter === 'all' || (wa.filter === 'video') === !!s.video);
  }

  function renderStatus() {
    const list = visibleStatuses();
    show($('waEmpty'), list.length === 0);
    $('waEmpty').textContent = wa.hiddenCount && !wa.showHidden
      ? 'All cleared. New statuses you watch in WhatsApp will show up here.'
      : 'No statuses here yet. Open WhatsApp, watch some statuses, then come back — they show up for 24 hours.';
    $('waGrid').innerHTML = list.map((s) => `
      <div class="tile${s.saved ? ' saved' : ''}${s.hidden ? ' is-hidden' : ''}" data-key="${esc(s.key)}">
        <img src="${esc(s.thumb)}" alt="" loading="lazy">
        ${s.video ? '<span class="play">▶ Video</span>' : ''}
        ${s.hidden ? '' : `<button class="hide" data-act="hide" aria-label="Clear from list">${HIDE_ICON}</button>`}
        <button class="save" data-act="save" aria-label="Save">${s.saved ? DONE_ICON : SAVE_ICON}</button>
      </div>`).join('');
    show($('waCleared'), wa.hiddenCount > 0);
    $('waClearedText').textContent = wa.showHidden
      ? `Showing ${wa.hiddenCount} cleared`
      : `${wa.hiddenCount} cleared`;
    $('waShowCleared').textContent = wa.showHidden ? 'Hide' : 'Show';
    show($('waRestore'), wa.showHidden);
    $('waClear').disabled = !list.some((s) => !s.hidden);
    const unsaved = list.filter((s) => !s.saved).length;
    show($('waBar'), state.view === 'status' && list.length > 0);
    $('waSaveAll').textContent = unsaved ? `Save all (${unsaved})` : 'All saved ✓';
    $('waSaveAll').disabled = unsaved === 0;
  }

  async function saveStatuses(keys) {
    if (!keys.length) return;
    const r = (await api.status_save(keys)) || {};
    if (r.saved) {
      wa.items.forEach((s) => { if (keys.includes(s.key)) s.saved = true; });
      renderStatus();
      toast(r.saved === 1 ? 'Saved to Download/Husnexa/Status' : `Saved ${r.saved} statuses`, 'success');
    }
    if (r.error) toast(r.error, 'error');
  }

  $('waGrid').addEventListener('click', (e) => {
    const tile = e.target.closest('.tile');
    if (!tile) return;
    if (e.target.closest('[data-act=save]')) { saveStatuses([tile.dataset.key]); return; }
    if (e.target.closest('[data-act=hide]')) { hideStatuses([tile.dataset.key]); return; }
    api.status_open(tile.dataset.key);
  });

  // "Clear" only hides statuses in this app; WhatsApp keeps (and later deletes) its own files.
  async function hideStatuses(keys) {
    if (!keys.length) return;
    await api.status_hide(wa.app, keys);
    await loadStatus();
  }
  $('waClear').addEventListener('click', async () => {
    const keys = visibleStatuses().filter((s) => !s.hidden).map((s) => s.key);
    if (!keys.length) return;
    const ok = await confirmSheet(
      `Clear ${keys.length} status${keys.length === 1 ? '' : 'es'} from this list? Saved files stay saved, and new statuses will still show up.`,
      'Clear');
    if (!ok) return;
    await hideStatuses(keys);
    toast(`Cleared ${keys.length}`, 'success');
  });
  $('waShowCleared').addEventListener('click', () => { wa.showHidden = !wa.showHidden; loadStatus(); });
  $('waRestore').addEventListener('click', async () => {
    await api.status_unhide_all(wa.app);
    wa.showHidden = false;
    await loadStatus();
    toast('Restored');
  });
  $('waSaveAll').addEventListener('click', () => saveStatuses(visibleStatuses().filter((s) => !s.saved).map((s) => s.key)));

  // ------------------------------------------------------------ shared links & start-up

  window.addEventListener('hxshare', (e) => {
    go('download');
    input.value = e.detail;
    autoGrow();
    show($('clipChip'), false);
    analyze();
  });

  async function refreshQueue() {
    try { window.on_queue_update(await api.get_queue()); } catch (e) {}
  }
  window.addEventListener('hxengineready', refreshQueue);

  window.addEventListener('pywebviewready', async () => {
    state.ready = true;
    try {
      state.settings = (await api.get_settings()) || {};
      applyTheme(state.settings.theme === 'dark' ? 'dark' : 'light');
    } catch (e) {}
    try {
      const v = await api.get_versions();
      if (v) {
        $('setYtdlp').textContent = v.ytdlp_version ? 'Version ' + v.ytdlp_version : '—';
        $('appVersion').textContent = v.app_version ? 'v' + v.app_version : '';
        state.selfUpdate = !!v.self_update;
        show($('appUpdateBox'), state.selfUpdate);
        $('appUpdState').textContent = 'Version ' + (v.app_version || '');
      }
    } catch (e) {}
    refreshQueue();
    checkClipboard();
    setTimeout(() => api.check_updates_async(), 4000);
  });

  autoGrow();
})();
