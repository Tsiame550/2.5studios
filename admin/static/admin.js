/* 2.5 Studios admin: small vanilla modules - density, shortcuts, drawer, command palette, toasts, lock timer. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } }

  /* Density */
  if (store("admin.density") === "comfortable") document.body.classList.add("comfortable");
  var dens = $("[data-density-toggle]");
  if (dens) dens.addEventListener("click", function () {
    var on = document.body.classList.toggle("comfortable");
    store("admin.density", on ? "comfortable" : "compact");
  });

  /* Toasts fade out on their own */
  $$(".toast").forEach(function (t) { setTimeout(function () { t.remove(); }, 6000); });

  /* Lock countdown: when it runs out, go to the unlock page and come back here afterwards */
  var expires = parseInt(document.body.dataset.expires || "0", 10), cd = $("[data-countdown]");
  if (expires && cd) {
    var tick = function () {
      var left = expires - Math.floor(Date.now() / 1000);
      if (left <= 0) { location.href = document.body.dataset.unlockUrl + "?next=" + encodeURIComponent(location.pathname + location.search); return; }
      cd.textContent = Math.floor(left / 60) + ":" + ("0" + (left % 60)).slice(-2);
    };
    tick(); setInterval(tick, 1000);
  }

  /* Tabs (chart panel): arrow keys move between tabs */
  $$("[data-tabs]").forEach(function (group) {
    var tabs = $$("[role=tab]", group);
    function select(i) {
      tabs.forEach(function (t, j) {
        var on = i === j;
        t.setAttribute("aria-selected", on ? "true" : "false"); t.tabIndex = on ? 0 : -1;
        document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
      });
      tabs[i].focus();
    }
    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () { select(i); });
      t.addEventListener("keydown", function (e) {
        if (e.key === "ArrowRight") { select((i + 1) % tabs.length); e.preventDefault(); }
        else if (e.key === "ArrowLeft") { select((i + tabs.length - 1) % tabs.length); e.preventDefault(); }
      });
    });
  });

  /* Ad link picker: show only the field for the chosen click target */
  $$("[data-link-picker]").forEach(function (box) {
    function sync() {
      var picked = $("input[name=link_type]:checked", box), want = picked ? picked.value : "none";
      $$("[data-link-for]", box).forEach(function (el) { el.hidden = el.dataset.linkFor !== want; });
    }
    $$("input[name=link_type]", box).forEach(function (r) { r.addEventListener("change", sync); });
    sync();
  });

  /* Drawer (rows carry their details in data-detail) */
  var drawer = $("[data-drawer]"), body = $("[data-drawer-body]"), opener = null;
  function pretty(v) { try { return JSON.stringify(JSON.parse(v), null, 2); } catch (e) { return v; } }
  function openDrawer(row) {
    if (!drawer) return;
    var data = JSON.parse(row.dataset.detail || "[]");
    body.textContent = "";
    data.forEach(function (pair) {
      var k = pair[0], v = pair[1]; if (v === null || v === "") return;
      var dt = document.createElement("dt"); dt.textContent = k;
      var dd = document.createElement("dd");
      if (k === "Before" || k === "After") { var pre = document.createElement("pre"); pre.textContent = pretty(v); dd.appendChild(pre); }
      else dd.textContent = v;
      body.appendChild(dt); body.appendChild(dd);
    });
    opener = row; drawer.hidden = false; $("[data-close-drawer]", drawer).focus();
  }
  function closeDrawer() { if (drawer && !drawer.hidden) { drawer.hidden = true; if (opener) opener.focus(); } }
  $$("tr[data-detail]").forEach(function (row) {
    row.addEventListener("click", function () { openDrawer(row); });
    row.addEventListener("keydown", function (e) { if (e.key === "Enter") openDrawer(row); });
  });
  var closeBtn = $("[data-close-drawer]"); if (closeBtn) closeBtn.addEventListener("click", closeDrawer);

  /* Command palette */
  var palette = $("[data-palette]"), commands = [];
  try { commands = JSON.parse(document.body.dataset.commands || "[]"); } catch (e) {}
  var pin = $(".palette-input"), plist = $(".palette-list"), shown = [], active = 0;
  function render() {
    var q = pin.value.trim().toLowerCase();
    shown = commands.filter(function (c) { return !q || c.label.toLowerCase().indexOf(q) !== -1 || c.hint.toLowerCase().indexOf(q) !== -1; });
    active = Math.min(active, Math.max(0, shown.length - 1));
    plist.textContent = "";
    shown.forEach(function (c, i) {
      var li = document.createElement("li"); li.setAttribute("role", "option");
      if (i === active) li.className = "is-active";
      var a = document.createElement("span"); a.textContent = c.label;
      var b = document.createElement("span"); b.className = "muted"; b.textContent = c.hint;
      li.appendChild(a); li.appendChild(b);
      li.addEventListener("click", function () { location.href = c.url; });
      plist.appendChild(li);
    });
  }
  function openPalette() { if (!palette) return; palette.hidden = false; pin.value = ""; active = 0; render(); pin.focus(); }
  function closePalette() { if (palette) palette.hidden = true; }
  $$("[data-open-palette]").forEach(function (b) { b.addEventListener("click", openPalette); });
  if (pin) {
    pin.addEventListener("input", function () { active = 0; render(); });
    pin.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { active = Math.min(shown.length - 1, active + 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(0, active - 1); render(); e.preventDefault(); }
      else if (e.key === "Enter" && shown[active]) location.href = shown[active].url;
    });
    palette.addEventListener("click", function (e) { if (e.target === palette) closePalette(); });
  }

  /* Keyboard: / search, j/k rows, g then o/a/s to jump, Ctrl+K palette, Esc closes */
  var pendingG = false, focusIdx = -1;
  function typing(t) { return t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA" || t.isContentEditable); }
  function go(label) { var c = commands.filter(function (x) { return x.label === label; })[0]; if (c) location.href = c.url; }
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); return; }
    if (e.key === "Escape") { closePalette(); closeDrawer(); return; }
    if (typing(e.target) || e.ctrlKey || e.metaKey || e.altKey) return;
    if (pendingG) { pendingG = false; var map = { o: "Dashboard", a: "Audit log", s: "Settings" }; if (map[e.key]) go(map[e.key]); return; }
    if (e.key === "g") { pendingG = true; setTimeout(function () { pendingG = false; }, 1200); return; }
    if (e.key === "/") { var s = $("[data-search]"); if (s) { e.preventDefault(); s.focus(); } return; }
    if (e.key === "j" || e.key === "k") {
      var rows = $$("table.data tbody tr[data-detail]"); if (!rows.length) return;
      if (rows[focusIdx]) rows[focusIdx].classList.remove("is-focus");
      focusIdx = Math.max(0, Math.min(rows.length - 1, focusIdx + (e.key === "j" ? 1 : -1)));
      rows[focusIdx].classList.add("is-focus"); rows[focusIdx].focus(); rows[focusIdx].scrollIntoView({ block: "nearest" });
    }
  });
})();