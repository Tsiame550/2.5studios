"""Console screens. Every route sits behind `staff_required(permission)` except the password prompts."""
from datetime import datetime, timedelta, timezone

from flask import (Blueprint, Response, abort, flash, g, redirect, render_template, request, session,
                   url_for)
from werkzeug.security import check_password_hash

from . import charts
from . import format as fmt
from . import security as sec
from . import settings as site_settings
from .audit import audit, changes
from .db import get_db
from .nav import visible_nav
from .tables import csv_response_body, paginate

bp = Blueprint("admin", __name__, url_prefix="/admin", template_folder="templates",
               static_folder="static", static_url_path="/static")

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; font-src 'self'; "
       "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


@bp.after_request
def harden(resp):
    """Admin pages carry private data and never need inline code, so lock them down further than the public site."""
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@bp.context_processor
def shell():
    role = sec.staff_role()
    nav = visible_nav(role) if role else []
    commands = [{"label": i["label"], "hint": i["section"], "url": url_for(i["endpoint"])} for i in nav]
    if role:
        commands.append({"label": "View public site", "hint": "Go", "url": url_for("index")})
    return {"can": sec.can, "staff_role": role, "nav": nav, "commands": commands,
            "unlock_expires": sec.unlock_expires_at(), "sudo_on": sec.sudo_active(),
            "maintenance": bool(role and site_settings.get_setting("site.maintenance")),
            "money": fmt.money, "compact_money": fmt.compact_money, "rel_time": fmt.rel_time,
            "initials": fmt.initials}


# --------------------------------------------------------------------------- #
# Password prompts: unlock (console locked) and confirm (destructive action)
# --------------------------------------------------------------------------- #
def _password_gate(purpose):
    """Shared by /unlock and /confirm: check the signed-in staff member's password, with rate limiting."""
    ip = request.remote_addr or ""
    nxt = sec.safe_admin_next(request.args.get("next") or request.form.get("next")) or url_for("admin.index")
    error, status = None, 200
    if request.method == "POST":
        if sec.recent_failures(g.user["id"], ip) >= sec.MAX_FAILS:
            error, status = "Too many wrong passwords. Wait about 15 minutes and try again.", 429
        else:
            row = get_db().execute("SELECT password_hash FROM users WHERE id = ?", (g.user["id"],)).fetchone()
            if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
                if purpose == "unlock":
                    sec.mark_unlocked()
                    audit("admin.unlock", "user", g.user["id"])
                else:
                    sec.mark_sudo()
                    audit("admin.confirm", "user", g.user["id"])
                get_db().commit()
                return redirect(nxt)
            sec.record_failure(g.user["id"], ip)
            audit("admin.password_failed", "user", g.user["id"], after={"purpose": purpose})
            if sec.recent_failures(g.user["id"], ip) >= sec.MAX_FAILS:
                audit("admin.locked_out", "user", g.user["id"])
            get_db().commit()
            error, status = "That password isn't right.", 400
    return render_template("admin/unlock.html", purpose=purpose, next=nxt, error=error), status


@bp.route("/unlock", methods=["GET", "POST"])
@sec.staff_session
def unlock():
    if sec.is_unlocked() and request.method == "GET":
        return redirect(sec.safe_admin_next(request.args.get("next")) or url_for("admin.index"))
    return _password_gate("unlock")


@bp.route("/confirm", methods=["GET", "POST"])
@sec.staff_session
def confirm():
    if not sec.is_unlocked():
        return redirect(url_for("admin.unlock", next=request.full_path.rstrip("?")))
    return _password_gate("confirm")


@bp.post("/lock")
@sec.staff_session
def lock_console():
    sec.lock()
    audit("admin.lock", "user", g.user["id"])
    get_db().commit()
    flash("Console locked.", "info")
    return redirect(url_for("admin.unlock"))


