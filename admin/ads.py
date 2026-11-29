"""Console screens for adverts: list by placement, create, edit, publish/pause, delete."""
from flask import abort, flash, g, redirect, render_template, request, url_for

from . import ads_core as core
from . import security as sec
from .audit import audit, changes
from .db import get_db
from .views import bp

FIELDS = ("placement", "name", "headline", "body", "cta_label", "link_url", "alt_text", "starts_at", "ends_at")
LINK_FIELDS = ("link_type", "link_creator_id", "link_product_id")


def _snapshot(row):
    """The editable parts of an ad, for the audit log (counters and timestamps are left out)."""
    return {k: row[k] for k in (*FIELDS, *LINK_FIELDS, "kind", "media", "poster", "status")}


def _choices():
    creators, groups = core.link_choices()
    return {"creators": creators, "product_groups": groups}


def _ad_or_404(ad_id):
    row = get_db().execute("SELECT * FROM ads WHERE id = ?", (ad_id,)).fetchone()
    if row is None:
        abort(404)
    return row


# --------------------------------------------------------------------------- #
# List
# --------------------------------------------------------------------------- #
@bp.get("/ads")
@sec.staff_required("ads.view")
def ads():
    rows = get_db().execute("SELECT * FROM ads ORDER BY id DESC").fetchall()
    groups = []
    for placement in core.PLACEMENTS.values():
        items = []
        for r in (r for r in rows if r["placement"] == placement.key):
            items.append({"ad": r, "state": core.state_of(r),
                          "ctr": f"{r['clicks'] / r['views'] * 100:.1f}%" if r["views"] else "—"})
        groups.append({"placement": placement, "items": items,
                       "live": sum(1 for i in items if i["state"] == "live")})
    return render_template("admin/ads.html", groups=groups)


# --------------------------------------------------------------------------- #
# Create and edit
# --------------------------------------------------------------------------- #
def _read_form(existing=None):
    """Check everything submitted. Returns (values, uploads, errors); nothing is saved here."""
    form, files, errors = request.form, request.files, []
    values = {k: form.get(k, "").strip() for k in FIELDS}
    if values["placement"] not in core.PLACEMENTS:
        errors.append("Placement: choose where the ad should appear.")
    for key in ("name", "headline", "body", "cta_label", "alt_text"):
        if len(values[key]) > core.LIMITS[key]:
            errors.append(f"{key.replace('_', ' ').capitalize()}: keep it under {core.LIMITS[key]} characters.")
    if not values["name"]:
        errors.append("Name: give the ad an internal name so you can find it later.")
    try:
        values["link_url"], values["link_creator_id"], values["link_product_id"] = core.resolve_link(
            form.get("link_type", "none"), form.get("link_creator_id"), form.get("link_product_id"),
            values["link_url"])
        values["link_type"] = form.get("link_type", "none")
    except ValueError as exc:
        errors.append(str(exc))
        values["link_type"], values["link_creator_id"], values["link_product_id"] = "none", None, None
    if values["cta_label"] and not values["link_url"] and not any("Link:" in e for e in errors):
        errors.append("Button text needs a link to point to.")
    try:
        values["starts_at"] = core.clean_date(values["starts_at"], "Start date")
        values["ends_at"] = core.clean_date(values["ends_at"], "End date")
    except ValueError as exc:
        errors.append(str(exc))
    if values["starts_at"] and values["ends_at"] and values["ends_at"] < values["starts_at"]:
        errors.append("End date: it can't be before the start date.")

    uploads = {}
    media, poster = files.get("media"), files.get("poster")
    kind = existing["kind"] if existing else None
    if media and media.filename:
        try:
            ext, kind = core.check_upload(media)
            uploads["media"] = (media, ext)
        except ValueError as exc:
            errors.append(f"Media: {exc}")
    elif existing is None:
        errors.append("Media: choose an image or a video.")
    values["kind"] = kind
    if poster and poster.filename:
        if kind == "video":
            try:
                uploads["poster"] = (poster, core.check_upload(poster, image_only=True)[0])
            except ValueError as exc:
                errors.append(f"Poster: {exc}")
        else:
            errors.append("Poster: only videos use a poster image.")
    if kind == "image" and not values["alt_text"]:
        errors.append("Description: describe the image for people using screen readers.")
    return values, uploads, errors


def _save_uploads(uploads, values):
    """Write the accepted files to disk and fill in the file columns. Returns the names written."""
    written = []
    if "media" in uploads:
        values["media"] = core.store(*uploads["media"])
        written.append(values["media"])
    if "poster" in uploads:
        values["poster"] = core.store(*uploads["poster"])
        written.append(values["poster"])
    return written


