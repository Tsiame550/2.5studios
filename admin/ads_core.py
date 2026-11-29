"""Adverts: where they can appear, how an upload is checked, and how the public site finds the ad to show.

The public site only needs `pick()` and `click()`; the console screens (ads.py) add the rest. Adding a new
spot on the site is one entry in PLACEMENTS plus one `ad_slot(ad_for("key"), ...)` call in a template.
"""
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
import uuid

from flask import current_app

from .db import get_db
from .security import staff_role


@dataclass(frozen=True)
class Placement:
    key: str
    label: str
    where: str          # plain-English location, shown in the console
    size: str           # what to upload, shown next to the file picker


PLACEMENTS = {p.key: p for p in (
    Placement("landing_feature", "Landing page · feature card",
              "Home page, under the main button.",
              "1280 × 720 px (16:9)."),
    Placement("discover_banner", "Discover · top banner",
              "Top of Discover, above the filters.",
              "2400 × 600 px (4:1). Phones show it as 16:9, so keep the important part in the middle."),
)}

STATUSES = ("draft", "live", "paused")
IMAGE_TYPES = {"jpg": "image", "png": "image", "webp": "image"}
VIDEO_TYPES = {"mp4": "video", "webm": "video"}
MAX_IMAGE = 5 * 1024 * 1024
MAX_VIDEO = 30 * 1024 * 1024
LIMITS = {"name": 80, "headline": 70, "body": 140, "cta_label": 24, "alt_text": 140, "link_url": 500}

# Which ads are on right now: published, and inside their (optional) UTC date range.
LIVE_SQL = ("status = 'live' AND (starts_at IS NULL OR starts_at <= date('now')) "
            "AND (ends_at IS NULL OR ends_at >= date('now'))")


# --------------------------------------------------------------------------- #
# Public site
# --------------------------------------------------------------------------- #
def pick(placement):
    """One live ad for this spot (chosen at random when several are live), or None. Counts a view,
    except for staff, so previewing never skews the numbers."""
    row = get_db().execute(f"SELECT * FROM ads WHERE placement = ? AND {LIVE_SQL} ORDER BY RANDOM() LIMIT 1",
                           (placement,)).fetchone()
    if row is not None and staff_role() is None:
        db = get_db()
        db.execute("UPDATE ads SET views = views + 1 WHERE id = ?", (row["id"],))
        db.commit()
    return row


def click(ad_id):
    """Where a click on this ad should go (None if there is no such ad or it has no link). Counts it if live.
    Creator and listing links are looked up now, so a renamed creator or a removed listing never 404s."""
    db = get_db()
    row = db.execute(f"SELECT link_url, link_type, link_creator_id, link_product_id, ({LIVE_SQL}) AS is_live "
                     "FROM ads WHERE id = ?", (ad_id,)).fetchone()
    if row is None or not row["link_url"]:
        return None
    target = row["link_url"]
    if row["link_type"] == "creator":
        who = db.execute("SELECT username FROM users WHERE id = ? AND role = 'creator'",
                         (row["link_creator_id"],)).fetchone()
        target = f"/u/{who['username']}" if who else "/discover"
    elif row["link_type"] == "product":
        found = db.execute("SELECT id FROM products WHERE id = ? AND active = 1", (row["link_product_id"],)).fetchone()
        target = f"/product/{found['id']}" if found else "/discover"
    if row["is_live"]:
        db.execute("UPDATE ads SET clicks = clicks + 1 WHERE id = ?", (ad_id,))
        db.commit()
    return target


def state_of(row):
    """What staff should see: live, scheduled, ended, paused or draft."""
    if row["status"] != "live":
        return row["status"]
    today = datetime.now(timezone.utc).date().isoformat()
    if row["starts_at"] and row["starts_at"] > today:
        return "scheduled"
    if row["ends_at"] and row["ends_at"] < today:
        return "ended"
    return "live"


