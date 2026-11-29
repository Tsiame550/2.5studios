/* Create Listing wizard: step navigation, per-step checks, drag and drop, live review.
   Without JavaScript the form still works: all four sections show at once and submit normally. */
(() => {
  const form = document.querySelector('[data-wizard]');
  if (!form) return;

  const panels = [...form.querySelectorAll('.panel')];
  const tabs = [...form.querySelectorAll('.step-tab')];
  const nextBtn = form.querySelector('[data-next]');
  const prevBtn = form.querySelector('[data-prev]');
  const publishBtn = form.querySelector('[data-publish]');
  const last = panels.length;
  let current = 1;
  let reached = 1;

  form.classList.add('is-js');

  const $ = (sel, root = form) => root.querySelector(sel);
  const field = (el) => el.closest('[data-field]');

  /* ---------- inline errors ---------- */
  const setError = (el, message) => {
    const box = field(el) || el.parentElement;
    let note = box.querySelector('.field-error');
    if (!message) { if (note) note.remove(); el.classList && el.classList.remove('is-invalid'); return; }
    if (!note) {
      note = document.createElement('span');
      note.className = 'field-error';
      box.appendChild(note);
    }
    note.textContent = message;
    if (el.classList) el.classList.add('is-invalid');
  };

  /* ---------- validation per step ---------- */
  const fileInput = (name) => form.elements[name];
  const checks = {
    1() {
      let ok = true;
      for (const name of ['title', 'category', 'description']) {
        const el = form.elements[name];
        const bad = !el.value.trim();
        setError(el, bad ? el.dataset.required : '');
        if (bad && ok) { el.focus(); ok = false; } else if (bad) ok = false;
      }
      return ok;
    },
    2() {
      let ok = true;
      const file = fileInput('file');
      if (!file.files.length) {
        setError(file, file.closest('[data-dropzone]').dataset.required);
        file.closest('[data-dropzone]').scrollIntoView({ block: 'nearest' });
        ok = false;
      }
      const bpm = form.elements.bpm;
      if (bpm.value.trim() && !(/^\d+$/.test(bpm.value.trim()) && +bpm.value >= 40 && +bpm.value <= 300)) {
        setError(bpm, 'BPM must be a number between 40 and 300.'); ok = false;
      }
      const len = form.elements.namedItem('length');
      if (len.value.trim() && !/^\d{1,3}:[0-5]\d$/.test(len.value.trim())) {
        setError(len, 'Use minutes:seconds, like 2:34.'); ok = false;
      }
      return ok;
    },
    3() {
      const price = form.elements.price;
      const v = price.value.trim();
      const ok = v === '' || (/^\d{1,3}(\.\d{1,2})?$/.test(v) && +v <= 999.99);
      setError(price, ok ? '' : 'Enter a price between 0 and 999.99.');
      if (!ok) price.focus();
      return ok;
    },
    4() { return true; },
  };

  /* ---------- show a step ---------- */
  const show = (n, { focus = true } = {}) => {
    current = Math.max(1, Math.min(last, n));
    reached = Math.max(reached, current);
    panels.forEach((p, i) => { p.hidden = i + 1 !== current; });
    tabs.forEach((t, i) => {
      const step = i + 1;
      t.classList.toggle('is-current', step === current);
      t.classList.toggle('is-done', step < current);
      t.setAttribute('aria-selected', step === current ? 'true' : 'false');
      t.querySelector('.num').innerHTML = step < current ? CHECK : step;
    });
    tabs[current - 1].scrollIntoView({ inline: 'center', block: 'nearest' });
    prevBtn.hidden = current === 1;
    nextBtn.hidden = current === last;
    publishBtn.hidden = current !== last;
    if (current === last) buildReview();
    if (focus) {
      const first = panels[current - 1].querySelector('input:not([type=file]):not([type=radio]), select, textarea');
      if (first && current !== last) first.focus({ preventScroll: true });
      form.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  };
  const CHECK = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>';

  const goto = (n) => {
    if (n < current) { show(n); return; }
    for (let s = current; s < n; s++) {
      if (!checks[s]()) { show(s); return; }
    }
    show(n);
  };

  nextBtn.addEventListener('click', () => goto(current + 1));
  prevBtn.addEventListener('click', () => show(current - 1));
  tabs.forEach((t, i) => t.addEventListener('click', () => goto(i + 1)));

  // Enter moves forward instead of submitting early.
  form.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || current === last) return;
    const t = e.target;
    if (t.tagName === 'TEXTAREA' || t.tagName === 'BUTTON' || t.type === 'file') return;
    e.preventDefault();
    goto(current + 1);
  });

  // Last safety net on submit: every step must pass.
  form.addEventListener('submit', (e) => {
    for (let s = 1; s <= 3; s++) {
      if (!checks[s]()) { e.preventDefault(); show(s); return; }
    }
  });

  // Clear a field's message as soon as it is edited.
  form.addEventListener('input', (e) => { if (e.target.matches('.is-invalid, input, select, textarea')) setError(e.target, ''); });

  /* ---------- description counter ---------- */
  const area = $('[data-counter]');
  const count = $('[data-count]');
  const updateCount = () => { count.textContent = area.value.length; };
  area.addEventListener('input', updateCount);
  updateCount();

  /* ---------- drag and drop / file pickers ---------- */
  const prettySize = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB');
  const thumbUrls = new WeakMap();

  /* ---------- cover images: square crop, 1000px max ---------- */
  const COVER_MIN = 500;      // px, shortest side (the server enforces the same)
  const COVER_OUT = 1000;     // px, size of the square we upload
  const CREAM = '#DADED8';

  const loadImage = (file) => new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img._url = url;
    img.onload = () => resolve(img);
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('unreadable')); };
    img.src = url;
  });

  // Draw the square [sx, sy, side, side] of img into a JPEG file (transparent areas become cream).
  const exportSquare = (img, sx, sy, side, name) => new Promise((resolve) => {
    const out = Math.min(COVER_OUT, Math.round(side));
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = out;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = CREAM;
    ctx.fillRect(0, 0, out, out);
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img, sx, sy, side, side, 0, 0, out, out);
    canvas.toBlob((blob) => resolve(blob ? new File([blob], name, { type: 'image/jpeg' }) : null), 'image/jpeg', 0.92);
  });

  // Whole image, uncropped: scaled to fit a square and centred on cream.
  const exportFit = (img, name) => new Promise((resolve) => {
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    const out = Math.min(COVER_OUT, Math.max(w, h));
    const k = out / Math.max(w, h);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = out;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = CREAM;
    ctx.fillRect(0, 0, out, out);
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img, (out - w * k) / 2, (out - h * k) / 2, w * k, h * k);
    canvas.toBlob((blob) => resolve(blob ? new File([blob], name, { type: 'image/jpeg' }) : null), 'image/jpeg', 0.92);
  });

  // Dialog with a square viewport: drag to move, slider / wheel / arrow keys to adjust.
  // Resolves to a File (use it), false (cancelled) or null (export failed).
  const openCropper = (img, name) => new Promise((resolve) => {
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    const minSide = Math.min(w, h);
    const maxZoom = Math.max(1, Math.min(4, minSide / COVER_MIN));   // never crop below COVER_MIN source pixels

    const dlg = document.createElement('dialog');
    dlg.className = 'cropper';
    dlg.setAttribute('aria-label', 'Crop cover image');
    dlg.innerHTML = `
      <div class="cropper-box">
        <h2 class="cropper-title">Crop your cover</h2>
        <p class="cropper-hint" data-hint>Covers are shown as squares. Drag to reposition.</p>
        <div class="cropper-view" tabindex="0" role="group" aria-label="Crop area. Use the arrow keys to move the image."></div>
        <label class="cropper-fit"><input type="checkbox" data-fit> <span>Fit whole image</span></label>
        <label class="cropper-zoom"${maxZoom > 1 ? '' : ' hidden'}><span>Zoom</span>
          <input type="range" min="1" max="${maxZoom}" step="0.01" value="1" aria-label="Zoom">
        </label>
        <div class="cropper-actions">
          <button class="btn btn-outline btn-sm" type="button" data-cancel>Cancel</button>
          <button class="btn btn-sm" type="button" data-use>Use this crop</button>
        </div>
      </div>`;
    const view = dlg.querySelector('.cropper-view');
    const range = dlg.querySelector('input[type=range]');
    const fitBox = dlg.querySelector('[data-fit]');
    const zoomRow = dlg.querySelector('.cropper-zoom');
    const hint = dlg.querySelector('[data-hint]');
    img.className = 'cropper-img';
    img.alt = '';
    img.draggable = false;
    view.appendChild(img);
    document.body.appendChild(dlg);
    dlg.showModal();

    let V = view.clientWidth;          // viewport side in CSS px
    let z = 1;                         // zoom, 1 = the short side exactly fills the viewport
    let ox = 0;
    let oy = 0;                        // image offset inside the viewport
    let fit = false;                   // true: show the whole image on cream instead of cropping
    let kept = null;                   // crop position remembered while "fit" is on
    const scale = () => (fit ? V / Math.max(w, h) : (V / minSide) * z);
    const paint = () => {
      const s = scale();
      if (fit) {
        ox = (V - w * s) / 2;
        oy = (V - h * s) / 2;
      } else {
        ox = Math.min(0, Math.max(V - w * s, ox));
        oy = Math.min(0, Math.max(V - h * s, oy));
      }
      img.style.width = `${w * s}px`;
      img.style.height = `${h * s}px`;
      img.style.transform = `translate(${ox}px, ${oy}px)`;
    };
    const setZoom = (next) => {
      next = Math.min(maxZoom, Math.max(1, next));
      const before = scale();
      const cx = (V / 2 - ox) / before;   // the image point under the centre stays put
      const cy = (V / 2 - oy) / before;
      z = next;
      ox = V / 2 - cx * scale();
      oy = V / 2 - cy * scale();
      range.value = z;
      paint();
    };
    ox = (V - w * scale()) / 2;
    oy = (V - h * scale()) / 2;
    paint();

    let drag = null;
    view.addEventListener('pointerdown', (e) => {
      if (fit) return;
      view.setPointerCapture(e.pointerId);
      drag = { x: e.clientX, y: e.clientY, ox, oy };
      view.classList.add('is-drag');
    });
    view.addEventListener('pointermove', (e) => {
      if (!drag) return;
      ox = drag.ox + (e.clientX - drag.x);
      oy = drag.oy + (e.clientY - drag.y);
      paint();
    });
    const endDrag = () => { drag = null; view.classList.remove('is-drag'); };
    view.addEventListener('pointerup', endDrag);
    view.addEventListener('pointercancel', endDrag);
    view.addEventListener('wheel', (e) => { if (fit) return; e.preventDefault(); setZoom(z * (e.deltaY < 0 ? 1.06 : 1 / 1.06)); }, { passive: false });
    view.addEventListener('keydown', (e) => {
      if (fit) return;
      const step = e.shiftKey ? 40 : 10;
      const move = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[e.key];
      if (!move) return;
      e.preventDefault();
      ox += move[0];
      oy += move[1];
      paint();
    });
    range.addEventListener('input', () => setZoom(+range.value));
    fitBox.addEventListener('change', () => {
      fit = fitBox.checked;
      if (fit) kept = { ox, oy };
      else if (kept) { ox = kept.ox; oy = kept.oy; }
      view.classList.toggle('is-fit', fit);
      range.disabled = fit;
      zoomRow.classList.toggle('is-off', fit);
      hint.textContent = fit ? 'The whole image is shown, with cream bars to make it square.'
                             : 'Covers are shown as squares. Drag to reposition.';
      paint();
    });

    const onResize = () => {
      const next = view.clientWidth;
      if (!next || next === V) return;
      ox *= next / V;
      oy *= next / V;
      V = next;
      paint();
    };
    window.addEventListener('resize', onResize);

    let finished = false;
    const finish = async (use) => {
      if (finished) return;
      finished = true;
      window.removeEventListener('resize', onResize);
      let result = false;
      if (use) {
        if (fit) {
          result = await exportFit(img, name);
        } else {
          const s = scale();
          const side = V / s;                                         // source pixels covered by the viewport
          const sx = Math.min(w - side, Math.max(0, -ox / s));
          const sy = Math.min(h - side, Math.max(0, -oy / s));
          result = await exportSquare(img, sx, sy, side, name);
        }
      }
      dlg.close();
      dlg.remove();
      URL.revokeObjectURL(img._url);
      resolve(result);
    };
    dlg.querySelector('[data-use]').addEventListener('click', () => finish(true));
    dlg.querySelector('[data-cancel]').addEventListener('click', () => finish(false));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(false); });   // Esc
  });

  // Validate the picked cover, let the seller crop it, and swap the cropped square into the input.
  const prepareCover = async (input, file) => {
    let img;
    try {
      img = await loadImage(file);
    } catch (e) {
      setError(input, "We couldn't read that image. Use a PNG, JPG or WebP file.");
      input.value = '';
      return;
    }
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    if (Math.min(w, h) < COVER_MIN) {
      URL.revokeObjectURL(img._url);
      setError(input, `Cover must be at least ${COVER_MIN}\u00d7${COVER_MIN} pixels. 1000\u00d71000 or larger looks best.`);
      input.value = '';
      return;
    }
    const name = (file.name.replace(/\.[^.]+$/, '') || 'cover') + '.jpg';
    let out;
    if (Math.abs(w - h) <= 2) {          // already square: no need to ask, just shrink it
      out = await exportSquare(img, 0, 0, Math.min(w, h), name);
      URL.revokeObjectURL(img._url);
    } else {
      out = await openCropper(img, name);
    }
    if (out === false) { input.value = ''; return; }   // cancelled
    if (out) {                                          // null means export failed: keep the original, the server crops it
      const dt = new DataTransfer();
      dt.items.add(out);
      input.files = dt.files;
    }
  };

  const refreshZone = (zone) => {
    const input = $('input[type=file]', zone);
    const file = input.files[0];
    const name = $('[data-name]', zone);
    const empty = $('.dz-empty', zone);
    const filled = $('.dz-filled', zone);
    const thumb = $('[data-thumb]', zone);
    const clear = $('[data-clear]', zone);
    zone.classList.toggle('has-file', !!file);
    if (name) name.textContent = file ? `${file.name} (${prettySize(file.size)})` : (name.dataset.default || '');
    if (empty) empty.hidden = !!file && !!thumb;
    if (filled) filled.hidden = !file;
    if (zone.classList.contains('file-row') && clear) clear.hidden = !file;
    if (thumb) {
      const old = thumbUrls.get(zone);
      if (old) URL.revokeObjectURL(old);
      if (file) {
        const url = URL.createObjectURL(file);
        thumbUrls.set(zone, url);
        thumb.src = url;
        thumb.hidden = false;
      } else {
        thumb.hidden = true;
        thumb.removeAttribute('src');
      }
    }
    if (zone.classList.contains('dropzone') && !thumb && empty) empty.hidden = !!file;
  };

  form.querySelectorAll('[data-dropzone]').forEach((zone) => {
    const input = $('input[type=file]', zone);
    const exts = zone.dataset.ext.split(',');
    const max = +zone.dataset.max;
    const label = zone.dataset.label;

    const accept = async () => {
      const file = input.files[0];
      setError(input, '');
      if (file) {
        const ext = file.name.split('.').pop().toLowerCase();
        if (!exts.includes(ext)) {
          setError(input, `${label} must be one of: ${exts.join(', ')}.`);
          input.value = '';
        } else if (file.size > max) {
          setError(input, `${label} must be ${prettySize(max)} or smaller.`);
          input.value = '';
        } else if (input.name === 'cover') {
          await prepareCover(input, file);
        }
      }
      refreshZone(zone);
    };

    input.addEventListener('change', accept);
    ['dragenter', 'dragover'].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add('is-over'); }));
    ['dragleave', 'drop'].forEach((ev) => zone.addEventListener(ev, () => zone.classList.remove('is-over')));
    zone.addEventListener('drop', (e) => {
      e.preventDefault();
      if (e.dataTransfer && e.dataTransfer.files.length) {
        const dt = new DataTransfer();
        dt.items.add(e.dataTransfer.files[0]);
        input.files = dt.files;
        accept();
      }
    });
    const clear = $('[data-clear]', zone);
    if (clear) clear.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      input.value = '';
      setError(input, '');
      refreshZone(zone);
    });
  });

  /* ---------- listing types on the right pick the category ---------- */
  const select = form.elements.category;
  const syncTypes = () => {
    document.querySelectorAll('[data-pick-category]').forEach((b) => {
      b.classList.toggle('is-picked', b.dataset.pickCategory === select.value);
    });
  };
  document.querySelectorAll('[data-pick-category]').forEach((b) => {
    b.addEventListener('click', () => {
      select.value = b.dataset.pickCategory;
      setError(select, '');
      syncTypes();
      if (current !== 1) show(1, { focus: false });
    });
  });
  select.addEventListener('change', syncTypes);
  syncTypes();

  /* ---------- review (step 4) ---------- */
  const setReview = (key, value) => {
    const el = $(`[data-review="${key}"]`);
    if (el) el.textContent = value || 'None';
  };
  function buildReview() {
    const v = (n) => form.elements[n].value.trim();
    setReview('title', v('title'));
    setReview('category', select.options[select.selectedIndex].text);
    const tags = v('tags').split(',').map((t) => t.trim()).filter(Boolean);
    const tagBox = $('[data-review="tags"]');
    tagBox.textContent = '';
    if (tags.length) {
      tags.forEach((t) => { const s = document.createElement('span'); s.className = 'rtag'; s.textContent = t; tagBox.appendChild(s); });
    } else { tagBox.textContent = 'None'; }
    const price = v('price');
    setReview('price', price === '' || +price === 0 ? 'Free' : '$' + (+price).toFixed(2));
    const lic = form.querySelector('input[name=license]:checked');
    const exc = form.querySelector('input[name=exclusive]:checked');
    const fmts = [...form.querySelectorAll('input[name=formats]:checked')].map((x) => x.value);
    const pick = (r) => (r ? r.closest('.license').querySelector('strong').textContent : '');
    setReview('license', [pick(lic), pick(exc), fmts.join(', ')].filter(Boolean).join(' · '));
    const file = fileInput('file').files[0];
    const prev = fileInput('preview').files[0];
    setReview('file', file ? `${file.name} (${prettySize(file.size)})` : '');
    setReview('preview', prev ? `${prev.name} (${prettySize(prev.size)})` : '');
    const box = $('[data-review-cover]');
    const cover = fileInput('cover').files[0];
    box.textContent = '';
    if (cover) {
      const img = document.createElement('img');
      img.alt = '';
      img.src = URL.createObjectURL(cover);
      box.appendChild(img);
    } else { const s = document.createElement('span'); s.textContent = 'No cover image'; box.appendChild(s); }
  }

  /* ---------- back arrow in the top bar ---------- */
  const back = document.querySelector('[data-back]');
  if (back) back.addEventListener('click', (e) => {
    if (document.referrer && history.length > 1) { e.preventDefault(); history.back(); }
  });

  /* ---------- start: jump to the first step with a server-side error ---------- */
  const bad = panels.findIndex((p) => p.querySelector('.field-error'));
  if (bad >= 0) { reached = last; show(bad + 1, { focus: false }); } else { show(1, { focus: false }); }
})();