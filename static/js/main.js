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
  let active = null;                // the Player whose track is loaded in <audio>
  let curSrc = '';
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
      curSrc = ''; active = null; pendingSeek = null;
      this.el.hidden = true;
      body.classList.remove('dock-open');
      this.setPlaying(false);
      this.paint(0);
      syncButtons();
    }
    open() { this.el.hidden = false; body.classList.add('dock-open'); fitDock(); }
    setTrack(track) {
      this.track = track;
      this.showStatus('');
      this.drawPeaks(track.peaks);
      this.paint(0);
      if (this.cur) this.cur.textContent = '0:00';
      if (this.dur) this.dur.textContent = track.duration ? fmt(track.duration) : '0:00';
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
        const live = active === this && audio.duration;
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
  const syncButtons = () => {
    document.querySelectorAll('.play-btn[data-src]').forEach((b) => {
      const on = !!curSrc && b.dataset.src === curSrc && !audio.paused && !audio.error;
      b.classList.toggle('is-playing', on);
      b.setAttribute('aria-pressed', String(on));
      b.setAttribute('aria-label', `${on ? 'Pause' : 'Play'} preview of ${b.dataset.title}`);
      const card = b.closest('.card, .trend');
      if (card) card.classList.toggle('is-playing', on);   // ring + equalizer on the cover
    });
  };

  const showPlaybackError = (player) => {
    player.showStatus('Preview unavailable. Try playing again.');
    player.setPlaying(false);
    syncButtons();
  };

  const play = (player) => {
    const track = player.track;
    player.showStatus('');
    if (audio.error) {
      // Chromium can reuse a failed media load for the same URL.
      const retryUrl = new URL(track.src, location.href);
      retryUrl.searchParams.set('retry', String(++retryCount));
      audio.src = retryUrl.href;
    }
    audio.play().catch((error) => {
      if (error.name !== 'AbortError' && active === player && player.track === track) showPlaybackError(player);
    });
  };

  const startTrack = (player, seekTo = null) => {
    const track = player.track;
    if (active && active !== player) { active.setPlaying(false); active.paint(0); }
    active = player;
    pendingSeek = seekTo;
    if (curSrc !== track.src) {
      curSrc = track.src;
      audio.src = track.src;
      audio.currentTime = 0;
      applyVolume();
    }
    player.open();
    play(player);
    if (!peakCache.has(track.src) && !track.real) {
      decodePeaks(track.src).then((r) => {
        if (!r) return;
        track.real = true;
        track.duration = r.duration;
        if (player.track === track) { player.drawPeaks(r.peaks); if (player.dur) player.dur.textContent = fmt(r.duration); }
      });
    }
  };

  const toggle = (player, track) => {
    if (track && player.track !== track) player.setTrack(track);
    if (!player.track) return;
    if (active === player && curSrc === player.track.src) {
      if (audio.paused || audio.error) play(player); else audio.pause();
      return;
    }
    startTrack(player);
  };

  const seek = (player, f) => {
    if (active !== player || curSrc !== player.track.src) { startTrack(player, f); return; }
    if (audio.duration) audio.currentTime = f * audio.duration; else pendingSeek = f;
  };

  audio.addEventListener('error', () => { if (active) showPlaybackError(active); });
  audio.addEventListener('play', () => { if (active) active.setPlaying(true); syncButtons(); });
  audio.addEventListener('pause', () => { if (active) active.setPlaying(false); syncButtons(); });
  audio.addEventListener('ended', () => {
    if (!active) return;
    active.setPlaying(false); active.paint(0);
    if (active.cur) active.cur.textContent = '0:00';
    audio.currentTime = 0;
    syncButtons();
  });
  audio.addEventListener('loadedmetadata', () => {
    if (!active) return;
    if (active.dur) active.dur.textContent = fmt(audio.duration);
    if (pendingSeek != null && audio.duration) { audio.currentTime = pendingSeek * audio.duration; pendingSeek = null; }
  });
  audio.addEventListener('timeupdate', () => {
    if (!active || !audio.duration) return;
    const f = audio.currentTime / audio.duration;
    active.paint(f);
    if (active.cur) active.cur.textContent = fmt(audio.currentTime);
    active.wave.setAttribute('aria-valuetext', `${fmt(audio.currentTime)} of ${fmt(audio.duration)}`);
  });

  /* ---------- favourites ---------- */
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
    if (!pid) return;
    const was = favs.has(pid);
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
      if (data.favorited) favs.add(pid); else favs.delete(pid);
      if (!data.favorited && location.pathname === '/favorites') {
        const card = btn.closest('.card');
        if (card) { card.remove(); if (!document.querySelector('#results .card')) location.reload(); }
      }
    } catch (e) {
      if (was) favs.add(pid); else favs.delete(pid);   // roll back
    } finally {
      btn.disabled = false;
      syncFavs();
    }
  };

  document.addEventListener('click', (e) => {
    const heart = e.target.closest('[data-fav]');
    if (heart) { e.preventDefault(); toggleFav(heart); return; }
    const btn = e.target.closest('.play-btn[data-src]');
    if (!btn) return;
    const dock = players.find((p) => p.isDock);
    if (!dock) return;
    let peaks = [];
    try { peaks = JSON.parse(btn.dataset.peaks || '[]'); } catch (err) { /* placeholder wave */ }
    const same = dock.track && dock.track.src === btn.dataset.src;
    toggle(dock, same ? undefined : {
      src: btn.dataset.src, pid: Number(btn.dataset.pid), title: btn.dataset.title, seller: btn.dataset.seller,
      url: btn.dataset.url, bg: btn.dataset.bg, peaks, real: false, duration: 0,
    });
  });

  // Keep the dock above the mobile tab bar.
  const fitDock = () => {
    const bar = document.querySelector('.sidebar');
    const h = bar && getComputedStyle(bar).position === 'fixed' ? bar.offsetHeight : 0;
    document.documentElement.style.setProperty('--tabbar-h', `${h}px`);
  };
  window.addEventListener('resize', fitDock);

  /* ---------- start up ---------- */
  document.querySelectorAll('[data-ap]').forEach((el) => new Player(el));
  applyVolume();
  const inline = players.find((p) => !p.isDock);
  if (inline) {
    let peaks = [];
    try { peaks = JSON.parse(inline.el.dataset.peaks || '[]'); } catch (err) { /* placeholder wave */ }
    const track = { src: inline.el.dataset.src, pid: Number(inline.el.dataset.pid), title: inline.el.dataset.title, peaks, real: false, duration: 0 };
    inline.setTrack(track);
    decodePeaks(track.src).then((r) => {
      if (!r) return;
      track.real = true; track.duration = r.duration;
      inline.drawPeaks(r.peaks);
      if (inline.dur && !(active === inline && audio.duration)) inline.dur.textContent = fmt(r.duration);
      if (active === inline && audio.duration) inline.paint(audio.currentTime / audio.duration);
    });
  }

  // Discover: "Play something" (the hero button and the earbuds) starts a random preview from the grid.
  const somethings = document.querySelectorAll('[data-play-something]');
  const grid = document.getElementById('results');
  if (somethings.length && grid) {
    const playable = () => [...grid.querySelectorAll('.play-btn[data-src]')];
    const syncSomething = () => { const none = playable().length === 0; somethings.forEach((b) => { b.hidden = none; }); };
    const playSomething = () => {
      const idle = playable().filter((b) => !b.classList.contains('is-playing'));
      if (!idle.length) return;                       // nothing new to start; don't pause the current track
      const btn = idle[Math.floor(Math.random() * idle.length)];
      btn.click();                                    // the same path as pressing play on the card
      const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const card = btn.closest('.card');
      if (card) card.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' });
    };
    const dock = players.find((player) => player.isDock);
    const skips = dock ? [...dock.el.querySelectorAll('[data-ap-skip]')] : [];
    const queue = () => {
      const tracks = new Map();
      for (const button of playable()) {
        if (!tracks.has(button.dataset.src)) tracks.set(button.dataset.src, button);
      }
      return [...tracks.values()];
    };
    const neighbour = (direction) => {
      const tracks = queue();
      const index = tracks.findIndex((button) => button.dataset.src === dock.track?.src);
      if (index === -1) return direction === 1 ? tracks[0] : undefined;
      return tracks[index + direction];
    };
    const syncQueue = () => {
      syncSomething();
      skips.forEach((button) => {
        button.hidden = false;
        button.disabled = !neighbour(Number(button.dataset.apSkip));
      });
    };

    skips.forEach((button) => {
      button.addEventListener('click', () => neighbour(Number(button.dataset.apSkip))?.click());
    });
    somethings.forEach((b) => b.addEventListener('click', playSomething));
    document.addEventListener('click', (e) => {
      if (e.target.closest('.play-btn[data-src]')) syncQueue();
    });
    new MutationObserver(syncQueue).observe(grid, { childList: true, subtree: true });
    syncQueue();
  }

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

  const form = document.querySelector('[data-live-filter]');
  const results = document.getElementById('results');
  if (!form || !results) return;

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
    clearTimeout(timer);
    const params = currentParams();
    const qs = params.toString();
    const next = qs ? `${location.pathname}?${qs}` : location.pathname;
    if (mode === 'push' && next !== location.pathname + location.search) history.pushState(null, '', next);
    else if (mode === 'replace') history.replaceState(null, '', next);
    updateCount();
    params.set('partial', '1');

    if (controller) controller.abort();
    controller = new AbortController();
    results.classList.add('is-loading');   // shimmer the old cards instead of flashing an empty page
    results.setAttribute('aria-busy', 'true');
    try {
      const res = await fetch(`${form.action}?${params}`, { signal: controller.signal });
      if (!res.ok) throw new Error('bad response');
      results.innerHTML = await res.text();
      results.classList.remove('is-loading');
      results.removeAttribute('aria-busy');
      applyView();
      updateTotal();
      if (resultsStatus) resultsStatus.textContent = results.querySelector('.result-count')?.textContent || 'No listings';
      syncButtons();
      if (focusResults && document.activeElement === document.body) results.focus({ preventScroll: true });
    } catch (err) {
      if (err.name !== 'AbortError') window.location.href = `${location.pathname}?${currentParams()}`;   // plain page load
    }
  };

  form.addEventListener('input', (e) => {
    clearTimeout(timer);
    const typing = e.target.matches('[name="q"], [name="bpm_min"], [name="bpm_max"]');   // typing shouldn't flood History
    timer = setTimeout(() => run(typing ? 'replace' : 'push'), typing ? 260 : 40);
  });
  form.addEventListener('submit', (e) => { e.preventDefault(); run('replace'); });
  window.addEventListener('popstate', () => { applyParams(new URLSearchParams(location.search)); run('none'); });

  // Chips, "See all", genre/vibe links and "Clear all" are normal links that JS upgrades to in-place filtering.
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[data-filter-link]');
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey) return;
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
    toggleBtn.addEventListener('click', () => setOpen(filtersEl.hidden));
    form.querySelectorAll('[data-filters-close]').forEach((b) => b.addEventListener('click', () => {
      setOpen(false);
      if (b.hasAttribute('data-show-btn')) results.scrollIntoView({ block: 'start', behavior: reduceMotion() ? 'auto' : 'smooth' });
      else toggleBtn.focus();
    }));
    document.addEventListener('click', (e) => {            // tap outside the sheet to dismiss it
      if (document.body.classList.contains('filters-open') && !e.target.closest('#filters, [data-filters-toggle], a[data-filter-link]')) setOpen(false);
    });
  }
  document.addEventListener('keydown', (e) => {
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
  results.addEventListener('click', (e) => {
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
  results.addEventListener('click', async (e) => {
    const link = e.target.closest('a[data-load-more]');
    if (!link) return;
    e.preventDefault();
    if (link.getAttribute('aria-busy') === 'true') return;
    link.setAttribute('aria-busy', 'true');
    link.textContent = 'Loading…';
    try {
      const url = new URL(link.href, location.href);
      url.searchParams.set('partial', '1');
      const res = await fetch(url);
      if (!res.ok) throw new Error('bad response');
      const html = await res.text();
      const next = res.headers.get('X-Next-Url');
      if (!results.contains(link) || results.getAttribute('aria-busy') === 'true') return;
      const grid = results.querySelector('.grid[data-main]');
      const before = grid.querySelectorAll('.card').length;
      grid.insertAdjacentHTML('beforeend', html);
      const first = grid.querySelectorAll('.card')[before];
      if (first) { const a = first.querySelector('.card-title a'); if (a) a.focus(); }
      if (next) link.href = next;
      else link.closest('.more').remove();
      syncButtons();
    } catch (err) {
      if (results.contains(link) && results.getAttribute('aria-busy') !== 'true') window.location.href = link.href;
    } finally {
      link.textContent = 'Load more';
      link.removeAttribute('aria-busy');
    }
  });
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
// Adverts: with "reduce motion" on, videos stay still (poster/first frame); otherwise they only play while on screen.
(() => {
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
})();