# --------------------------------------------------------------------------- #
# Checking what staff submit
# --------------------------------------------------------------------------- #
def clean_link(raw):
    """A site path (/discover) or a full http(s) address. Anything else (javascript:, data:, //host) is refused."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if len(raw) > LIMITS["link_url"] or re.search(r"[\s\x00-\x1f\\]", raw):
        raise ValueError("Link: use a plain web address with no spaces.")
    if raw.startswith("/") and not raw.startswith("//"):
        return raw
    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc and "@" not in parsed.netloc:
        return raw
    raise ValueError("Link: start with https:// (or / for a page on this site).")


LINK_TYPES = ("none", "creator", "product", "custom")


def link_choices():
    """What staff can pick as a click target: creators (most active listings first) and every active listing,
    grouped under its creator in the same order. Returns (creators, product_groups)."""
    db = get_db()
    creators = db.execute(
        "SELECT u.id, u.username, COUNT(p.id) AS listings FROM users u "
        "LEFT JOIN products p ON p.seller_id = u.id AND p.active = 1 WHERE u.role = 'creator' "
        "GROUP BY u.id ORDER BY listings DESC, u.username COLLATE NOCASE").fetchall()
    rank = {c["id"]: i for i, c in enumerate(creators)}
    products = db.execute("SELECT id, seller_id, title, category FROM products WHERE active = 1 "
                          "ORDER BY title COLLATE NOCASE").fetchall()
    groups = [{"creator": c, "products": []} for c in creators if c["listings"]]
    by_id = {g["creator"]["id"]: g for g in groups}
    for p in products:
        if p["seller_id"] in by_id:
            by_id[p["seller_id"]]["products"].append(p)
    return creators, groups


def resolve_link(link_type, creator_id, product_id, custom):
    """Check the chosen target and return (stored_url, creator_id, product_id). Raises ValueError for the form."""
    if link_type not in LINK_TYPES:
        raise ValueError("Link: choose where clicks should go.")
    db = get_db()
    if link_type == "creator":
        who = db.execute("SELECT id, username FROM users WHERE id = ? AND role = 'creator'",
                         (creator_id,)).fetchone() if str(creator_id).isdigit() else None
        if who is None:
            raise ValueError("Link: choose a creator.")
        return f"/u/{who['username']}", who["id"], None
    if link_type == "product":
        item = db.execute("SELECT id FROM products WHERE id = ? AND active = 1",
                          (product_id,)).fetchone() if str(product_id).isdigit() else None
        if item is None:
            raise ValueError("Link: choose a listing.")
        return f"/product/{item['id']}", None, item["id"]
    if link_type == "custom":
        url = clean_link(custom)
        if not url:
            raise ValueError("Link: type the address to open.")
        return url, None, None
    return "", None, None


def clean_date(raw, label):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise ValueError(f"{label}: pick a valid date.") from None


def sniff(fs):
    """Identify an upload from its first bytes (the file name and browser-sent type are not trusted).
    Returns (extension, 'image' | 'video') or (None, None)."""
    head = fs.stream.read(16)
    fs.stream.seek(0)
    if head[:3] == b"\xff\xd8\xff":
        return "jpg", "image"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp", "image"
    if head[4:8] == b"ftyp":
        return "mp4", "video"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm", "video"
    return None, None


def stream_size(fs):
    fs.stream.seek(0, 2)
    size = fs.stream.tell()
    fs.stream.seek(0)
    return size


def check_upload(fs, *, image_only=False):
    """Validate one uploaded file. Returns (ext, kind); raises ValueError with a message for the form."""
    ext, kind = sniff(fs)
    if ext is None or (image_only and kind != "image"):
        raise ValueError("Use a JPG, PNG or WebP image." if image_only
                         else "Use a JPG, PNG or WebP image, or an MP4 or WebM video.")
    limit = MAX_VIDEO if kind == "video" else MAX_IMAGE
    if stream_size(fs) > limit:
        raise ValueError(f"That {kind} is over {limit // (1024 * 1024)} MB. Compress it and try again.")
    return ext, kind


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def ads_dir():
    return Path(current_app.config["STUDIOS_ADS_DIR"])


def store(fs, ext):
    name = f"{uuid.uuid4().hex}.{ext}"
    fs.save(ads_dir() / name)
    return name


def remove_files(*names):
    for name in names:
        if name:
            try:
                (ads_dir() / name).unlink()
            except OSError:
                pass