# --------------------------------------------------------------------------- #
# Overview
# --------------------------------------------------------------------------- #
WINDOW = 30   # days shown, compared with the 30 days before them (all by UTC day)
CATEGORY_NAMES = {"beat": "Beats", "song": "Songs", "sample_pack": "Sample packs", "tool": "Music tools"}


def _series(db, table, agg, where="1=1"):
    """(days, values, previous_total): one value per UTC day for the last WINDOW days, plus the total of the
    WINDOW days before that. Days with nothing in them are zero, so charts never skip a day."""
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=i) for i in range(2 * WINDOW - 1, -1, -1)]
    rows = db.execute(
        f"SELECT date(created_at) AS d, COALESCE({agg}, 0) AS v FROM {table} "
        f"WHERE {where} AND date(created_at) >= ? GROUP BY d", (days[0].isoformat(),)).fetchall()
    by_day = {r["d"]: r["v"] for r in rows}
    values = [by_day.get(d.isoformat(), 0) for d in days]
    return days[WINDOW:], values[WINDOW:], sum(values[:WINDOW])


def _delta(current, previous):
    if not current and not previous:
        return {"text": "No activity yet", "tone": "flat"}
    if not previous:
        return {"text": "Nothing in the previous 30 days", "tone": "up"}
    pct = (current - previous) / previous * 100
    if abs(pct) < 0.05:
        return {"text": "No change vs previous 30 days", "tone": "flat"}
    return {"text": f"{'↑' if pct > 0 else '↓'} {abs(pct):.1f}% vs previous 30 days",
            "tone": "up" if pct > 0 else "down"}


def _chart_pane(days, values, label, fmt_value):
    top = max(values)
    peak = {"value": fmt_value(top), "day": fmt.short_date(days[values.index(top)])} if top else None
    return {"svg": charts.area_chart(values, label), "peak": peak}


def _category_breakdown(db):
    start = (datetime.now(timezone.utc).date() - timedelta(days=WINDOW - 1)).isoformat()
    rows = db.execute(
        "SELECT p.category AS c, SUM(pu.price_cents) AS v FROM purchases pu JOIN products p ON p.id = pu.product_id "
        "WHERE date(pu.created_at) >= ? GROUP BY p.category HAVING v > 0 ORDER BY v DESC", (start,)).fetchall()
    total = sum(r["v"] for r in rows)
    parts = [(CATEGORY_NAMES.get(r["c"], str(r["c"]).replace("_", " ").capitalize()), r["v"]) for r in rows[:5]]
    if len(rows) > 5:
        parts.append(("Other", sum(r["v"] for r in rows[5:])))
    return {"total": total, "svg": charts.donut([v for _, v in parts]),
            "parts": [{"label": l, "amount": fmt.money(v), "pct": round(v / total * 100)} for l, v in parts]}