@bp.route("/ads/new", methods=["GET", "POST"])
@sec.staff_required("ads.edit")
def ads_new():
    if request.method == "GET":
        wanted = request.args.get("placement", "")
        return render_template("admin/ads_form.html", ad=None, errors=[], placements=core.PLACEMENTS, **_choices(),
                               form={"placement": wanted if wanted in core.PLACEMENTS else ""})
    values, uploads, errors = _read_form()
    if errors:
        return render_template("admin/ads_form.html", ad=None, errors=errors, placements=core.PLACEMENTS, **_choices(),
                               form=request.form), 400
    values["media"] = values["poster"] = ""
    written = _save_uploads(uploads, values)
    db = get_db()
    try:
        cur = db.execute(
            "INSERT INTO ads (placement, name, kind, media, poster, headline, body, cta_label, link_url, alt_text, "
            "starts_at, ends_at, link_type, link_creator_id, link_product_id, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (values["placement"], values["name"], values["kind"], values["media"], values["poster"],
             values["headline"], values["body"], values["cta_label"], values["link_url"], values["alt_text"],
             values["starts_at"], values["ends_at"], values["link_type"], values["link_creator_id"],
             values["link_product_id"], g.user["id"]))
        audit("ads.create", "ad", cur.lastrowid, after={**values, "status": "draft"})
        db.commit()
    except Exception:
        db.rollback()
        core.remove_files(*written)
        raise
    flash("Saved as a draft. Publish it when it's ready.", "ok")
    return redirect(url_for("admin.ads"))


@bp.route("/ads/<int:ad_id>", methods=["GET", "POST"])
@sec.staff_required("ads.edit")
def ads_edit(ad_id):
    ad = _ad_or_404(ad_id)
    if request.method == "GET":
        return render_template("admin/ads_form.html", ad=ad, errors=[], placements=core.PLACEMENTS, **_choices(), form=ad)
    values, uploads, errors = _read_form(ad)
    if errors:
        return render_template("admin/ads_form.html", ad=ad, errors=errors, placements=core.PLACEMENTS, **_choices(),
                               form=request.form), 400
    values["media"], values["poster"] = ad["media"], ad["poster"]
    old_files = []
    if "media" in uploads:
        old_files += [ad["media"], ad["poster"]]       # a new file replaces the old one (and its poster)
        values["poster"] = ""
    if "poster" in uploads and ad["poster"] and "media" not in uploads:
        old_files.append(ad["poster"])
    written = _save_uploads(uploads, values)
    db = get_db()
    try:
        db.execute(
            "UPDATE ads SET placement=?, name=?, kind=?, media=?, poster=?, headline=?, body=?, cta_label=?, "
            "link_url=?, alt_text=?, starts_at=?, ends_at=?, link_type=?, link_creator_id=?, link_product_id=?, "
            "updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (values["placement"], values["name"], values["kind"], values["media"], values["poster"],
             values["headline"], values["body"], values["cta_label"], values["link_url"], values["alt_text"],
             values["starts_at"], values["ends_at"], values["link_type"], values["link_creator_id"],
             values["link_product_id"], ad_id))
        before, after = changes(_snapshot(ad), {**_snapshot(ad), **values})
        if not after:
            db.rollback()
            core.remove_files(*written)
            flash("Nothing to save: no changes were made.", "info")
            return redirect(url_for("admin.ads_edit", ad_id=ad_id))
        audit("ads.update", "ad", ad_id, before=before, after=after)
        db.commit()
    except Exception:
        db.rollback()
        core.remove_files(*written)
        raise
    core.remove_files(*old_files)
    flash("Ad saved.", "ok")
    return redirect(url_for("admin.ads"))


# --------------------------------------------------------------------------- #
# Publish, pause, delete
# --------------------------------------------------------------------------- #
@bp.post("/ads/<int:ad_id>/status")
@sec.staff_required("ads.publish")
def ads_status(ad_id):
    ad = _ad_or_404(ad_id)
    status = request.form.get("status", "")
    if status not in core.STATUSES:
        abort(400)
    if status != ad["status"]:
        db = get_db()
        db.execute("UPDATE ads SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (status, ad_id))
        audit("ads.status", "ad", ad_id, before={"status": ad["status"]}, after={"status": status})
        db.commit()
    flash({"live": "Published.", "paused": "Paused. It won't show until you publish it again.",
           "draft": "Moved back to draft."}[status], "ok")
    return redirect(url_for("admin.ads"))


@bp.post("/ads/<int:ad_id>/delete")
@sec.staff_required("ads.publish")
@sec.sudo_required
def ads_delete(ad_id):
    ad = _ad_or_404(ad_id)
    db = get_db()
    db.execute("DELETE FROM ads WHERE id = ?", (ad_id,))
    audit("ads.delete", "ad", ad_id, before=_snapshot(ad))
    db.commit()
    core.remove_files(ad["media"], ad["poster"])
    flash("Ad deleted.", "ok")
    return redirect(url_for("admin.ads"))