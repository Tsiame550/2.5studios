// 2.5 Studios front-end: audition player (one shared <audio>), favourites, cart and live Discover filtering.
(() => {
  const audio = new Audio();
  audio.preload = 'none';
  const BARS = 72;
  const body = document.body;
  const csrf = () => (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  const favs = new Set((body.dataset.favs || '').split(',').filter(Boolean).map(Number));
  const peakCache = new Map();      // src -> { peaks, duration }
  const players = [];
  let dock;
  let inline;
  let curSrc = '';
  let recordedPreview = null;
  let previewAttempt = null;
  let activeSearch = null;
  const heardPreviews = new Map();
  let retryCount = 0;
  let pendingSeek = null;           // 0..1, applied once metadata is in

  const fmt = (t) => {
    if (!isFinite(t) || t < 0) t = 0;
    return `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
  };
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
  };

  /* ---------- aggregate listening metrics ---------- */
  const utcDay = () => new Date().toISOString().slice(0, 10);
  const sendMetric = (event) => {
    fetch('/listening-metrics', {
      method: 'POST',
      body: new URLSearchParams({ csrf_token: csrf(), event }),
      keepalive: true,
    }).catch(() => { /* Metrics never interrupt playback. */ });
  };
  const observeSearch = (results, query) => {
    const total = results?.querySelector('[data-total]');
    if (!total || !query?.trim()) { activeSearch = null; return; }
    const normalized = query.trim().split(/\s+/).join(' ').slice(0, 80).trimEnd();
    const day = utcDay();
    if (activeSearch?.query !== normalized || activeSearch.day !== day) {
      activeSearch = { query: normalized, day, converted: false };
      sendMetric(Number(total.dataset.total) > 0 ? 'search' : 'search_empty');
    }
    activeSearch.previews = new Set([...results.querySelectorAll('.play-btn[data-src]')].map((button) => Number(button.dataset.pid)));
  };

  const measurePreviewStart = () => {
    if (!previewAttempt || previewAttempt.started) return;
    previewAttempt.started = true;
    sendMetric('preview_started');
    const day = utcDay();
    const search = previewAttempt.search;
    if (search && search.day === day && !search.converted) {
      search.converted = true;
      sendMetric('search_converted');
    }
    const pid = dock.track.pid;
    if (heardPreviews.size >= 100 && !heardPreviews.has(pid)) heardPreviews.delete(heardPreviews.keys().next().value);
    heardPreviews.set(pid, day);
  };

  /* ---------- volume ---------- */
  let volume = parseFloat(store.get('ap-volume'));
  if (!(volume >= 0 && volume <= 1)) volume = 0.8;
  let muted = store.get('ap-muted') === '1';
  const applyVolume = () => {
    audio.volume = volume;
    audio.muted = muted;
    players.forEach((p) => p.showVolume());
  };

  /* ---------- real waveform from the preview file ---------- */
  const decodePeaks = async (src) => {
    if (peakCache.has(src)) return peakCache.get(src);
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    try {
      // ?peaks=1 keeps this download out of the seller's play counts.
      const res = await fetch(src + (src.includes('?') ? '&' : '?') + 'peaks=1');
      if (!res.ok) throw new Error('fetch failed');
      const ctx = new Ctx();
      const buf = await ctx.decodeAudioData(await res.arrayBuffer());
      if (ctx.close) ctx.close();
      const data = buf.getChannelData(0);
      const size = Math.max(1, Math.floor(data.length / BARS));
      const stride = Math.max(1, Math.floor(size / 200));
      const raw = [];
      for (let i = 0; i < BARS; i++) {
        let m = 0;
        for (let j = i * size; j < Math.min(data.length, (i + 1) * size); j += stride) m = Math.max(m, Math.abs(data[j]));
        raw.push(m);
      }
      const top = Math.max(...raw) || 1;
      const out = { peaks: raw.map((v) => Math.max(7, Math.round(100 * Math.pow(v / top, 0.8)))), duration: buf.duration };
      peakCache.set(src, out);
      return out;
    } catch (e) {
      return null;
    }
  };

  /* ---------- one player UI (the dock, or the inline one on a product page) ---------- */
  class Player {
    constructor(el) {
      this.el = el;
      el._ap = this;
      this.track = null;
      this.isDock = el.dataset.ap === 'dock';
      const q = (s) => el.querySelector(s);
      this.playBtn = q('[data-ap-play]');
      this.wave = q('[data-ap-wave]');
      this.cur = q('[data-ap-cur]');
      this.dur = q('[data-ap-dur]');
      this.range = q('[data-ap-volume]');
      this.mute = q('[data-ap-mute]');
      this.heart = q('[data-fav]');
      this.cover = q('[data-ap-cover]');
      this.titleEl = q('[data-ap-title]');
      this.byEl = q('[data-ap-by]');
      this.status = q('[data-ap-status]');
      this.bars = [];
      players.push(this);

      this.playBtn.addEventListener('click', () => toggle(this));
      if (this.range) this.range.addEventListener('input', () => { volume = +this.range.value; muted = volume === 0; store.set('ap-volume', volume); store.set('ap-muted', muted ? '1' : '0'); applyVolume(); });
      if (this.mute) this.mute.addEventListener('click', () => { muted = !muted; if (!muted && volume === 0) volume = 0.6; store.set('ap-muted', muted ? '1' : '0'); applyVolume(); });
      const close = q('[data-ap-close]');
      if (close) close.addEventListener('click', () => this.close());
      this.wireWave();
      this.showVolume();
    }
    close() {
      audio.pause();
      audio.removeAttribute('src');
      audio.load();
      curSrc = '';
      recordedPreview = null;
      previewAttempt = null;
      pendingSeek = null;
      inline?.resetProgress();
      this.el.hidden = true;
      body.classList.remove('dock-open');
      this.resetProgress();
      if (queueFeedback) queueFeedback.textContent = '';
      syncTransport();
    }
    open() { this.el.hidden = false; body.classList.add('dock-open'); fitDock(); }
    setTrack(track) {
      this.track = track;
      this.drawPeaks(track.peaks);
      this.resetProgress();
      this.dur.textContent = '0:00';
      if (this.isDock) {
        this.titleEl.textContent = track.title || '';
        this.titleEl.href = track.url || '#';
        this.byEl.textContent = track.seller ? `by ${track.seller}` : '';
        this.cover.href = track.url || '#';
        this.cover.style.backgroundImage = track.bg || '';
      }
      this.showFav();
    }
    drawPeaks(peaks) {
      const list = peaks && peaks.length ? peaks : new Array(BARS).fill(30);
      const frag = document.createDocumentFragment();
      this.bars = [];
      for (let i = 0; i < BARS; i++) {
        const el = document.createElement('i');
        el.style.setProperty('--h', `${list[Math.floor((i / BARS) * list.length)]}%`);
        frag.appendChild(el);
        this.bars.push(el);
      }
      this.wave.replaceChildren(frag);
    }
    paint(f) {
      const upto = Math.round(f * this.bars.length);
      this.bars.forEach((b, i) => b.classList.toggle('played', i < upto));
      this.wave.setAttribute('aria-valuenow', String(Math.round(f * 100)));
    }
    resetProgress() {
      this.setPlaying(false);
      this.paint(0);
      this.cur.textContent = '0:00';
      this.wave.setAttribute('aria-valuetext', '0:00');
      this.showStatus('');
    }
    showProgress() {
      if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
      const current = fmt(audio.currentTime);
      const duration = fmt(audio.duration);
      this.paint(audio.currentTime / audio.duration);
      this.cur.textContent = current;
      this.dur.textContent = duration;
      this.wave.setAttribute('aria-valuetext', `${current} of ${duration}`);
    }
    showStatus(message) {
      this.status.textContent = message;
    }
    setPlaying(on) {
      this.playBtn.classList.toggle('is-playing', on);
      this.playBtn.setAttribute('aria-pressed', String(on));
      this.playBtn.setAttribute('aria-label', on ? 'Pause preview' : 'Play preview');
    }
    showVolume() {
      if (this.range) this.range.value = muted ? 0 : volume;
      if (this.mute) {
        this.mute.setAttribute('aria-pressed', String(muted));
        this.mute.setAttribute('aria-label', muted ? 'Unmute' : 'Mute');
        this.mute.closest('.ap-vol').classList.toggle('is-muted', muted || volume === 0);
      }
    }
    pid() { return this.track ? String(this.track.pid) : (this.el.dataset.pid || ''); }
    showFav() {
      if (!this.heart) return;
      const on = favs.has(Number(this.pid()));
      this.heart.setAttribute('aria-pressed', String(on));
      this.heart.setAttribute('aria-label', on ? 'Remove from favourites' : 'Add to favourites');
    }
    wireWave() {
      const at = (e) => {
        const box = this.wave.getBoundingClientRect();
        return Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
      };
      let down = false;
      this.wave.addEventListener('pointerdown', (e) => {
        if (!this.track) return;
        down = true;
        this.wave.setPointerCapture(e.pointerId);
        seek(this, at(e));
      });
      this.wave.addEventListener('pointermove', (e) => { if (down) seek(this, at(e)); });
      const up = () => { down = false; };
      this.wave.addEventListener('pointerup', up);
      this.wave.addEventListener('pointercancel', up);
      this.wave.addEventListener('keydown', (e) => {
        if (!this.track) return;
        const live = this.track.src === curSrc && audio.duration;
        const step = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5 }[e.key];
        if (step !== undefined) {
          e.preventDefault();
          if (live) audio.currentTime = Math.min(audio.duration, Math.max(0, audio.currentTime + step));
        } else if (e.key === 'Home' || e.key === 'End') {
          e.preventDefault();
          if (live) audio.currentTime = e.key === 'Home' ? 0 : Math.max(0, audio.duration - 0.1);
        } else if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault();
          toggle(this);
        }
      });
    }
  }

  /* ---------- transport ---------- */
  const isPlaying = () => !!curSrc && !audio.paused && !audio.error && !audio.ended;
  const currentPlayers = () => players.filter((player) => curSrc && player.track?.src === curSrc);
  const syncButtons = () => {
    players.forEach((player) => player.setPlaying(isPlaying() && player.track?.src === curSrc));
    document.querySelectorAll('.play-btn[data-src]').forEach((b) => {
      const on = isPlaying() && b.dataset.src === curSrc;
      b.classList.toggle('is-playing', on);
      b.setAttribute('aria-pressed', String(on));
      b.setAttribute('aria-label', `${on ? 'Pause' : 'Play'} preview of ${b.dataset.title}`);
      const card = b.closest('.card, .trend');
      if (card) card.classList.toggle('is-playing', on);   // ring + equalizer on the cover
    });
  };

  const playbackStatus = (message) => {
    currentPlayers().forEach((player) => player.showStatus(message));
    if (queueFeedback) queueFeedback.textContent = message && dock?.track ? `${dock.track.title}: ${message}` : '';
  };

  const showPlaybackError = () => {
    if (previewAttempt && !previewAttempt.failed) {
      previewAttempt.failed = true;
      sendMetric('preview_failed');
    }
    playbackStatus('Preview unavailable. Try playing again.');
    syncButtons();
    syncQueuePlayback();
  };

  const play = () => {
    const src = curSrc;
    if (!previewAttempt || previewAttempt.failed || audio.error) {
      const search = activeSearch?.previews.has(dock.track.pid) ? activeSearch : null;
      previewAttempt = { search, started: false, failed: false };
      sendMetric('preview_attempt');
    }
    const attempt = previewAttempt;
    playbackStatus('');
    if (audio.error) {
      // Use a fresh resource URL so the browser doesn't cache a failed load.
      const retryUrl = new URL(src, location.href);
      retryUrl.searchParams.set('retry', String(++retryCount));
      audio.src = retryUrl.href;
    }
    audio.play().catch((error) => {
      if (error.name !== 'AbortError' && previewAttempt === attempt) showPlaybackError();
    });
  };

  const loadWaveform = async (player, track) => {
    const decoded = await decodePeaks(track.src);
    if (!decoded || !player.el.isConnected || player.track !== track) return;
    player.drawPeaks(decoded.peaks);
    player.dur.textContent = fmt(decoded.duration);
    if (curSrc === track.src) player.showProgress();
  };

  const startTrack = (track, seekTo = null) => {
    if (!dock) return;
    pendingSeek = seekTo;
    if (curSrc !== track.src) {
      playbackStatus('');
      inline?.resetProgress();
      curSrc = track.src;
      recordedPreview = null;
      previewAttempt = null;
      dock.setTrack(track);
      audio.src = track.src;
      loadWaveform(dock, track);
    }
    if (seekTo !== null && audio.duration) {
      audio.currentTime = seekTo * audio.duration;
      pendingSeek = null;
    }
    dock.open();
    play();
    syncTransport();
  };

  const toggle = (player) => {
    if (!player.track) return;
    if (curSrc === player.track.src && isPlaying()) audio.pause();
    else startTrack(player.track);
  };

  const seek = (player, f) => {
    if (curSrc !== player.track.src) { startTrack(player.track, f); return; }
    if (audio.duration) audio.currentTime = f * audio.duration; else pendingSeek = f;
  };

  audio.addEventListener('error', () => { if (curSrc && audio.error) showPlaybackError(); });
  audio.addEventListener('play', syncAfterAudioChange);
  audio.addEventListener('pause', syncAfterAudioChange);
  audio.addEventListener('playing', () => {
    if (!isPlaying() || audio.readyState < 2 || !dock?.track?.pid) return;
    measurePreviewStart();
    if (recordedPreview || body.dataset.loggedIn !== '1') return;
    const attempt = {};
    recordedPreview = attempt;
    const pid = dock.track.pid;
    fetch(`/product/${pid}/preview-played`, {
      method: 'POST',
      body: new URLSearchParams({ csrf_token: csrf() }),
      keepalive: true,
    }).then((response) => {
      if (!response.ok) throw new Error('Preview history unavailable');
      refreshHubShelf('recent');
    }).catch(() => {
      if (recordedPreview === attempt) recordedPreview = null;
    });
  });
  audio.addEventListener('ended', () => {
    if (!curSrc) return;
    recordedPreview = null;
    previewAttempt = null;
    const next = queue.length ? neighbour(1) : null;
    if (next) { startTrack(next); return; }
    audio.currentTime = 0;
    currentPlayers().forEach((player) => player.showProgress());
    syncAfterAudioChange();
  });
  audio.addEventListener('loadedmetadata', () => {
    if (!curSrc) return;
    if (pendingSeek != null && audio.duration) {
      audio.currentTime = pendingSeek * audio.duration;
      pendingSeek = null;
    }
    currentPlayers().forEach((player) => player.showProgress());
  });
  audio.addEventListener('timeupdate', () => currentPlayers().forEach((player) => player.showProgress()));

  function syncAfterAudioChange() {
    syncButtons();
    syncQueuePlayback();
  }

  /* ---------- listening hub shelves ---------- */
  const hubRequests = new WeakMap();
  const refreshHubShelf = async (section) => {
    const shelf = document.querySelector(`[data-hub-shelf="${section}"]`);
    if (!shelf) return;
    hubRequests.get(shelf)?.abort();
    const request = new AbortController();
    hubRequests.set(shelf, request);
    try {
      const response = await fetch(`/favorites?section=${section}`, { signal: request.signal, cache: 'no-store' });
      if (!response.ok || response.redirected) return;
      const html = await response.text();
      if (request.signal.aborted || !shelf.isConnected) return;
      const active = document.activeElement;
      const focusedCard = shelf.contains(active) && active.closest('.card');
      const pid = focusedCard && focusedCard.querySelector('[data-pid]')?.dataset.pid;
      const selector = ['.play-btn', '[data-fav]', '[data-queue-add]', '.card-title a']
        .find((candidate) => active?.matches(candidate));
      const scroll = shelf.querySelector('.grid-row')?.scrollLeft || 0;
      shelf.innerHTML = html;
      const grid = shelf.querySelector('.grid-row');
      if (grid) grid.scrollLeft = scroll;
      syncFavs();
      syncPreviews();
      if (focusedCard && pid) {
        const card = shelf.querySelector(`[data-pid="${CSS.escape(pid)}"]`)?.closest('.card');
        const focus = (selector && card?.querySelector(selector)) || shelf.previousElementSibling;
        focus?.focus({ preventScroll: true });
      }
    } catch (error) { /* A later play or save can refresh the shelf again. */ }
  };

  /* ---------- favourites ---------- */
  const pendingFavs = new Set();
  const syncFavs = () => {
    players.forEach((p) => p.showFav());
    document.querySelectorAll('.fav-btn[data-pid]').forEach((b) => {
      const on = favs.has(Number(b.dataset.pid));
      b.setAttribute('aria-pressed', String(on));
      b.setAttribute('aria-label', on ? 'Remove from favourites' : 'Add to favourites');
    });
  };

  const toggleFav = async (btn) => {
    const holder = btn.closest('[data-ap]');
    const pid = Number(btn.dataset.pid || (holder && holder._ap && holder._ap.pid()));
    if (!pid || pendingFavs.has(pid)) return;
    pendingFavs.add(pid);
    const was = favs.has(pid);
    const heardOn = heardPreviews.get(pid);
    if (was) favs.delete(pid); else favs.add(pid);
    syncFavs();
    btn.disabled = true;
    try {
      const body2 = new FormData();
      body2.set('csrf_token', csrf());
      body2.set('next', location.pathname + location.search);
      const res = await fetch(`/product/${pid}/favorite`, { method: 'POST', body: body2, headers: { 'X-Requested-With': 'fetch' } });
      if (res.status === 401) { const d = await res.json(); location.href = d.login; return; }
      if (!res.ok) throw new Error('bad response');
      const data = await res.json();
      if (data.favorited) {
        favs.add(pid);
        if (!was && heardOn === utcDay()) {
          heardPreviews.delete(pid);
          sendMetric('saved_after_preview');
        }
      } else favs.delete(pid);
      refreshHubShelf('saved');
    } catch (e) {
      if (was) favs.add(pid); else favs.delete(pid);   // roll back
    } finally {
      pendingFavs.delete(pid);
      btn.disabled = false;
      syncFavs();
    }
  };

  const trackFrom = (el) => {
    const { src, pid, title, seller, url, bg } = el.dataset;
    let peaks;
    try { peaks = JSON.parse(el.dataset.peaks || '[]'); } catch (err) { peaks = []; }
    return { src, pid: Number(pid), title, seller, url, bg, peaks };
  };

  /* ---------- preview queue ---------- */
  const queueDialog = document.querySelector('#preview-queue');
  const queueList = queueDialog?.querySelector('[data-queue-list]');
  const queueFeedback = queueDialog?.querySelector('[data-queue-feedback]');
  const queueNotice = document.querySelector('[data-queue-announcement]');
  const queueRow = queueDialog?.querySelector('[data-queue-row]');
  const queueLimit = 100;
  const queueKey = 'studios-preview-queue';
  let queue = [];
  try {
    const saved = JSON.parse(sessionStorage.getItem(queueKey) || '[]');
    const local = (value) => typeof value === 'string' && /^\/(?![/\\])/.test(value);
    if (Array.isArray(saved)) {
      queue = saved.filter((track) => track && local(track.src) && local(track.url)
        && Number.isInteger(track.pid) && typeof track.title === 'string').slice(0, queueLimit);
    }
  } catch (err) { /* The queue still works when storage is unavailable. */ }

  const queueControls = () => document.querySelectorAll('[data-queue-add], [data-queue-open]');
  const queueSource = (button) => button.closest('[data-ap="inline"]') || button.closest('.card')?.querySelector('.play-btn[data-src]');
  const visiblePreviews = () => {
    const tracks = new Map();
    document.querySelectorAll('main[data-listening-page] #results .play-btn[data-src]').forEach((button) => {
      if (!tracks.has(button.dataset.src)) tracks.set(button.dataset.src, button);
    });
    return [...tracks.values()];
  };
  const neighbour = (direction) => {
    if (queue.length) {
      const index = queue.findIndex((track) => track.src === curSrc);
      return queue[index + direction];
    }
    const previews = visiblePreviews();
    const index = previews.findIndex((button) => button.dataset.src === curSrc);
    const button = previews[index + direction];
    return button && trackFrom(button);
  };

  function syncQueuePlayback() {
    queueList?.querySelectorAll('.queue-row').forEach((row, index) => {
      const track = queue[index];
      const current = track.src === curSrc;
      row.classList.toggle('is-current', current);
      if (current) row.setAttribute('aria-current', 'true');
      else row.removeAttribute('aria-current');
      const on = current && isPlaying();
      const button = row.querySelector('[data-queue-action="play"]');
      button.classList.toggle('is-playing', on);
      button.setAttribute('aria-label', `${on ? 'Pause' : 'Play'} ${track.title}`);
    });
  }

  const syncTransport = () => {
    dock?.el.querySelectorAll('[data-ap-skip]').forEach((button) => {
      button.hidden = false;
      button.disabled = !neighbour(Number(button.dataset.apSkip));
    });
    syncAfterAudioChange();
  };
  const syncQueueControls = () => {
    if (!queueDialog?.showModal) return;
    queueControls().forEach((button) => {
      button.hidden = false;
      if (button.hasAttribute('data-queue-open')) {
        button.querySelector('[data-queue-count]').textContent = queue.length ? ` (${queue.length})` : '';
        return;
      }
      const source = queueSource(button);
      if (!source) return;
      const queued = queue.some((track) => track.pid === Number(source.dataset.pid));
      const label = queued ? 'Remove from queue' : 'Add to queue';
      button.setAttribute('aria-pressed', String(queued));
      button.setAttribute('aria-label', queued ? `Remove ${source.dataset.title} from queue` : `Add ${source.dataset.title} to queue`);
      button.title = label;
      button.querySelector('span').textContent = queued ? 'Queued' : label;
    });
  };

  const renderQueue = () => {
    if (!queueList) return;
    const rows = queue.map((track, index) => {
      const row = queueRow.content.firstElementChild.cloneNode(true);
      row.dataset.index = index;
      row.querySelector('[data-queue-title]').textContent = track.title;
      row.querySelector('[data-queue-artist]').textContent = track.seller || '';
      const up = row.querySelector('[data-queue-action="up"]');
      const down = row.querySelector('[data-queue-action="down"]');
      up.disabled = index === 0;
      down.disabled = index === queue.length - 1;
      up.setAttribute('aria-label', `Move ${track.title} up`);
      down.setAttribute('aria-label', `Move ${track.title} down`);
      row.querySelector('[data-queue-action="remove"]').setAttribute('aria-label', `Remove ${track.title}`);
      return row;
    });
    queueList.replaceChildren(...rows);
    queueDialog.querySelector('[data-queue-empty]').hidden = !!queue.length;
    syncQueuePlayback();
  };

  const queueChanged = (message) => {
    try { sessionStorage.setItem(queueKey, JSON.stringify(queue)); } catch (err) { /* Keep the in-memory queue. */ }
    (queueDialog.open ? queueFeedback : queueNotice).textContent = message;
    syncQueueControls();
    renderQueue();
    syncTransport();
  };

  queueList?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-queue-action]');
    if (!button) return;
    const index = Number(button.closest('.queue-row').dataset.index);
    const track = queue[index];
    const action = button.dataset.queueAction;
    if (action === 'play') {
      if (track.src === curSrc && isPlaying()) audio.pause();
      else startTrack(track);
      return;
    }
    queue.splice(index, 1);
    let focusIndex = Math.min(index, queue.length - 1);
    if (action !== 'remove') {
      focusIndex = index + (action === 'up' ? -1 : 1);
      queue.splice(focusIndex, 0, track);
    }
    queueChanged(action === 'remove' ? `Removed ${track.title} from the queue.` : `Moved ${track.title} to position ${focusIndex + 1}.`);
    const row = queueList.children[focusIndex];
    const target = row?.querySelector(`[data-queue-action="${action}"]`);
    const focus = target && !target.disabled ? target : row?.querySelector('[data-queue-action="play"]');
    (focus || queueDialog.querySelector('[autofocus]')).focus();
  });

  document.addEventListener('click', (e) => {
    const heart = e.target.closest('[data-fav]');
    if (heart) { e.preventDefault(); toggleFav(heart); return; }
    const button = e.target.closest('.play-btn[data-src]');
    if (button) {
      const track = trackFrom(button);
      if (track.src === curSrc && isPlaying()) audio.pause();
      else startTrack(track);
      return;
    }
    const skip = e.target.closest('[data-ap-skip]');
    if (skip) {
      const track = neighbour(Number(skip.dataset.apSkip));
      if (track) startTrack(track);
      return;
    }
    if (e.target.closest('[data-queue-open]')) {
      renderQueue();
      queueDialog.showModal();
      return;
    }
    const add = e.target.closest('[data-queue-add]');
    const source = add && queueSource(add);
    if (source) {
      const track = trackFrom(source);
      const index = queue.findIndex((item) => item.pid === track.pid);
      if (index !== -1) {
        queue.splice(index, 1);
        queueChanged(`Removed ${track.title} from the queue.`);
      } else if (queue.length < queueLimit) {
        queue.push(track);
        queueChanged(`Added ${track.title} to the queue.`);
      } else {
        queueNotice.textContent = 'Your queue is full. Remove a preview to add another.';
      }
      return;
    }
    if (e.target.closest('[data-play-something]')) {
      const idle = visiblePreviews().filter((preview) => preview.dataset.src !== curSrc);
      const preview = idle[Math.floor(Math.random() * idle.length)];
      if (!preview) return;
      preview.click();
      const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      preview.closest('.card, .trend')?.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' });
    }
  });

  // Keep the dock above the mobile tab bar.
  const fitDock = () => {
    const bar = document.querySelector('.sidebar');
    const h = bar && getComputedStyle(bar).position === 'fixed' ? bar.offsetHeight : 0;
    document.documentElement.style.setProperty('--tabbar-h', `${h}px`);
  };
  window.addEventListener('resize', fitDock);

  const mountPlayers = () => {
    if (!dock) {
      const el = document.querySelector('[data-ap="dock"]');
      if (el) dock = new Player(el);
    }
    if (inline) players.splice(players.indexOf(inline), 1);
    const el = document.querySelector('[data-ap="inline"]');
    inline = el ? new Player(el) : null;
    if (inline) {
      const track = trackFrom(el);
      inline.setTrack(track);
      loadWaveform(inline, track);
      if (curSrc === track.src) {
        inline.showProgress();
        inline.showStatus(dock.status.textContent);
      }
    }
    applyVolume();
    fitDock();
  };

  const syncPreviews = () => {
    const noPreviews = !visiblePreviews().length;
    document.querySelectorAll('[data-play-something]').forEach((button) => { button.hidden = noPreviews; });
    syncQueueControls();
    syncTransport();
  };

  /* ---------- follow creators ---------- */
  document.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-follow]');
    if (!btn) return;
    e.preventDefault();
    const name = btn.dataset.follow;
    const same = document.querySelectorAll(`[data-follow="${CSS.escape(name)}"]`);
    same.forEach((b) => { b.disabled = true; });
    try {
      const fd = new FormData();
      fd.set('csrf_token', csrf());
      const res = await fetch(`/u/${encodeURIComponent(name)}/follow`, { method: 'POST', body: fd, headers: { 'X-Requested-With': 'fetch' } });
      if (res.status === 401) { const d = await res.json(); location.href = d.login; return; }
      if (!res.ok) throw new Error('bad response');
      const d = await res.json();
      same.forEach((b) => { b.classList.toggle('is-on', d.following); b.setAttribute('aria-pressed', String(d.following)); });
      document.querySelectorAll(`[data-follower-count="${CSS.escape(name)}"]`).forEach((el) => {
        el.textContent = d.followers;
        const word = el.nextElementSibling;
        if (word && word.hasAttribute('data-follower-word')) word.textContent = d.followers === 1 ? 'follower' : 'followers';
      });
    } catch (err) { /* leave the button as it was */ } finally {
      same.forEach((b) => { b.disabled = false; });
    }
  });

  /* ---------- share ---------- */
  // Only WhatsApp has a real web "share" link. Instagram, TikTok and YouTube have none, so those
  // buttons copy the link and say where to paste it. Phones also get the system share sheet.
  const TIPS = {
    instagram: 'Link copied. In Instagram, paste it into a story link sticker or your bio.',
    tiktok: 'Link copied. In TikTok, paste it into your video caption or bio link.',
    youtube: 'Link copied. In YouTube, paste it into your video description.',
  };
  let sharer = null;
  const copyText = async (text, input) => {
    try { await navigator.clipboard.writeText(text); return true; } catch (err) { /* fall through */ }
    try { input.focus(); input.select(); input.setSelectionRange(0, 9999); return document.execCommand('copy'); } catch (err) { return false; }
  };
  const buildSharer = () => {
    const dlg = document.createElement('dialog');
    dlg.className = 'sharer';
    dlg.setAttribute('aria-label', 'Share');
    dlg.innerHTML = `
      <div class="sharer-box">
        <h2 class="sharer-title">Share</h2>
        <p class="sharer-sub" data-s-title></p>
        <div class="sharer-link">
          <input type="text" readonly data-s-url aria-label="Link">
          <button class="btn btn-sm" type="button" data-s-copy>Copy link</button>
        </div>
        <div class="sharer-grid">
          <a class="sharer-opt" data-s-wa target="_blank" rel="noopener">WhatsApp</a>
          <button class="sharer-opt" type="button" data-s-tip="instagram">Instagram</button>
          <button class="sharer-opt" type="button" data-s-tip="tiktok">TikTok</button>
          <button class="sharer-opt" type="button" data-s-tip="youtube">YouTube</button>
          <button class="sharer-opt" type="button" data-s-native hidden>More&hellip;</button>
        </div>
        <p class="sharer-note" role="status" aria-live="polite" data-s-note></p>
        <div class="sharer-actions"><button class="btn btn-outline btn-sm" type="button" data-s-close>Close</button></div>
      </div>`;
    document.body.appendChild(dlg);
    const q = (s) => dlg.querySelector(s);
    const note = q('[data-s-note]');
    const input = q('[data-s-url]');
    const say = (t) => { note.textContent = t; };
    q('[data-s-close]').addEventListener('click', () => dlg.close());
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });   // click the backdrop
    input.addEventListener('focus', () => input.select());
    const copyNow = async (okText) => say((await copyText(input.value, input)) ? okText : 'Could not copy automatically. Select the link above and copy it.');
    q('[data-s-copy]').addEventListener('click', () => copyNow('Link copied.'));
    dlg.querySelectorAll('[data-s-tip]').forEach((b) => b.addEventListener('click', () => copyNow(TIPS[b.dataset.sTip])));
    const nativeBtn = q('[data-s-native]');
    if (navigator.share) {
      nativeBtn.hidden = false;
      nativeBtn.addEventListener('click', () => {
        navigator.share({ title: dlg._d.title, text: dlg._d.text, url: dlg._d.url }).catch(() => {});
      });
    }
    return dlg;
  };
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-share]');
    if (!btn) return;
    e.preventDefault();
    if (!sharer) sharer = buildSharer();
    const d = { url: btn.dataset.url, title: btn.dataset.title || document.title, text: btn.dataset.text || '' };
    sharer._d = d;
    sharer.querySelector('[data-s-title]').textContent = d.title;
    sharer.querySelector('[data-s-url]').value = d.url;
    sharer.querySelector('[data-s-note]').textContent = '';
    sharer.querySelector('[data-s-wa]').href = 'https://wa.me/?text=' + encodeURIComponent(`${d.text || d.title} ${d.url}`);
    sharer.showModal();
  });

  // Cart: add without leaving the page and keep the header badge in sync.
  const setCartCount = (n) => {
    document.querySelectorAll('[data-cart-count]').forEach((el) => {
      el.textContent = n;
      if (el.classList.contains('tab-badge')) el.hidden = n === 0;
    });
    const link = document.querySelector('.cart-link, [data-cart-tab]');
    if (link) {
      link.setAttribute('aria-label', `Cart, ${n} item${n === 1 ? '' : 's'}`);
      link.classList.remove('bump');
      void link.offsetWidth;
      link.classList.add('bump');
    }
  };
  document.addEventListener('submit', async (e) => {
    const form = e.target.closest('form[data-cart-add]');
    if (!form) return;
    e.preventDefault();
    if (form.hasAttribute('data-in-cart')) { location.href = form.dataset.cartUrl; return; }
    const btn = form.querySelector('.cart-btn');
    btn.disabled = true;
    try {
      const body = new FormData(form);
      body.set('csrf_token', csrf() || body.get('csrf_token'));
      const res = await fetch(form.action, { method: 'POST', body, headers: { 'X-Requested-With': 'fetch' } });
      if (!res.ok) throw new Error('bad response');
      const data = await res.json();
      setCartCount(data.count);
      form.setAttribute('data-in-cart', '');
      btn.classList.add('is-in-cart');
      btn.setAttribute('aria-label', 'In your cart. Open cart');
    } catch (err) {
      form.submit(); // fall back to a normal form post
    } finally {
      btn.disabled = false;
    }
  });

  document.addEventListener('click', (e) => {
    const t = e.target.closest('[data-toggle-password]');
    if (!t) return;
    const input = t.closest('.pw').querySelector('input');
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    t.setAttribute('aria-pressed', String(show));
    t.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  });

  const mountDiscover = () => {
    const form = document.querySelector('[data-live-filter]');
    const results = document.getElementById('results');
    if (!form || !results) return;

    const lifecycle = new AbortController();
    const on = (target, type, handler) => target.addEventListener(type, handler, { signal: lifecycle.signal });
    observeSearch(results, form.elements.q.value);
    const filtersEl = document.getElementById('filters');
    const toggleBtn = form.querySelector('[data-filters-toggle]');
    const countEl = form.querySelector('[data-filters-count]');
    const resultsStatus = document.querySelector('[data-discover-status]');
    const ADVANCED = ['tag', 'key', 'price', 'license', 'exclusive', 'following', 'hide_owned'];
    const reduceMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let timer;
    let controller;

    // The form is the single source of truth: its non-empty fields are the URL's query string.
    const currentParams = () => {
      const params = new URLSearchParams(new FormData(form));
      [...params.keys()].forEach((k) => { if (!params.get(k)) params.delete(k); });
      if (params.get('sort') === 'auto') params.delete('sort');
      return params;
    };
    const updateCount = () => {
      if (!countEl) return;
      const p = currentParams();
      const n = ADVANCED.filter((k) => p.has(k)).length + (p.has('bpm_min') || p.has('bpm_max') ? 1 : 0);
      countEl.hidden = n === 0;
      countEl.textContent = String(n);
    };
    // Set every control from a query string (chips, shelf links, Back/Forward all go through here).
    const applyParams = (p) => {
      [...form.elements].forEach((el) => {
        if (!el.name) return;
        if (el.type === 'radio') el.checked = el.value === (p.get(el.name) || '');
        else if (el.type === 'checkbox') el.checked = p.get(el.name) === '1';
        else if (el.tagName === 'SELECT') el.value = p.get(el.name) || (el.name === 'sort' ? 'auto' : '');
        else el.value = p.get(el.name) || '';
      });
    };

    const run = async (mode = 'push', focusResults = false) => {
      navigation?.abort();
      clearTimeout(timer);
      const params = currentParams();
      const qs = params.toString();
      const next = qs ? `${location.pathname}?${qs}` : location.pathname;
      if (mode === 'push' && next !== location.pathname + location.search) history.pushState(null, '', next);
      else if (mode === 'replace') history.replaceState(null, '', next);
      updateCount();
      params.set('partial', '1');

      if (controller) controller.abort();
      const request = new AbortController();
      controller = request;
      results.classList.add('is-loading');   // shimmer the old cards instead of flashing an empty page
      results.setAttribute('aria-busy', 'true');
      try {
        const res = await fetch(`${form.action}?${params}`, { signal: request.signal });
        if (!res.ok) throw new Error('bad response');
        const html = await res.text();
        if (request.signal.aborted) return;
        results.innerHTML = html;
        observeSearch(results, params.get('q'));
        results.classList.remove('is-loading');
        results.removeAttribute('aria-busy');
        applyView();
        updateTotal();
        if (resultsStatus) resultsStatus.textContent = results.querySelector('.result-count')?.textContent || 'No listings';
        syncPreviews();
        if (focusResults && document.activeElement === document.body) results.focus({ preventScroll: true });
      } catch (err) {
        if (!request.signal.aborted) window.location.href = `${location.pathname}?${currentParams()}`;   // plain page load
      }
    };

    on(form, 'input', (e) => {
      clearTimeout(timer);
      const typing = e.target.matches('[name="q"], [name="bpm_min"], [name="bpm_max"]');   // typing shouldn't flood History
      timer = setTimeout(() => run(typing ? 'replace' : 'push'), typing ? 260 : 40);
    });
    on(form, 'submit', (e) => { e.preventDefault(); run('replace'); });

    // Chips, "See all", genre/vibe links and "Clear all" are normal links that JS upgrades to in-place filtering.
    on(document, 'click', (e) => {
      const a = e.target.closest('a[data-filter-link]');
      if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const params = new URL(a.href, location.href).searchParams;
      applyParams(params);
      const represented = currentParams();
      if ([...params].some(([key, value]) => represented.get(key) !== value)) return;
      e.preventDefault();
      run('push', e.detail === 0 && results.contains(a));
      if (!a.closest('#filters')) form.scrollIntoView({ block: 'start', behavior: reduceMotion() ? 'auto' : 'smooth' });
    });

    // Filter panel (a bottom sheet on phones).
    const mobile = () => window.matchMedia('(max-width: 760px)').matches;
    const setOpen = (open) => {
      if (!filtersEl) return;
      filtersEl.hidden = !open;
      toggleBtn.setAttribute('aria-expanded', String(open));
      document.body.classList.toggle('filters-open', open && mobile());
    };
    if (toggleBtn && filtersEl) {
      on(toggleBtn, 'click', () => setOpen(filtersEl.hidden));
      form.querySelectorAll('[data-filters-close]').forEach((b) => on(b, 'click', () => {
        setOpen(false);
        if (b.hasAttribute('data-show-btn')) results.scrollIntoView({ block: 'start', behavior: reduceMotion() ? 'auto' : 'smooth' });
        else toggleBtn.focus();
      }));
      on(document, 'click', (e) => {            // tap outside the sheet to dismiss it
        if (document.body.classList.contains('filters-open') && !e.target.closest('#filters, [data-filters-toggle], a[data-filter-link]')) setOpen(false);
      });
    }
    on(document, 'keydown', (e) => {
      if (e.key === 'Escape' && filtersEl && !filtersEl.hidden && document.body.classList.contains('filters-open')) { setOpen(false); toggleBtn.focus(); }
      const tag = (document.activeElement && document.activeElement.tagName) || '';
      if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !/^(INPUT|TEXTAREA|SELECT)$/.test(tag)
          && !(document.activeElement && document.activeElement.isContentEditable)) {
        const q = form.querySelector('[name="q"]');
        if (q) { e.preventDefault(); q.focus(); q.select(); }
      }
    });

    // Grid / list layout, remembered between visits. The buttons live inside the swapped results, so this is delegated.
    let view = 'grid';
    try { view = localStorage.getItem('discover-view') === 'list' ? 'list' : 'grid'; } catch (e) { /* ignore */ }
    const applyView = () => {
      results.dataset.view = view;
      results.querySelectorAll('[data-view-set]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.viewSet === view)));
    };
    on(results, 'click', (e) => {
      const b = e.target.closest('[data-view-set]');
      if (!b) return;
      view = b.dataset.viewSet;
      try { localStorage.setItem('discover-view', view); } catch (err) { /* private mode */ }
      applyView();
    });
    // The panel's "Show N results" button follows the live count.
    const showBtn = form.querySelector('[data-show-btn]');
    const updateTotal = () => {
      const t = results.querySelector('[data-total]');
      if (t && showBtn) { const n = Number(t.dataset.total); showBtn.textContent = `Show ${n} result${n === 1 ? '' : 's'}`; }
    };
    applyView();
    updateTotal();
    updateCount();

    // "Load more": the link works on its own (?page=2); with JS the next cards are appended in place.
    on(results, 'click', async (e) => {
      const link = e.target.closest('a[data-load-more]');
      if (!link) return;
      e.preventDefault();
      if (link.getAttribute('aria-busy') === 'true') return;
      link.setAttribute('aria-busy', 'true');
      link.textContent = 'Loading…';
      try {
        const url = new URL(link.href, location.href);
        url.searchParams.set('partial', '1');
        const res = await fetch(url, { signal: lifecycle.signal });
        if (!res.ok) throw new Error('bad response');
        const html = await res.text();
        const next = res.headers.get('X-Next-Url');
        if (lifecycle.signal.aborted || !results.contains(link) || results.getAttribute('aria-busy') === 'true') return;
        const grid = results.querySelector('.grid[data-main]');
        const before = grid.querySelectorAll('.card').length;
        grid.insertAdjacentHTML('beforeend', html);
        observeSearch(results, new URL(location.href).searchParams.get('q'));
        const first = grid.querySelectorAll('.card')[before];
        if (first) { const a = first.querySelector('.card-title a'); if (a) a.focus(); }
        if (next) link.href = next;
        else link.closest('.more').remove();
        syncPreviews();
      } catch (err) {
        if (!lifecycle.signal.aborted && results.contains(link) && results.getAttribute('aria-busy') !== 'true') window.location.href = link.href;
      } finally {
        link.textContent = 'Load more';
        link.removeAttribute('aria-busy');
      }
    });

    return {
      restore() {
        applyParams(new URLSearchParams(location.search));
        run('none');
      },
      destroy() {
        clearTimeout(timer);
        controller?.abort();
        lifecycle.abort();
        setOpen(false);
      },
    };
  };

  // Adverts: with "reduce motion" on, videos stay still (poster/first frame); otherwise they only play while on screen.
  const watchAdVideos = () => {
    const videos = document.querySelectorAll('video.ad-video');
    if (!videos.length) return;
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const watcher = !calm && 'IntersectionObserver' in window
      ? new IntersectionObserver((entries) => entries.forEach((e) => {
          if (e.isIntersecting) e.target.play().catch(() => {}); else e.target.pause();
        }), { threshold: 0.25 })
      : null;
    videos.forEach((v) => {
      if (calm) { v.removeAttribute('autoplay'); v.pause(); }
      else if (watcher) watcher.observe(v);
    });
    return () => watcher?.disconnect();
  };

  /* ---------- keep the listening session alive between Discover and track pages ---------- */
  const listeningMain = () => document.querySelector('main[data-listening-page]');
  const listeningPath = (url) => url.origin === location.origin
    && (['/discover', '/favorites'].includes(url.pathname) || /^\/product\/\d+$/.test(url.pathname))
    && !url.searchParams.has('partial') && !url.searchParams.has('section');
  let discover;
  let stopWatchingAds;
  let renderedPath = location.pathname;
  let navigation;

  const mountPage = () => {
    mountPlayers();
    discover = mountDiscover();
    if (!discover && listeningMain()?.dataset.listeningPage !== 'product') activeSearch = null;
    stopWatchingAds = watchAdVideos();
    syncPreviews();
  };

  const navigate = async (url, restore = false) => {
    navigation?.abort();
    const request = new AbortController();
    navigation = request;
    const shell = document.querySelector('.shell');
    const targetScroll = restore ? history.state?.listeningScroll || 0 : 0;
    try {
      const response = await fetch(url.href, { signal: request.signal, cache: 'no-store' });
      if (!response.ok || response.redirected) throw new Error('Page unavailable');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (request.signal.aborted) return;
      const nextShell = page.querySelector('.shell');
      const main = nextShell?.querySelector('main[data-listening-page]');
      if (!main || page.body.dataset.loggedIn !== body.dataset.loggedIn) throw new Error('Page changed');

      if (!restore) {
        history.replaceState({ ...history.state, listeningScroll: window.scrollY }, '');
        history.pushState(null, '', url);
      }
      renderedPath = url.pathname;
      discover?.destroy();
      stopWatchingAds?.();
      shell.replaceWith(nextShell);
      document.title = page.title;
      const csrfMeta = document.querySelector('meta[name="csrf-token"]');
      const nextToken = page.querySelector('meta[name="csrf-token"]');
      if (csrfMeta && nextToken) csrfMeta.content = nextToken.content;
      document.head.querySelectorAll('meta[property^="og:"], meta[name^="twitter:"]').forEach((meta) => meta.remove());
      document.head.append(...page.head.querySelectorAll('meta[property^="og:"], meta[name^="twitter:"]'));
      sharer?.close();
      queueDialog?.close();
      mountPage();
      syncFavs();
      window.scrollTo({ top: targetScroll, behavior: 'instant' });
      main.focus({ preventScroll: true });
    } catch (err) {
      if (request.signal.aborted) return;
      if (restore) location.replace(url.href);
      else location.assign(url.href);
    } finally {
      if (navigation === request) navigation = null;
    }
  };

  document.addEventListener('click', (event) => {
    if (!listeningMain() || event.defaultPrevented || event.button !== 0
        || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href]');
    if (!link || link.target || link.hasAttribute('download') || link.hasAttribute('data-filter-link')) return;
    const url = new URL(link.href);
    if (url.hash || !listeningPath(url)) return;
    event.preventDefault();
    if (url.href !== location.href) navigate(url);
    else navigation?.abort();
  });

  window.addEventListener('popstate', () => {
    if (!listeningMain()) return;
    navigation?.abort();
    const url = new URL(location.href);
    if (url.pathname === renderedPath && discover && !url.searchParams.has('page')) discover.restore();
    else if (listeningPath(url)) navigate(url, true);
  });

  mountPage();

})();
// Sign-up: the Google button carries whichever role is ticked, so a brand-new Google account starts in the right world.
(() => {
  const link = document.querySelector('[data-role-link]');
  if (!link) return;
  const sync = () => {
    const picked = document.querySelector('input[name="role"]:checked');
    link.href = link.dataset.roleLink + (picked ? '?role=' + encodeURIComponent(picked.value) : '');
  };
  document.querySelectorAll('input[name="role"]').forEach((r) => r.addEventListener('change', sync));
  sync();
})();