@bp.get("/")
@sec.staff_required("admin.view")
def index():
    db = get_db()
    spec = [("Revenue", "purchases", "SUM(price_cents)", "1=1", fmt.money),
            ("Sales", "purchases", "COUNT(*)", "1=1", lambda n: f"{n:,}"),
            ("Plays", "events", "COUNT(*)", "kind = 'play'", lambda n: f"{n:,}"),
            ("New accounts", "users", "COUNT(*)", "1=1", lambda n: f"{n:,}")]
    metrics, series = [], {}
    for label, table, agg, where, show in spec:
        days, values, previous = _series(db, table, agg, where)
        current = sum(values)
        metrics.append({"label": label, "value": show(current), "delta": _delta(current, previous),
                        "spark": charts.sparkline(values)})
        series[label] = (days, values)
    days = series["Revenue"][0]
    chart = {"labels": [fmt.short_date(days[i]) for i in (0, 7, 14, 21, WINDOW - 1)],
             "revenue": _chart_pane(days, series["Revenue"][1], "Daily revenue, last 30 days", fmt.money),
             "plays": _chart_pane(days, series["Plays"][1], "Daily plays, last 30 days", lambda n: f"{n:,}")}
    listings = db.execute(
        "SELECT p.id, p.title, p.category, p.price_cents, p.active, u.username AS creator, "
        "       (SELECT COUNT(*) FROM purchases WHERE product_id = p.id) AS sales, "
        "       (SELECT COUNT(*) FROM events WHERE product_id = p.id AND kind = 'play') AS plays "
        "FROM products p JOIN users u ON u.id = p.seller_id "
        "ORDER BY sales DESC, plays DESC, p.id DESC LIMIT 6").fetchall()
    orders = db.execute(
        "SELECT pu.id, pu.price_cents, pu.created_at, p.title, u.username AS buyer FROM purchases pu "
        "JOIN products p ON p.id = pu.product_id JOIN users u ON u.id = pu.user_id "
        "ORDER BY pu.id DESC LIMIT 6").fetchall()
    totals = db.execute(
        "SELECT (SELECT COUNT(*) FROM users) AS users, "
        "       (SELECT COUNT(*) FROM users WHERE role = 'creator') AS creators, "
        "       (SELECT COUNT(*) FROM products WHERE active = 1) AS listings, "
        "       (SELECT COUNT(*) FROM purchases) AS sales, "
        "       (SELECT COALESCE(SUM(price_cents), 0) FROM purchases) AS revenue").fetchone()
    recent = []
    if sec.can("audit.view"):
        recent = db.execute("SELECT id, at, actor_name, action, target_type, target_id "
                            "FROM admin_audit ORDER BY id DESC LIMIT 8").fetchall()
    return render_template("admin/index.html", metrics=metrics, chart=chart, breakdown=_category_breakdown(db),
                           listings=listings, orders=orders, totals=totals, recent=recent,
                           category_names=CATEGORY_NAMES)


@bp.get("/listening")
@sec.staff_required("metrics.view")
def listening_metrics():
    rows = get_db().execute(
        "SELECT day, event, total FROM listening_metrics WHERE day >= date('now', '-29 days') "
        "ORDER BY day DESC"
    ).fetchall()
    daily, totals = {}, {}
    for row in rows:
        event, total = row["event"], row["total"]
        daily.setdefault(row["day"], {})[event] = total
        totals[event] = totals.get(event, 0) + total

    def rate(part, whole):
        return f"{part / whole:.1%}" if whole else "—"

    searches = totals.get("search", 0) + totals.get("search_empty", 0)
    conversions = totals.get("search_converted", 0)
    attempts = totals.get("preview_attempt", 0)
    starts = totals.get("preview_started", 0)
    failures = totals.get("preview_failed", 0)
    saves = totals.get("saved_after_preview", 0)
    metrics = [
        ("Search to preview", rate(conversions, searches), f"{conversions:,} of {searches:,} searches"),
        ("Preview failure rate", rate(failures, attempts), f"{failures:,} of {attempts:,} attempts"),
        ("Save after listening", rate(saves, starts), f"{saves:,} saves after {starts:,} starts"),
    ]
    return render_template("admin/listening.html", metrics=metrics, daily=daily)


# --------------------------------------------------------------------------- #
# Audit log
# --------------------------------------------------------------------------- #
AUDIT_SORTS = {"at": "a.id {dir}", "actor": "a.actor_name COLLATE NOCASE {dir}, a.id DESC",
               "action": "a.action {dir}, a.id DESC", "target": "a.target_type {dir}, a.target_id, a.id DESC"}
AUDIT_SELECT = ("SELECT a.id, a.at, a.actor_id, a.actor_name, a.action, a.target_type, a.target_id, "
                "a.before_json, a.after_json, a.ip, a.user_agent FROM admin_audit a")


def _audit_filters():
    where, params = [], []
    q = request.args.get("q", "").strip()
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(a.action LIKE ? ESCAPE '\\' OR a.actor_name LIKE ? ESCAPE '\\' "
                     "OR a.target_id LIKE ? ESCAPE '\\' OR a.ip LIKE ? ESCAPE '\\')")
        params += [like] * 4
    area = request.args.get("area", "").strip()
    if area:
        where.append("a.action LIKE ? ESCAPE '\\'")
        params.append(area.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%")
    for name, op in (("from", ">="), ("to", "<")):
        day = request.args.get(name, "").strip()
        if len(day) == 10 and day[4] == day[7] == "-" and day.replace("-", "").isdigit():
            where.append(f"a.at {op} " + ("?" if name == "from" else "date(?, '+1 day')"))
            params.append(day)
    return (" WHERE " + " AND ".join(where)) if where else "", params


@bp.get("/audit")
@sec.staff_required("audit.view")
def audit_log():
    db = get_db()
    clause, params = _audit_filters()
    if request.args.get("format") == "csv":
        rows = db.execute(f"{AUDIT_SELECT}{clause} ORDER BY a.id DESC LIMIT 50000", params).fetchall()
        audit("audit.export", "audit", "", after={"rows": len(rows), "filters": dict(request.args)})
        db.commit()
        body = csv_response_body(
            ["id", "at_utc", "actor", "action", "target_type", "target_id", "before", "after", "ip"],
            [[r["id"], r["at"], r["actor_name"], r["action"], r["target_type"], r["target_id"],
              r["before_json"], r["after_json"], r["ip"]] for r in rows])
        return Response(body, mimetype="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'})
    page = paginate(db, f"{AUDIT_SELECT}{clause}", f"SELECT COUNT(*) FROM admin_audit a{clause}", params,
                    AUDIT_SORTS, "at")
    areas = [r[0] for r in db.execute(
        "SELECT DISTINCT substr(action, 1, instr(action, '.') - 1) FROM admin_audit WHERE instr(action, '.') > 0 "
        "ORDER BY 1")]
    return render_template("admin/audit.html", page=page, areas=areas, args=request.args)


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@bp.route("/settings", methods=["GET", "POST"])
@sec.staff_required("settings.edit")
def settings():
    if request.method == "POST":
        return _save_settings()
    values = site_settings.all_settings()
    return render_template("admin/settings.html", values=values, registry=_general_settings(),
                           payments_enabled=values[site_settings.PAYMENTS_ENABLED] is True)


def _general_settings():
    return {key: setting for key, setting in site_settings.SETTINGS.items()
            if key != site_settings.PAYMENTS_ENABLED}


@bp.post("/settings/payments")
@sec.staff_required("settings.edit")
@sec.sudo_required
def set_payments():
    desired = request.form.get("enabled")
    if desired not in ("0", "1"):
        abort(400)
    enabled = desired == "1"
    key = site_settings.PAYMENTS_ENABLED
    current = site_settings.get_setting(key) is True
    if current != enabled:
        site_settings.save(key, enabled, g.user["id"])
        audit("settings.update", "setting", key, before={key: current}, after={key: enabled})
        get_db().commit()
    message = ("Switch on. Paid checkout is waiting for M-Pesa to be connected."
               if enabled else "Paid checkout is off. Free downloads are available.")
    flash(message, "ok")
    return redirect(url_for("admin.settings"))


@sec.sudo_required
def _save_settings():
    current = site_settings.all_settings()
    submitted, errors = {}, []
    for key, setting in _general_settings().items():
        try:
            submitted[key] = site_settings.parse(setting, request.form.get(key, ""))
        except site_settings.SettingError as exc:
            errors.append(str(exc))
    if errors:
        for message in errors:
            flash(message, "error")
        return redirect(url_for("admin.settings"))
    changed = [k for k in submitted if submitted[k] != current[k]]
    if not changed:
        flash("Nothing to save: no settings were changed.", "info")
        return redirect(url_for("admin.settings"))
    for key in changed:
        site_settings.save(key, submitted[key], g.user["id"])
        before, after = changes({key: current[key]}, {key: submitted[key]})
        audit("settings.update", "setting", key, before=before, after=after)
    get_db().commit()
    flash(f"Saved {len(changed)} setting{'s' if len(changed) != 1 else ''}.", "ok")
    return redirect(url_for("admin.settings"))