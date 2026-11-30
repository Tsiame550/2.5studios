"""2.5 Studios - marketplace for beats, songs, sample packs and music tools."""
import math
import os
import random
import re
import secrets
import sqlite3
import struct
import uuid
import wave
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

import click

import migrations
from admin import ad_click, enforce_maintenance, init_admin, pick_ad
from admin.settings import PAYMENTS_ENABLED, get_setting
from flask import (Flask, abort, flash, g, jsonify, make_response, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

try:  # Cover processing (square crop + thumbnails) needs Pillow; without it covers are stored as uploaded
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover
    Image = ImageOps = None

try:  # Google sign-in is optional: needs `pip install Authlib requests` + env vars
    from authlib.integrations.flask_client import OAuth
except ImportError:  # pragma: no cover
    OAuth = None

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("STUDIOS_DATA_DIR", BASE_DIR / "instance"))
PUBLIC_DIR = DATA_DIR / "uploads" / "public"     # covers + audio previews (served openly)
PRIVATE_DIR = DATA_DIR / "uploads" / "private"   # the files people pay for (gated)
THUMB_DIR = PUBLIC_DIR / "thumbs"                # 480px square versions of covers, used on Discover
AVATAR_DIR = PUBLIC_DIR / "avatars"              # profile pictures (square WebP)
ADS_DIR = PUBLIC_DIR / "ads"                     # advert images and videos (managed in the admin console)

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
    MAX_CONTENT_LENGTH=250 * 1024 * 1024,  # 250 MB per request
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

# Behind a tunnel or reverse proxy (set TRUST_PROXY=1): trust its forwarded address and https, so the audit log and
# the login rate limit see the real visitor, and session cookies are only sent over https.
if os.environ.get("TRUST_PROXY") == "1":
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config["SESSION_COOKIE_SECURE"] = True

GOOGLE_ENABLED = bool(OAuth and os.environ.get("GOOGLE_CLIENT_ID")
                      and os.environ.get("GOOGLE_CLIENT_SECRET"))
oauth = None
if GOOGLE_ENABLED:
    oauth = OAuth(app)
    oauth.register(
        name="google",
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

CATEGORIES = {
    "beat": "Beats",
    "song": "Songs",
    "sample_pack": "Sample Packs",
    "tool": "Music Tools",
}
LICENSES = {
    "basic": {
        "name": "Basic licence",
        "blurb": "Commercial use with entry-level limits. Best for first releases.",
        "summary": "Commercial use up to 100k streams",
        "terms": [
            ("Commercial use", "Yes, within the limits below"),
            ("Audio streams", "Up to 100,000"),
            ("Sales and downloads", "Up to 2,500 copies"),
            ("Music videos", "1 video"),
            ("Live performances", "Non-profit shows only"),
            ("Radio and TV", "Not included"),
        ],
    },
    "premium": {
        "name": "Premium licence",
        "blurb": "Commercial use with much higher limits, for serious releases.",
        "summary": "Commercial use up to 1M streams",
        "terms": [
            ("Commercial use", "Yes, with higher limits"),
            ("Audio streams", "Up to 1,000,000"),
            ("Sales and downloads", "Up to 25,000 copies"),
            ("Music videos", "Up to 5 videos"),
            ("Live performances", "Paid and non-profit shows"),
            ("Radio and TV", "Broadcast allowed"),
        ],
    },
}
LEGACY_LICENSES = {"personal": "basic", "commercial": "basic", "": "basic"}   # older listings
EXCLUSIVITY = {
    False: ("Non-exclusive", "Can be licensed to many buyers. The seller keeps ownership and may sell it again."),
    True: ("Exclusive", "Sold to one buyer only. After purchase it is removed from the store and the seller will not license it to anyone else."),
}
FORMATS = ("MP3", "WAV", "FLAC", "Stems", "MIDI", "Project files")
FORMAT_BY_EXT = {"mp3": "MP3", "wav": "WAV", "flac": "FLAC", "aif": "AIFF", "aiff": "AIFF", "mid": "MIDI",
                 "midi": "MIDI", "zip": "ZIP archive", "rar": "RAR archive", "7z": "7z archive", "pdf": "PDF"}
LICENSE_NOT_ALLOWED = (
    "Reselling, sharing or giving away the audio file on its own.",
    "Registering the beat with Content ID or similar systems as your own composition.",
    "Using it in hateful, unlawful or defamatory content.",
)
ROLES = {
    "listener": ("Listener", "Discover and buy beats, songs, sample packs and tools."),
    "creator": ("Creator", "Upload your music, set your prices and track your sales."),
}
MAX_COVER = 5 * 1024 * 1024       # cover images
COVER_FULL = 1000                 # px: largest stored cover (square)
COVER_THUMB = 480                 # px: Discover grid thumbnail (square, shown up to ~380px wide)
COVER_MIN = 500                   # px: shortest side we accept
COVER_CREAM = (245, 241, 230)     # page cream: fills transparent areas and the bars around a "fit" cover
COVER_MAX_PIXELS = 40_000_000     # refuse absurdly large images before decoding them
AVATAR_SIZE = 256                 # px: stored profile picture (square)
AVATAR_MIN = 100                  # px: shortest side we accept for a profile picture
MAX_PREVIEW = 10 * 1024 * 1024    # preview clips
IMAGE_EXT = {"png", "jpg", "jpeg", "webp"}
AUDIO_EXT = {"mp3", "wav", "ogg", "m4a"}
DOWNLOAD_EXT = {"zip", "rar", "7z", "mp3", "wav", "flac", "aif", "aiff", "mid", "midi", "pdf"}
DISCOVER_PAGE = 24          # cards per page on Discover ("Load more" fetches the next page)
SORTS = {
    "new": "p.created_at DESC, p.id DESC",
    "price_low": "p.price_cents ASC, p.id DESC",
    "price_high": "p.price_cents DESC, p.id DESC",
}
PAGES = {
    "about": ("About", [
        "2.5 Studios is a place for producers and artists to sell, buy and discover beats, songs, sample packs and music tools.",
        "Sellers keep control of their catalogue and set their own prices. Buyers can preview before they pay and download from their library any time.",
    ]),
    "help": ("Help", [
        "Buying: open a listing, play the preview, then choose Buy. Your files appear in your dashboard library.",
        "Selling: choose Sell, add a title, price, a preview clip and the file buyers will download.",
        "Need a hand? Use the Contact page.",
    ]),
    "terms": ("Terms", [
        "Placeholder: replace this page with your real terms of service, licensing terms and refund policy before launch.",
    ]),
    "contact": ("Contact", [
        "Placeholder: add your support email address here.",
    ]),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  role TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  seller_id INTEGER NOT NULL REFERENCES users(id),
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL,
  genre TEXT NOT NULL DEFAULT '',
  bpm INTEGER,
  musical_key TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '',
  duration_sec INTEGER,
  license TEXT NOT NULL DEFAULT 'basic',
  exclusive INTEGER NOT NULL DEFAULT 0,
  formats TEXT NOT NULL DEFAULT '',
  price_cents INTEGER NOT NULL DEFAULT 0,
  cover TEXT,
  preview TEXT,
  file TEXT NOT NULL,
  file_name TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS favorites (
  user_id INTEGER NOT NULL REFERENCES users(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, product_id)
);
CREATE TABLE IF NOT EXISTS listening_metrics (
  day TEXT NOT NULL,
  event TEXT NOT NULL,
  total INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, event)
);
CREATE TABLE IF NOT EXISTS preview_history (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  played_at TEXT NOT NULL,
  PRIMARY KEY (user_id, product_id)
);
CREATE INDEX IF NOT EXISTS idx_preview_history_recent ON preview_history(user_id, played_at DESC);
CREATE TABLE IF NOT EXISTS purchases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  price_cents INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, product_id)
);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL DEFAULT 'account',
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  is_read INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id INTEGER NOT NULL REFERENCES products(id),
  kind TEXT NOT NULL,
  user_id INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS follows (
  follower_id INTEGER NOT NULL REFERENCES users(id),
  creator_id INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (follower_id, creator_id)
);
CREATE INDEX IF NOT EXISTS idx_follows_creator ON follows(creator_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_product ON events(product_id, kind, created_at);
CREATE INDEX IF NOT EXISTS idx_products_active ON products(active, created_at);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read, created_at);
"""


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATA_DIR / "studios.db")
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_storage():
    for folder in (DATA_DIR, PUBLIC_DIR / "covers", THUMB_DIR, AVATAR_DIR, ADS_DIR, PUBLIC_DIR / "previews", PRIVATE_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DATA_DIR / "studios.db") as db:
        db.executescript(SCHEMA)
        # Older databases predate the Discover redesign: add the new columns in place.
        have = {row[1] for row in db.execute("PRAGMA table_info(products)")}
        if "tags" not in have:
            db.execute("ALTER TABLE products ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
        if "duration_sec" not in have:
            db.execute("ALTER TABLE products ADD COLUMN duration_sec INTEGER")
        if "license" not in have:
            db.execute("ALTER TABLE products ADD COLUMN license TEXT NOT NULL DEFAULT ''")
        if "exclusive" not in have:
            db.execute("ALTER TABLE products ADD COLUMN exclusive INTEGER NOT NULL DEFAULT 0")
        if "formats" not in have:
            db.execute("ALTER TABLE products ADD COLUMN formats TEXT NOT NULL DEFAULT ''")
        # Older listings used personal/commercial licences; fold them into the Basic tier.
        db.execute("UPDATE products SET license = 'basic' WHERE license NOT IN ('basic', 'premium')")
        # Public creator profiles: short bio and links.
        have_users = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        for col in ("bio", "website", "instagram", "youtube", "tiktok", "avatar"):
            if col not in have_users:
                db.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        # Accounts predate roles: anyone who already sells is a creator, everyone else a listener.
        if "role" not in {row[1] for row in db.execute("PRAGMA table_info(users)")}:
            db.execute("ALTER TABLE users ADD COLUMN role TEXT")
            db.execute("UPDATE users SET role = CASE WHEN id IN (SELECT seller_id FROM products) "
                       "THEN 'creator' ELSE 'listener' END")
        db.commit()
        migrations.run(db)   # everything added since (admin console, ...) is versioned in migrations.py


init_storage()
init_admin(app, get_db, ADS_DIR)
app.add_template_global(pick_ad, "ad_for")     # {{ ad_for("discover_banner") }}: the live ad for a spot, or None


# --------------------------------------------------------------------------- #
# Request lifecycle: current user, CSRF, headers
# --------------------------------------------------------------------------- #
@app.before_request
def load_user_and_check_csrf():
    uid = session.get("uid")
    g.user = None
    if uid:
        g.user = get_db().execute(
            "SELECT id, username, email, role, avatar, staff_role FROM users WHERE id = ?", (uid,)).fetchone()
    enforce_maintenance()
    if request.method == "POST":
        sent = request.form.get("csrf_token", "").encode()
        expected = session.get("csrf", "").encode()
        if not expected or not secrets.compare_digest(sent, expected):
            abort(400, "Your session expired. Refresh the page and try again.")
    # Signed in but never chose a world (e.g. first Google sign-in): ask once, before anything else.
    if (g.user is not None and g.user["role"] not in ROLES
            and request.endpoint not in ("choose_role", "logout", "static", "media")
            and request.blueprint != "admin"):
        return redirect(url_for("choose_role"))


@app.context_processor
def inject_helpers():
    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]
    if request.blueprint == "admin":
        return {"csrf_token": csrf_token}
    unread = 0
    if g.get("user") is not None:
        unread = get_db().execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
            (g.user["id"],)).fetchone()[0]
    role = g.user["role"] if g.get("user") is not None else None
    fav_ids = set()
    if g.get("user") is not None:
        fav_ids = {r[0] for r in get_db().execute(
            "SELECT product_id FROM favorites WHERE user_id = ?", (g.user["id"],))}
    following = set()
    if g.get("user") is not None:
        following = {r[0].lower() for r in get_db().execute(
            "SELECT u.username FROM follows f JOIN users u ON u.id = f.creator_id "
            "WHERE f.follower_id = ?", (g.user["id"],))}
    return {"following_names": following, "fav_ids": fav_ids, "FORMATS": FORMATS, "EXCLUSIVITY": EXCLUSIVITY, "csrf_token": csrf_token, "CATEGORIES": CATEGORIES, "LICENSES": LICENSES,
            "cart_count": len(cart_ids()), "unread_count": unread, "ROLES": ROLES,
            "is_creator": role == "creator", "is_listener": role == "listener",
            "home_url": home_for(role)}


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


COVER_PALETTES = [("#768064", "#2C3424"), ("#959581", "#4C583E"), ("#4C583E", "#1F251A"),
                  ("#768064", "#3A4430"), ("#B4B9AC", "#4C583E"), ("#4C583E", "#2C3424")]


@app.template_filter("cover_bg")
def cover_bg(pid):
    a, b = COVER_PALETTES[pid % len(COVER_PALETTES)]
    return f"linear-gradient(135deg, {a}, {b})"


@app.template_filter("price")
def price_filter(cents):
    return "Free" if not cents else f"${cents / 100:,.2f}"


@app.template_filter("tag_list")
def tag_list(p, limit=3):
    """Tags shown under a track: the seller's tags, or the genre if none were given."""
    tags = [t.strip() for t in (p["tags"] or "").split(",") if t.strip()]
    if not tags and p["genre"]:
        tags = [p["genre"]]
    return tags[:limit]


@app.template_filter("duration")
def duration_filter(seconds):
    if not seconds:
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


@app.template_filter("wave_peaks")
def wave_peaks(pid, bars=64):
    """Stable, good-looking placeholder waveform (bar heights in %) for a listing.

    Swap this for real peaks computed from the preview file when you add audio processing.
    """
    rnd = random.Random(pid * 7919 + 13)
    out, prev = [], 0.5
    for i in range(bars):
        x = i / (bars - 1)
        envelope = math.sin(math.pi * x) ** 0.7        # quiet at both ends, loud in the middle
        prev = 0.5 * prev + 0.5 * rnd.random()          # smooth neighbouring bars a little
        out.append(max(5, round(100 * envelope * (0.3 + 0.7 * prev))))
    return out


@app.template_global()
def license_info(p):
    """Everything a listing shows about its licence: tier, exclusivity, formats and the terms."""
    key = p["license"] if p["license"] in LICENSES else LEGACY_LICENSES.get(p["license"], "basic")
    tier = LICENSES[key]
    exclusive = bool(p["exclusive"])
    formats = [f for f in (p["formats"] or "").split(",") if f]
    if not formats:
        formats = [FORMAT_BY_EXT.get(ext_of(p["file_name"]), ext_of(p["file_name"]).upper() or "File")]
    return {"key": key, "short": key.title(), "name": tier["name"], "summary": tier["summary"],
            "terms": tier["terms"], "exclusive": exclusive,
            "exclusive_label": EXCLUSIVITY[exclusive][0], "exclusive_note": EXCLUSIVITY[exclusive][1],
            "formats": formats, "not_allowed": LICENSE_NOT_ALLOWED}


def cart_ids():
    """Product ids in this visitor's cart (stored in the session cookie)."""
    ids = session.get("cart") or []
    return [i for i in ids if isinstance(i, int)]


def notify(user_id, kind, title, body="", url=""):
    """Queue a notification. Caller commits. kind: purchase, sale, release or account."""
    get_db().execute(
        "INSERT INTO notifications (user_id, kind, title, body, url) VALUES (?, ?, ?, ?, ?)",
        (user_id, kind, title, body, url))


def record_event(product_id, kind, once=False):
    """Log a view, play or download for the seller's dashboard.

    once=True counts each browser session at most once per product and kind, so
    refreshing a page or replaying a preview doesn't inflate the numbers.
    """
    if once:
        seen = session.get("seen", [])
        key = f"{kind}:{product_id}"
        if key in seen:
            return
        session["seen"] = (seen + [key])[-40:]
    db = get_db()
    db.execute("INSERT INTO events (product_id, kind, user_id) VALUES (?, ?, ?)",
               (product_id, kind, g.user["id"] if g.user else None))
    db.commit()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Sign in to continue.", "info")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def home_for(role):
    """Where each world starts: creators land in their Studio, everyone else in Discover."""
    return url_for("dashboard") if role == "creator" else url_for("discover")


def role_required(role, message):
    """Keep the two worlds apart: a page belongs to one role, and the other is sent home."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if g.user["role"] != role:
                flash(message, "info")
                return redirect(home_for(g.user["role"]))
            return view(*args, **kwargs)
        return wrapped
    return decorator


creator_required = role_required("creator", "That page is for creators. Your account is a listener account.")
listener_required = role_required("listener", "That page is for listeners. Your account is a creator account.")


def safe_next(target):
    return target if target and target.startswith("/") and not target.startswith("//") else None


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #
def ext_of(filename):
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def file_ok(fs, allowed):
    return bool(fs and fs.filename) and ext_of(fs.filename) in allowed


def upload_size(fs):
    pos = fs.stream.tell()
    fs.stream.seek(0, os.SEEK_END)
    size = fs.stream.tell()
    fs.stream.seek(pos)
    return size


def save_upload(fs, folder, allowed):
    """Save an upload under a random name. Returns (stored_name, original_name)."""
    ext = ext_of(fs.filename)
    if ext not in allowed:
        raise ValueError("File type not allowed.")
    stored = f"{uuid.uuid4().hex}.{ext}"
    fs.save(folder / stored)
    return stored, secure_filename(fs.filename) or stored


def remove_files(*paths):
    for p in paths:
        try:
            Path(p).unlink()
        except OSError:
            pass


def read_cover(fs):
    """Decode an uploaded cover. Returns (image, None), (None, error message) or (None, None) without Pillow."""
    if Image is None:
        return None, None
    try:
        fs.stream.seek(0)
        im = Image.open(fs.stream)
        if im.width * im.height > COVER_MAX_PIXELS:
            return None, "That image is too large. Resize it to 4000 pixels or less on the long side."
        im.load()
        im = ImageOps.exif_transpose(im)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None, "We couldn't read that image. Use a PNG, JPG or WebP file."
    finally:
        fs.stream.seek(0)
    if min(im.size) < COVER_MIN:
        return None, (f"Cover must be at least {COVER_MIN}\u00d7{COVER_MIN} pixels. "
                      "1000\u00d71000 or larger looks best.")
    return im, None


def flatten_cover(im):
    """RGB copy of an image; transparent areas are filled with the page cream."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        flat = Image.new("RGB", im.size, COVER_CREAM)
        flat.paste(im, mask=im.getchannel("A"))
        return flat
    return im.convert("RGB")


def cover_square(im, size):
    """Centre-crop to a square and shrink to at most `size` px (never upscales)."""
    side = min(size, *im.size)
    return ImageOps.fit(im, (side, side), Image.LANCZOS)


def cover_fit(im, size):
    """Whole image, never cropped: scaled to fit inside a square and centred on the page cream."""
    side = min(size, max(im.size))
    box = im.copy()
    box.thumbnail((side, side), Image.LANCZOS)
    canvas = Image.new("RGB", (side, side), COVER_CREAM)
    canvas.paste(box, ((side - box.width) // 2, (side - box.height) // 2))
    return canvas


def save_cover(im):
    """Store a full-size and a thumbnail WebP under one random name. Returns the stored name."""
    name = f"{uuid.uuid4().hex}.webp"
    im = flatten_cover(im)
    cover_square(im, COVER_FULL).save(PUBLIC_DIR / "covers" / name, "WEBP", quality=88, method=4)
    cover_square(im, COVER_THUMB).save(THUMB_DIR / name, "WEBP", quality=82, method=4)
    return name


@app.template_global()
def cover_src(p, thumb=True):
    """URL for a listing's cover: the thumbnail when one exists, else the original. '' if no cover."""
    name = p["cover"]
    if not name:
        return ""
    if thumb:
        small = Path(name).stem + ".webp"
        if (THUMB_DIR / small).is_file():
            return url_for("media", kind="thumbs", filename=small)
    return url_for("media", kind="covers", filename=name)


def parse_price(raw):
    try:
        value = Decimal((raw or "0").strip() or "0")
    except InvalidOperation:
        return None
    if value < 0 or value > Decimal("999.99"):
        return None
    return int((value * 100).to_integral_value())


# --------------------------------------------------------------------------- #
# Creator profiles, follows, trending
# --------------------------------------------------------------------------- #
BIO_MAX = 280
SOCIALS = {   # key: (label, profile URL prefix, allowed hosts)
    "instagram": ("Instagram", "https://www.instagram.com/", ("instagram.com",)),
    "youtube": ("YouTube", "https://www.youtube.com/@", ("youtube.com", "youtu.be")),
    "tiktok": ("TikTok", "https://www.tiktok.com/@", ("tiktok.com",)),
}
HANDLE_RE = re.compile(r"@?[A-Za-z0-9._-]{1,40}")


def clean_link(kind, raw):
    """Validate a profile link. Returns (https URL or '', error message or None).

    Social fields take a handle (@name) or a URL on the right site; the website takes any http(s) URL.
    Only https/http links are ever stored, so a profile can't carry a javascript: link.
    """
    raw = (raw or "").strip()
    if not raw:
        return "", None
    label = "Website" if kind == "website" else SOCIALS[kind][0]
    if kind != "website":
        _, prefix, hosts = SOCIALS[kind]
        if HANDLE_RE.fullmatch(raw) and not any(h in raw.lower() for h in hosts):
            return prefix + raw.lstrip("@"), None
    candidate = raw if "://" in raw else "https://" + raw
    try:
        parts = urlparse(candidate)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "", f"{label}: that doesn't look like a link."
    if parts.scheme not in ("http", "https") or "." not in host or len(candidate) > 200 or " " in candidate:
        return "", f"{label}: that doesn't look like a link."
    if kind != "website":
        _, _, hosts = SOCIALS[kind]
        if not any(host == h or host.endswith("." + h) for h in hosts):
            return "", f"{label}: use your {label} handle or a {hosts[0]} link."
    return candidate, None


def fetch_creator(username):
    return get_db().execute(
        "SELECT id, username, role, bio, website, instagram, youtube, tiktok, avatar, created_at "
        "FROM users WHERE username = ? AND role = 'creator'", (username,)).fetchone()


def follower_count(creator_id):
    return get_db().execute("SELECT COUNT(*) FROM follows WHERE creator_id = ?", (creator_id,)).fetchone()[0]


def trending_products(limit=10, seller_id=None):
    """Most played previews. Last 7 days; if that is thin, all time. Returns (rows, heading).

    Plays by the seller themselves never count, and the play log is already once-per-session.
    """
    def query(since):
        sql = ("SELECT p.*, u.username AS seller, u.avatar AS seller_avatar, COUNT(e.id) AS plays FROM events e "
               "JOIN products p ON p.id = e.product_id JOIN users u ON u.id = p.seller_id "
               "WHERE e.kind = 'play' AND p.active = 1 AND p.preview IS NOT NULL "
               "AND (e.user_id IS NULL OR e.user_id != p.seller_id)")
        params = []
        if since:
            sql += " AND e.created_at >= datetime('now', ?)"
            params.append(since)
        if seller_id:
            sql += " AND p.seller_id = ?"
            params.append(seller_id)
        sql += " GROUP BY p.id ORDER BY plays DESC, p.id DESC LIMIT ?"
        return get_db().execute(sql, params + [limit]).fetchall()

    rows = query("-7 days")
    if len(rows) >= 3 or seller_id:
        return rows, "Trending this week"
    return query(None), "Most played"


def top_creators(limit=6):
    """Creators with live listings, ranked by plays this week, then followers."""
    return get_db().execute(
        "SELECT * FROM (SELECT u.id, u.username, u.avatar, "
        " (SELECT COUNT(*) FROM follows f WHERE f.creator_id = u.id) AS followers, "
        " (SELECT COUNT(*) FROM products p WHERE p.seller_id = u.id AND p.active = 1) AS listings, "
        " (SELECT COUNT(*) FROM events e JOIN products p ON p.id = e.product_id "
        "   WHERE p.seller_id = u.id AND e.kind = 'play' AND e.created_at >= datetime('now', '-7 days')) AS plays "
        " FROM users u WHERE u.role = 'creator') WHERE listings > 0 "
        "ORDER BY plays DESC, followers DESC, listings DESC, id LIMIT ?", (limit,)).fetchall()


@app.get("/u/<username>")
def creator(username):
    c = fetch_creator(username)
    if c is None:
        abort(404)
    db = get_db()
    products = db.execute(
        "SELECT p.*, u.username AS seller, u.avatar AS seller_avatar FROM products p JOIN users u ON u.id = p.seller_id "
        "WHERE p.seller_id = ? AND p.active = 1 ORDER BY p.created_at DESC, p.id DESC LIMIT 60",
        (c["id"],)).fetchall()
    plays = db.execute(
        "SELECT COUNT(*) FROM events e JOIN products p ON p.id = e.product_id "
        "WHERE p.seller_id = ? AND e.kind = 'play' AND (e.user_id IS NULL OR e.user_id != p.seller_id)",
        (c["id"],)).fetchone()[0]
    followers = db.execute(
        "SELECT u.username, u.role FROM follows f JOIN users u ON u.id = f.follower_id "
        "WHERE f.creator_id = ? ORDER BY f.created_at DESC, u.id DESC LIMIT 12", (c["id"],)).fetchall()
    popular, _ = trending_products(5, seller_id=c["id"])
    links = [(SOCIALS[k][0], c[k]) for k in SOCIALS if c[k]]
    if c["website"]:
        links.append(("Website", c["website"]))
    cover = next((p for p in products if p["cover"] and not p["cover"].endswith(".svg")), None)
    return render_template("creator.html", c=c, products=products, plays=plays, links=links,
                           follower_total=follower_count(c["id"]), followers=followers,
                           popular=popular, share_cover=cover,
                           is_self=g.user is not None and g.user["id"] == c["id"],
                           **row_state(products))


@app.post("/u/<username>/follow")
def follow(username):
    """Toggle following a creator. Always answers JSON."""
    if g.user is None:
        return jsonify(ok=False, login=url_for("login", next=url_for("creator", username=username))), 401
    c = fetch_creator(username)
    if c is None:
        abort(404)
    if c["id"] == g.user["id"]:
        return jsonify(ok=False, error="You can't follow yourself."), 400
    db = get_db()
    row = db.execute("SELECT 1 FROM follows WHERE follower_id = ? AND creator_id = ?",
                     (g.user["id"], c["id"])).fetchone()
    if row:
        db.execute("DELETE FROM follows WHERE follower_id = ? AND creator_id = ?", (g.user["id"], c["id"]))
    else:
        db.execute("INSERT INTO follows (follower_id, creator_id) VALUES (?, ?)", (g.user["id"], c["id"]))
        title = f"{g.user['username']} followed you"
        # Follow, unfollow, follow again shouldn't send the creator a pile of identical alerts.
        if not db.execute("SELECT 1 FROM notifications WHERE user_id = ? AND kind = 'follow' AND title = ?",
                          (c["id"], title)).fetchone():
            notify(c["id"], "follow", title,
                   url=url_for("creator", username=g.user["username"]) if g.user["role"] == "creator" else "")
    db.commit()
    return jsonify(ok=True, following=row is None, followers=follower_count(c["id"]))


@app.post("/settings/profile")
@creator_required
def save_profile():
    bio = request.form.get("bio", "").strip()
    errors = []
    if len(bio) > BIO_MAX:
        errors.append(f"Bio must be {BIO_MAX} characters or fewer.")
    values = {}
    for kind in ("website", "instagram", "youtube", "tiktok"):
        values[kind], err = clean_link(kind, request.form.get(kind))
        if err:
            errors.append(err)
    if errors:
        for e in errors:
            flash(e, "info")
        return redirect(url_for("settings"))
    db = get_db()
    db.execute("UPDATE users SET bio = ?, website = ?, instagram = ?, youtube = ?, tiktok = ? WHERE id = ?",
               (bio, values["website"], values["instagram"], values["youtube"], values["tiktok"], g.user["id"]))
    db.commit()
    flash("Profile saved.", "ok")
    return redirect(url_for("settings"))


@app.template_global()
def avatar_url(name):
    """URL for a profile picture, or '' when the person hasn't uploaded one."""
    if not name or not (AVATAR_DIR / name).is_file():
        return ""
    return url_for("media", kind="avatars", filename=name)


def save_avatar(fs):
    """Validate and store a profile picture as a centred square WebP. Returns (name, error)."""
    if Image is None:
        return None, "Profile pictures need Pillow installed on the server (pip install Pillow)."
    fs.stream.seek(0, os.SEEK_END)
    size = fs.stream.tell()
    fs.stream.seek(0)
    if size > MAX_COVER:
        return None, "That picture is too large. Keep it under 5 MB."
    try:
        im = Image.open(fs.stream)
        # Judge the file by what it contains, not its extension (.jfif, .jpe, renamed files...).
        if im.format not in ("PNG", "JPEG", "MPO", "WEBP", "GIF", "BMP"):
            return None, "Profile picture must be a PNG, JPG, WebP, GIF or BMP image."
        if im.width * im.height > COVER_MAX_PIXELS:
            return None, "That image is too large. Resize it to 4000 pixels or less on the long side."
        im.load()
        im = ImageOps.exif_transpose(im)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None, "We couldn't read that image. Use a PNG, JPG or WebP file."
    if min(im.size) < AVATAR_MIN:
        return None, f"Picture must be at least {AVATAR_MIN}\u00d7{AVATAR_MIN} pixels."
    name = f"{uuid.uuid4().hex}.webp"
    cover_square(flatten_cover(im), AVATAR_SIZE).save(AVATAR_DIR / name, "WEBP", quality=88, method=4)
    return name, None


@app.post("/settings/avatar")
@login_required
def save_avatar_route():
    db = get_db()
    old = db.execute("SELECT avatar FROM users WHERE id = ?", (g.user["id"],)).fetchone()["avatar"]
    if request.form.get("remove"):
        db.execute("UPDATE users SET avatar = '' WHERE id = ?", (g.user["id"],))
        db.commit()
        if old:
            remove_files(AVATAR_DIR / old)
        flash("Profile picture removed.", "ok")
        return redirect(url_for("settings"))
    fs = request.files.get("avatar")
    if fs is None or not fs.filename:
        flash("Choose a picture to upload.", "info")
        return redirect(url_for("settings"))
    name, err = save_avatar(fs)
    if err:
        flash(err, "info")
        return redirect(url_for("settings"))
    db.execute("UPDATE users SET avatar = ? WHERE id = ?", (name, g.user["id"]))
    db.commit()
    if old:
        remove_files(AVATAR_DIR / old)
    flash("Profile picture updated.", "ok")
    return redirect(url_for("settings"))


# --------------------------------------------------------------------------- #
# Public pages
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/dashboard")
@app.get("/sell")
def legacy_urls():
    """Old bookmarks: send each person to the right place for their role."""
    if g.user is None:
        return redirect(url_for("login", next=url_for("dashboard")))
    if g.user["role"] == "creator":
        return redirect(url_for("sell") if request.path == "/sell" else url_for("dashboard"))
    return redirect(home_for(g.user["role"]))


@app.get("/p/<slug>")
def page(slug):
    if slug not in PAGES:
        abort(404)
    title, paragraphs = PAGES[slug]
    return render_template("page.html", title=title, paragraphs=paragraphs)


@app.get("/ad/<int:ad_id>/go")
def ad_go(ad_id):
    """Advert clicks pass through here so they can be counted, then continue to the advertiser's link."""
    target = ad_click(ad_id)
    if target is None:
        abort(404)
    if g.user is None and target.startswith("/"):
        # Ads open music on this site (creator profiles, listings) only for signed-in people; others sign in first
        # and then continue to the same place.
        flash("Sign in or create an account to continue.", "info")
        target = url_for("login", next=target)
    resp = redirect(target)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.get("/media/<kind>/<filename>")
def media(kind, filename):
    if kind not in ("covers", "thumbs", "previews", "avatars", "ads"):
        abort(404)
    if kind == "previews":
        # Browsers fetch audio in several range requests; count only the first one.
        rng = request.headers.get("Range", "")
        if request.args.get("peaks") != "1" and (not rng or rng.startswith("bytes=0-")):
            row = get_db().execute("SELECT id, seller_id FROM products WHERE preview = ?",
                                   (filename,)).fetchone()
            if row and not (g.user and g.user["id"] == row["seller_id"]):
                record_event(row["id"], "play", once=True)
    # Cover and thumbnail names are random and never reused, so browsers can keep them for a month.
    return send_from_directory(PUBLIC_DIR / kind, filename,
                               max_age=None if kind == "previews" else 30 * 24 * 3600)


def like_pattern(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# --------------------------------------------------------------------------- #
# Discover: filters, facets, shelves
# --------------------------------------------------------------------------- #
PRICE_BANDS = {                       # key -> (label, min_cents, max_cents)
    "free": ("Free", 0, 0),
    "10": ("Under $10", 0, 999),
    "25": ("Under $25", 0, 2499),
    "over25": ("$25 and up", 2500, None),
}
BPM_LIMITS = (40, 300)
TEMPO_BANDS = ((40, 89), (90, 119), (120, 149), (150, 300))
SORT_LABELS = {"auto": "Recommended", "new": "Newest", "popular": "Most popular", "price_low": "Price: low to high",
               "price_high": "Price: high to low"}
# Played + bought, so a track people actually buy rises above one that is only previewed.
POPULARITY = ("(SELECT COUNT(*) FROM events e WHERE e.product_id = p.id AND e.kind = 'play' "
              "AND (e.user_id IS NULL OR e.user_id != p.seller_id))")
SALES = "(SELECT COUNT(*) FROM purchases pu WHERE pu.product_id = p.id)"
DISCOVER_SELECT = ("SELECT p.*, u.username AS seller, u.avatar AS seller_avatar, "
                   f"{POPULARITY} AS plays, {SALES} AS sales FROM products p JOIN users u ON u.id = p.seller_id")
SORTS["popular"] = "(plays + 3 * sales) DESC, p.created_at DESC, p.id DESC"


def _int_arg(name, lo, hi):
    raw = request.args.get(name, "").strip()
    try:
        return min(max(int(raw), lo), hi)
    except ValueError:
        return None


def discover_filters():
    """Read and validate every Discover filter from the query string. Unknown values are dropped."""
    a = request.args
    f = {
        "q": " ".join(a.get("q", "").split())[:80].rstrip(),
        "category": a.get("category", "") if a.get("category", "") in CATEGORIES else "",
        "sort": a.get("sort") if a.get("sort") in SORT_LABELS else "auto",
        "tag": a.get("tag", "").strip().lower()[:40],
        "key": a.get("key", "").strip()[:20],
        "bpm_min": _int_arg("bpm_min", *BPM_LIMITS),
        "bpm_max": _int_arg("bpm_max", *BPM_LIMITS),
        "price": a.get("price", "") if a.get("price", "") in PRICE_BANDS else "",
        "license": a.get("license", "") if a.get("license", "") in LICENSES else "",
        "exclusive": a.get("exclusive") == "1",
        "following": a.get("following") == "1" and g.get("user") is not None,
        "hide_owned": a.get("hide_owned") == "1" and g.get("user") is not None,
    }
    if f["bpm_min"] is not None and f["bpm_max"] is not None and f["bpm_min"] > f["bpm_max"]:
        f["bpm_min"], f["bpm_max"] = f["bpm_max"], f["bpm_min"]
    return f


def filter_params(f, **override):
    """The query-string dict for a filter set (defaults omitted), with optional overrides."""
    f = {**f, **override}
    out = {}
    for k in ("q", "category", "tag", "key", "price", "license"):
        if f.get(k):
            out[k] = f[k]
    if f.get("sort") and f["sort"] != "auto":
        out["sort"] = f["sort"]
    for k in ("bpm_min", "bpm_max"):
        if f.get(k) is not None:
            out[k] = f[k]
    for k in ("exclusive", "following", "hide_owned"):
        if f.get(k):
            out[k] = "1"
    return out


def tag_clause(tag):
    """SQL for 'this product has this genre or tag' (tags are stored comma separated)."""
    inner = like_pattern(tag)[1:-1]                     # escaped, without the outer % wildcards
    return ("(LOWER(p.genre) = ? OR (',' || REPLACE(LOWER(p.tags), ', ', ',') || ',') LIKE ? ESCAPE '\\')",
            [tag, f"%,{inner},%"])


def discover_where(f):
    sql, params = " WHERE p.active = 1", []
    if f["category"]:
        sql += " AND p.category = ?"; params.append(f["category"])
    for term in dict.fromkeys(f["q"].split()):
        sql += (" AND (p.title LIKE ? ESCAPE '\\' OR p.genre LIKE ? ESCAPE '\\' "
                "OR p.tags LIKE ? ESCAPE '\\' OR u.username LIKE ? ESCAPE '\\')")
        params.extend([like_pattern(term)] * 4)
    if f["tag"]:
        clause, extra = tag_clause(f["tag"])
        sql += " AND " + clause; params += extra
    if f["key"]:
        sql += " AND LOWER(p.musical_key) = LOWER(?)"; params.append(f["key"])
    if f["bpm_min"] is not None:
        sql += " AND p.bpm >= ?"; params.append(f["bpm_min"])
    if f["bpm_max"] is not None:
        sql += " AND p.bpm IS NOT NULL AND p.bpm <= ?"; params.append(f["bpm_max"])
    if f["price"]:
        _, lo, hi = PRICE_BANDS[f["price"]]
        sql += " AND p.price_cents >= ?"; params.append(lo)
        if hi is not None:
            sql += " AND p.price_cents <= ?"; params.append(hi)
    if f["license"]:
        sql += " AND p.license = ?"; params.append(f["license"])
    if f["exclusive"]:
        sql += " AND p.exclusive = 1"
    if f["following"]:
        sql += " AND p.seller_id IN (SELECT creator_id FROM follows WHERE follower_id = ?)"; params.append(g.user["id"])
    if f["hide_owned"]:
        sql += (" AND p.id NOT IN (SELECT product_id FROM purchases WHERE user_id = ?) AND p.seller_id != ?")
        params += [g.user["id"], g.user["id"]]
    return sql, params


def discover_order(f):
    if f["sort"] != "auto":
        return SORTS[f["sort"]], []
    if not f["q"]:
        return SORTS["new"], []
    q = f["q"]
    return (
        "CASE WHEN p.title = ? COLLATE NOCASE THEN 0 "
        "WHEN p.title LIKE ? ESCAPE '\\' THEN 1 "
        "WHEN u.username = ? COLLATE NOCASE THEN 2 ELSE 3 END, " + SORTS["new"],
        [q, like_pattern(q), q],
    )


def discover_facets():
    """What the filter panel can offer, from the live catalogue: top genres/tags, keys, BPM range, licences."""
    rows = get_db().execute(
        "SELECT genre, tags, musical_key, bpm, license, exclusive FROM products WHERE active = 1 LIMIT 5000").fetchall()
    tags, keys, bpms, licences = {}, {}, [], set()
    for r in rows:
        seen = set()
        for raw in [r["genre"]] + (r["tags"] or "").split(","):
            t = (raw or "").strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                entry = tags.setdefault(t.lower(), [t, 0])
                entry[1] += 1
        k = (r["musical_key"] or "").strip()
        if k:
            keys.setdefault(k.lower(), [k, 0])[1] += 1
        if r["bpm"]:
            bpms.append(r["bpm"])
        if r["license"]:
            licences.add(r["license"])
    top_tags = sorted(tags.values(), key=lambda x: (-x[1], x[0].lower()))[:14]
    return {
        "tags": [(t[0], t[1]) for t in top_tags],
        "musical_keys": sorted((v[0] for v in keys.values()), key=str.lower),
        "bpm": (min(bpms), max(bpms)) if bpms else None,
        "tempo_bands": [(lo, hi) for lo, hi in TEMPO_BANDS if any(lo <= bpm <= hi for bpm in bpms)],
        "licences": [k for k in LICENSES if k in licences],
        "any_exclusive": any(r["exclusive"] for r in rows),
    }


def filter_chips(f):
    """Active filters as (label, url-without-it) so each one can be removed on its own."""
    def drop(**kw):
        return url_for("discover", **filter_params(f, **kw))
    chips = []
    if f["q"]:
        chips.append((f"“{f['q']}”", drop(q="")))
    if f["category"]:
        chips.append((CATEGORIES[f["category"]], drop(category="")))
    if f["tag"]:
        chips.append((f["tag"].title() if f["tag"].islower() else f["tag"], drop(tag="")))
    if f["key"]:
        chips.append((f"Key: {f['key']}", drop(key="")))
    if f["bpm_min"] is not None or f["bpm_max"] is not None:
        lo, hi = f["bpm_min"], f["bpm_max"]
        label = f"{lo}–{hi} BPM" if lo is not None and hi is not None else (f"{lo}+ BPM" if lo is not None else f"Up to {hi} BPM")
        chips.append((label, drop(bpm_min=None, bpm_max=None)))
    if f["price"]:
        chips.append((PRICE_BANDS[f["price"]][0], drop(price="")))
    if f["license"]:
        chips.append((LICENSES[f["license"]]["name"], drop(license="")))
    if f["exclusive"]:
        chips.append(("Exclusive only", drop(exclusive=False)))
    if f["following"]:
        chips.append(("From creators I follow", drop(following=False)))
    if f["hide_owned"]:
        chips.append(("Hiding what I own", drop(hide_owned=False)))
    if f["sort"] != "auto":
        chips.append((SORT_LABELS[f["sort"]], drop(sort="auto")))
    return chips


def is_default_view(f):
    """True for the plain landing view: shelves are shown instead of a bare result list."""
    return not (f["q"] or f["category"] or f["tag"] or f["key"] or f["bpm_min"] is not None or f["bpm_max"] is not None
                or f["price"] or f["license"] or f["exclusive"] or f["following"] or f["hide_owned"]) and f["sort"] == "auto"


def shelf(where, params, order="p.created_at DESC, p.id DESC", limit=12):
    return get_db().execute(f"{DISCOVER_SELECT} WHERE p.active = 1 AND {where} ORDER BY {order} LIMIT ?",
                            list(params) + [limit]).fetchall()


@app.get("/discover")
def discover():
    f = discover_filters()
    try:
        page = min(max(int(request.args.get("page", "1")), 1), 500)
    except ValueError:
        page = 1
    where, params = discover_where(f)
    db = get_db()
    total = db.execute(f"SELECT COUNT(*) FROM products p JOIN users u ON u.id = p.seller_id{where}", params).fetchone()[0]
    order, order_params = discover_order(f)
    rows = db.execute(f"{DISCOVER_SELECT}{where} ORDER BY {order} LIMIT ? OFFSET ?",
                      params + order_params + [DISCOVER_PAGE + 1, (page - 1) * DISCOVER_PAGE]).fetchall()
    has_more = len(rows) > DISCOVER_PAGE
    products = rows[:DISCOVER_PAGE]
    next_url = url_for("discover", **filter_params(f), page=page + 1) if has_more else None

    shelves = []
    state = {"next_url": next_url, "f": f, "total": total, "chips": filter_chips(f), "page": page,
             "clear_url": url_for("discover"), "SORT_LABELS": SORT_LABELS}
    partial = request.args.get("partial")
    default_landing = page == 1 and is_default_view(f)
    state["default_view"] = default_landing
    if not partial or default_landing or (page == 1 and not products):
        state["facets"] = discover_facets()
    if f["q"]:
        state["without_query_url"] = url_for("discover", **filter_params(f, q=""))
    if page > 1 and not products:
        state["first_page_url"] = url_for("discover", **filter_params(f))
    if default_landing:                       # the shelves only show on the plain, unfiltered first page
        state["trend"], state["trend_label"] = trending_products()
        state["creators"] = top_creators()
        if g.user is not None:
            mine = shelf("p.seller_id IN (SELECT creator_id FROM follows WHERE follower_id = ?)", [g.user["id"]])
            if mine:
                shelves.append(("From creators you follow", mine, url_for("discover", following=1)))
        for key, label in (("free", "Free downloads"), ("10", "Under $10")):
            _, lo, hi = PRICE_BANDS[key]
            items = shelf("p.price_cents >= ? AND p.price_cents <= ?", [lo, hi], limit=12)
            if len(items) >= (1 if key == "free" else 3):
                shelves.append((label, items, url_for("discover", price=key)))
    state["shelves"] = shelves
    state.update(row_state(products + [p for _, items, _ in shelves for p in items]))
    if partial:
        if page > 1:                                                # "Load more": just the next cards
            resp = make_response(render_template("_cards.html", products=products, **state))
            resp.headers["X-Next-Url"] = next_url or ""
            return resp
        return render_template("_discover_results.html", products=products, **state)
    state["PRICE_BANDS"] = PRICE_BANDS
    return render_template("discover.html", products=products, **state)


def row_state(products):
    """Which listed products are already in the cart, owned or the viewer's own."""
    in_cart = set(cart_ids())
    owned, mine = set(), set()
    if g.user is not None:
        mine = {p["id"] for p in products if p["seller_id"] == g.user["id"]}
        rows = get_db().execute("SELECT product_id FROM purchases WHERE user_id = ?",
                                (g.user["id"],)).fetchall()
        owned = {r["product_id"] for r in rows}
    return {"in_cart": in_cart, "owned_ids": owned, "mine_ids": mine}


def fetch_product(pid):
    return get_db().execute(
        "SELECT p.*, u.username AS seller, u.avatar AS seller_avatar FROM products p "
        "JOIN users u ON u.id = p.seller_id WHERE p.id = ?", (pid,)).fetchone()


def user_owns(product):
    if g.user is None:
        return False
    if product["seller_id"] == g.user["id"]:
        return True
    row = get_db().execute("SELECT 1 FROM purchases WHERE user_id = ? AND product_id = ?",
                           (g.user["id"], product["id"])).fetchone()
    return row is not None


@app.get("/product/<int:pid>")
def product(pid):
    p = fetch_product(pid)
    if p is None:
        abort(404)
    owned = user_owns(p)
    if not p["active"] and not owned:
        abort(404)
    is_seller = g.user is not None and g.user["id"] == p["seller_id"]
    if not is_seller:
        record_event(pid, "view", once=True)
    return render_template("product.html", p=p, owned=owned, is_seller=is_seller,
                           payment_notice=paid_checkout_notice() if p["price_cents"] else None)


# --------------------------------------------------------------------------- #
# Buying and downloading
# --------------------------------------------------------------------------- #
def paid_checkout_notice():
    if get_setting(PAYMENTS_ENABLED) is not True:
        return "Paid checkout is off during the beta."
    return "Paid checkout is waiting for an M-Pesa connection."


def take_exclusive(db, pid):
    """Claim an exclusive listing for the current buyer: only one request can win."""
    return db.execute("UPDATE products SET active = 0 WHERE id = ? AND active = 1", (pid,)).rowcount == 1


@app.post("/product/<int:pid>/buy")
@listener_required
def buy(pid):
    p = fetch_product(pid)
    if p is None or not p["active"]:
        abort(404)
    if p["seller_id"] == g.user["id"]:
        flash("This is your own listing.", "info")
        return redirect(url_for("product", pid=pid))
    if p["price_cents"]:
        flash(paid_checkout_notice(), "info")
        return redirect(url_for("product", pid=pid))
    db = get_db()
    try:
        if p["exclusive"] and not take_exclusive(db, pid):
            flash("Sorry, this exclusive was just sold to someone else.", "info")
            return redirect(url_for("discover"))
        db.execute("INSERT INTO purchases (user_id, product_id, price_cents) VALUES (?, ?, ?)",
                   (g.user["id"], pid, p["price_cents"]))
        notify(g.user["id"], "purchase", f"You bought {p['title']}",
               "Your download is ready in your library.", url_for("library"))
        notify(p["seller_id"], "sale", f"{g.user['username']} bought {p['title']}",
               "Exclusive licence: the listing has been taken off the store." if p["exclusive"] else "",
               url_for("product", pid=pid))
        db.commit()
        flash("Your download is ready.", "ok")
    except sqlite3.IntegrityError:
        db.rollback()
        flash("You already own this.", "info")
    return redirect(url_for("product", pid=pid))


@app.get("/product/<int:pid>/download")
@login_required
def download(pid):
    p = fetch_product(pid)
    if p is None:
        abort(404)
    if not user_owns(p):
        abort(403, "Buy this listing to download it.")
    if g.user["id"] != p["seller_id"]:
        record_event(pid, "download")
    return send_from_directory(PRIVATE_DIR, p["file"], as_attachment=True,
                               download_name=p["file_name"])


# --------------------------------------------------------------------------- #
# Cart
# --------------------------------------------------------------------------- #
def wants_json():
    return request.headers.get("X-Requested-With") == "fetch"


def cart_products():
    """Active products in the cart, in the order they were added. Prunes stale ids."""
    ids = cart_ids()
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = get_db().execute(
        "SELECT p.*, u.username AS seller, u.avatar AS seller_avatar FROM products p JOIN users u ON u.id = p.seller_id "
        f"WHERE p.active = 1 AND p.id IN ({marks})", ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    items = [by_id[i] for i in ids if i in by_id]
    if len(items) != len(ids):
        session["cart"] = [p["id"] for p in items]
    return items


@app.post("/cart/add/<int:pid>")
def cart_add(pid):
    p = fetch_product(pid)
    if p is None or not p["active"]:
        abort(404)
    ids = cart_ids()
    message = None
    if g.user is not None and g.user["role"] == "creator":
        message = "Creator accounts can't buy. Use a listener account to shop."
    elif g.user is not None and p["seller_id"] == g.user["id"]:
        message = "This is your own listing."
    elif user_owns(p):
        message = "You already own this."
    elif pid in ids:
        message = "Already in your cart."
    else:
        ids.append(pid)
        session["cart"] = ids
    if wants_json():
        return jsonify(ok=message is None, message=message, count=len(cart_ids()))
    flash(message or f"Added {p['title']} to your cart.", "info" if message else "ok")
    return redirect(safe_next(request.form.get("next")) or url_for("discover"))


@app.post("/cart/remove/<int:pid>")
def cart_remove(pid):
    session["cart"] = [i for i in cart_ids() if i != pid]
    return redirect(url_for("cart"))


@app.get("/cart")
def cart():
    if g.user is not None and g.user["role"] == "creator":
        flash("Carts are for listeners. Creators manage their work in the Studio.", "info")
        return redirect(url_for("dashboard"))
    items = cart_products()
    total = sum(p["price_cents"] for p in items)
    return render_template("cart.html", items=items, total=total,
                           payment_notice=paid_checkout_notice() if total else None)


@app.post("/cart/checkout")
@listener_required
def checkout():
    items = cart_products()
    if not items:
        return redirect(url_for("cart"))
    if any(p["price_cents"] for p in items):
        flash(paid_checkout_notice(), "info")
        return redirect(url_for("cart"))
    db, bought, sold_out = get_db(), 0, 0
    for p in items:
        if p["seller_id"] == g.user["id"]:
            continue
        try:
            if p["exclusive"] and not take_exclusive(db, p["id"]):
                sold_out += 1
                continue
            db.execute("INSERT INTO purchases (user_id, product_id, price_cents) VALUES (?, ?, ?)",
                       (g.user["id"], p["id"], p["price_cents"]))
            notify(p["seller_id"], "sale", f"{g.user['username']} bought {p['title']}",
                   "", url_for("product", pid=p["id"]))
            bought += 1
        except sqlite3.IntegrityError:
            pass  # already owned
    if bought:
        notify(g.user["id"], "purchase", f"Order complete: {bought} item{'s' if bought != 1 else ''}",
               "Your downloads are ready in your library.", url_for("library"))
    db.commit()
    session.pop("cart", None)
    flash("Your downloads are ready.", "ok")
    if sold_out:
        flash(f"{sold_out} exclusive{'s were' if sold_out != 1 else ' was'} sold to someone else and left out.", "info")
    return redirect(url_for("library"))


@app.get("/profile")
@login_required
def profile():
    db, uid = get_db(), g.user["id"]
    row = db.execute("SELECT created_at FROM users WHERE id = ?", (uid,)).fetchone()
    if g.user["role"] == "creator":
        listings = db.execute("SELECT COUNT(*) FROM products WHERE seller_id = ? AND active = 1", (uid,)).fetchone()[0]
        sales = db.execute("SELECT COUNT(*), COALESCE(SUM(pu.price_cents), 0) FROM purchases pu "
                           "JOIN products p ON p.id = pu.product_id WHERE p.seller_id = ?", (uid,)).fetchone()
        stats = {"listings": listings, "sales": sales[0], "earned": sales[1]}
    else:
        owned = db.execute("SELECT COUNT(*) FROM purchases WHERE user_id = ?", (uid,)).fetchone()[0]
        orders = db.execute("SELECT COUNT(DISTINCT created_at) FROM purchases WHERE user_id = ?", (uid,)).fetchone()[0]
        stats = {"owned": owned, "orders": orders}
    return render_template("profile.html", joined=(row["created_at"] or "")[:10],
                           role_label=ROLES[g.user["role"]][0], stats=stats)


@app.get("/settings")
@login_required
def settings():
    row = get_db().execute("SELECT created_at, bio, website, instagram, youtube, tiktok, avatar "
                           "FROM users WHERE id = ?", (g.user["id"],)).fetchone()
    return render_template("settings.html", joined=(row["created_at"] or "")[:10],
                           role_label=ROLES[g.user["role"]][0], me=row, BIO_MAX=BIO_MAX)


# --------------------------------------------------------------------------- #
# Selling
# --------------------------------------------------------------------------- #
@app.route("/studio/new", methods=["GET", "POST"])
@creator_required
def sell():
    if request.method == "GET":
        return render_template("sell.html", form={}, errors={})

    f = request.form
    errors = {}
    title = f.get("title", "").strip()
    category = f.get("category", "")
    genre = f.get("genre", "").strip()[:40]
    key = f.get("musical_key", "").strip()[:20]
    description = f.get("description", "").strip()[:1000]
    license_key = f.get("license", "basic")
    exclusive = 1 if f.get("exclusive") == "1" else 0
    picked = set(f.getlist("formats"))
    formats = ",".join(x for x in FORMATS if x in picked)
    price_cents = parse_price(f.get("price"))
    bpm_raw = f.get("bpm", "").strip()
    bpm = None
    tags = ", ".join(t.strip()[:20] for t in f.get("tags", "").split(",") if t.strip())[:120]
    duration, length_raw = None, f.get("length", "").strip()
    if length_raw:
        m = re.fullmatch(r"(\d{1,3}):([0-5]\d)", length_raw)
        if m:
            duration = int(m.group(1)) * 60 + int(m.group(2))
        else:
            errors["length"] = "Use minutes:seconds, like 2:34."

    if not title or len(title) > 80:
        errors["title"] = "Add a title up to 80 characters."
    if category not in CATEGORIES:
        errors["category"] = "Choose a category."
    if not description:
        errors["description"] = "Add a description so buyers know what they're getting."
    if license_key not in LICENSES:
        errors["license"] = "Choose a license."
    if price_cents is None:
        errors["price"] = "Enter a price between 0 and 999.99."
    if bpm_raw:
        if bpm_raw.isdigit() and 40 <= int(bpm_raw) <= 300:
            bpm = int(bpm_raw)
        else:
            errors["bpm"] = "BPM must be a number between 40 and 300."
    cover, preview, file = (request.files.get(n) for n in ("cover", "preview", "file"))
    if not file_ok(file, DOWNLOAD_EXT):
        errors["file"] = "Upload the file buyers will download (zip, wav, mp3, flac, mid, pdf...)."
    cover_img = None
    if cover and cover.filename:
        if not file_ok(cover, IMAGE_EXT):
            errors["cover"] = "Cover must be a PNG, JPG or WebP image."
        elif upload_size(cover) > MAX_COVER:
            errors["cover"] = "Cover must be 5 MB or smaller."
        else:
            cover_img, cover_error = read_cover(cover)
            if cover_error:
                errors["cover"] = cover_error
    if preview and preview.filename:
        if not file_ok(preview, AUDIO_EXT):
            errors["preview"] = "Preview must be an MP3, WAV, OGG or M4A file."
        elif upload_size(preview) > MAX_PREVIEW:
            errors["preview"] = "Preview must be 10 MB or smaller."
    if errors:
        return render_template("sell.html", form=f, errors=errors), 400

    saved = []
    try:
        stored_file, original = save_upload(file, PRIVATE_DIR, DOWNLOAD_EXT)
        saved.append(PRIVATE_DIR / stored_file)
        stored_cover = stored_preview = None
        if cover and cover.filename:
            if cover_img is not None:
                stored_cover = save_cover(cover_img)
                saved += [PUBLIC_DIR / "covers" / stored_cover, THUMB_DIR / stored_cover]
            else:  # Pillow not installed: keep the file as uploaded
                stored_cover, _ = save_upload(cover, PUBLIC_DIR / "covers", IMAGE_EXT)
                saved.append(PUBLIC_DIR / "covers" / stored_cover)
        if preview and preview.filename:
            stored_preview, _ = save_upload(preview, PUBLIC_DIR / "previews", AUDIO_EXT)
            saved.append(PUBLIC_DIR / "previews" / stored_preview)
        db = get_db()
        cur = db.execute(
            "INSERT INTO products (seller_id, title, description, category, genre, bpm, "
            "musical_key, tags, duration_sec, license, exclusive, formats, price_cents, cover, preview, file, file_name) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (g.user["id"], title, description, category, genre, bpm, key, tags, duration,
             license_key, exclusive, formats, price_cents, stored_cover, stored_preview, stored_file, original))
        for (follower_id,) in db.execute("SELECT follower_id FROM follows WHERE creator_id = ?",
                                         (g.user["id"],)).fetchall():
            notify(follower_id, "release", f"{g.user['username']} released {title}",
                   url=url_for("product", pid=cur.lastrowid))
        db.commit()
    except Exception:
        remove_files(*saved)
        raise
    flash("Your listing is live.", "ok")
    return redirect(url_for("product", pid=cur.lastrowid))


@app.post("/product/<int:pid>/remove")
@creator_required
def remove(pid):
    p = fetch_product(pid)
    if p is None or p["seller_id"] != g.user["id"]:
        abort(404)
    db = get_db()
    db.execute("UPDATE products SET active = 0 WHERE id = ?", (pid,))  # buyers keep access
    db.commit()
    flash("Listing removed. People who already bought it can still download it.", "info")
    return redirect(url_for("dashboard"))


DASH_RANGES = {"7": 7, "30": 30, "90": 90}
DASH_TABS = {
    "overview": ("Overview", None),
    "tracks": ("Tracks", ("beat", "song")),
    "packs": ("Sample Packs", ("sample_pack",)),
    "tools": ("Music Tools", ("tool",)),
}
CATEGORY_SINGULAR = {"beat": "Beat", "song": "Song", "sample_pack": "Sample Pack", "tool": "Music Tool"}
BREAKDOWN_COLORS = {"beat": "#2C3424", "song": "#4C583E", "sample_pack": "#768064", "tool": "#AEB3A3"}


def _delta(cur, prev):
    """Change vs the previous period, as a direction and a short label."""
    if prev == 0:
        return {"dir": "up" if cur else "flat", "label": "New" if cur else "No change"}
    pct = round((cur - prev) / prev * 100)
    return {"dir": "up" if pct > 0 else "down" if pct < 0 else "flat", "label": f"{abs(pct)}%"}


def _axis_label(v):
    return f"{v / 1000:g}K" if v >= 1000 else f"{v:g}"


def line_chart(values, labels=None, w=640, h=170, left=40, right=24, top=10, bottom=28, axes=True):
    """Turn a series into SVG coordinates so the template only has to draw them."""
    n, parts = len(values), 3
    raw = max(max(values), 0) / parts
    step = 1
    if raw > 1:
        exp = 10 ** math.floor(math.log10(raw))
        step = next(m * exp for m in (1, 2, 2.5, 5, 10) if raw <= m * exp)
    top_val = step * parts
    plot_w, plot_h = w - left - right, h - top - bottom
    base = top + plot_h

    def xy(i, v):
        x = left + (plot_w * i / (n - 1) if n > 1 else plot_w / 2)
        return round(x, 1), round(base - v / top_val * plot_h, 1)

    pts = [xy(i, v) for i, v in enumerate(values)]
    line = "M" + " L".join(f"{x},{y}" for x, y in pts)
    area = f"{line} L{pts[-1][0]},{base} L{pts[0][0]},{base} Z"
    idx = sorted({round(i * (n - 1) / 6) for i in range(7)}) if n > 7 else list(range(n))
    marks = [{"x": pts[i][0], "y": pts[i][1], "label": labels[i] if labels else ""} for i in idx]
    ticks = [{"y": round(base - k / parts * plot_h, 1), "label": _axis_label(step * k)}
             for k in range(parts + 1)] if axes else []
    return {"w": w, "h": h, "left": left, "right": right, "base": base, "line": line,
            "area": area, "marks": marks, "ticks": ticks, "last": pts[-1]}


@app.template_filter("ago")
def ago_filter(stamp):
    try:
        then = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return stamp or ""
    secs = int((datetime.now(timezone.utc) - then).total_seconds())
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    if secs < 7 * 86400:
        return f"{secs // 86400}d ago"
    return then.strftime("%b %d").replace(" 0", " ")


@app.get("/studio")
@creator_required
def dashboard():
    db, uid = get_db(), g.user["id"]
    tab = request.args.get("tab", "overview")
    if tab not in DASH_TABS:
        tab = "overview"
    days = DASH_RANGES.get(request.args.get("range", "7"), 7)
    cats = DASH_TABS[tab][1]
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=days - 1)
    prev_start = start - timedelta(days=days)
    start_s, since = start.isoformat(), prev_start.isoformat()

    cat_sql, cat_args = "", ()
    if cats:
        cat_sql, cat_args = f" AND p.category IN ({','.join('?' * len(cats))})", tuple(cats)

    sales = db.execute(
        "SELECT pu.price_cents, pu.created_at, p.id AS pid, p.title, p.category "
        "FROM purchases pu JOIN products p ON p.id = pu.product_id "
        "WHERE p.seller_id = ? AND date(pu.created_at) >= ?" + cat_sql + " ORDER BY pu.created_at DESC",
        (uid, since) + cat_args).fetchall()
    events = db.execute(
        "SELECT e.kind, e.created_at, p.id AS pid, p.title, p.category "
        "FROM events e JOIN products p ON p.id = e.product_id "
        "WHERE p.seller_id = ? AND date(e.created_at) >= ?" + cat_sql + " ORDER BY e.created_at DESC",
        (uid, since) + cat_args).fetchall()

    def cur(row):
        return row["created_at"][:10] >= start_s

    cur_sales = [r for r in sales if cur(r)]
    prev_sales = [r for r in sales if not cur(r)]
    kpi_defs = {
        "earnings": (sum(r["price_cents"] for r in cur_sales), sum(r["price_cents"] for r in prev_sales)),
        "sales": (len(cur_sales), len(prev_sales)),
        "listeners": (sum(1 for e in events if e["kind"] == "play" and cur(e)),
                      sum(1 for e in events if e["kind"] == "play" and not cur(e))),
        "views": (sum(1 for e in events if e["kind"] == "view" and cur(e)),
                  sum(1 for e in events if e["kind"] == "view" and not cur(e))),
    }
    kpis = {k: {"value": v[0], "delta": _delta(*v)} for k, v in kpi_defs.items()}

    # Daily series for the two charts
    day_list = [start + timedelta(days=i) for i in range(days)]
    labels = [f"{d.strftime('%b')} {d.day}" for d in day_list]
    earn_by_day, play_by_day = {d.isoformat(): 0 for d in day_list}, {d.isoformat(): 0 for d in day_list}
    for r in cur_sales:
        earn_by_day[r["created_at"][:10]] += r["price_cents"] / 100
    for e in events:
        if e["kind"] == "play" and cur(e):
            play_by_day[e["created_at"][:10]] += 1
    trend = line_chart(list(earn_by_day.values()), axes=False, w=240, h=84, left=4, right=6, top=8, bottom=4)
    listeners_chart = line_chart(list(play_by_day.values()), labels)

    # Earnings breakdown donut
    by_cat = {c: 0 for c in CATEGORIES}
    for r in cur_sales:
        by_cat[r["category"]] += r["price_cents"]
    total = kpis["earnings"]["value"]
    circ, offset, segments = 2 * math.pi * 60, 0.0, []
    for c, cents in by_cat.items():
        if cats and c not in cats:
            continue
        length = circ * cents / total if total else 0
        segments.append({"label": CATEGORIES[c], "cents": cents, "color": BREAKDOWN_COLORS[c],
                         "pct": round(cents / total * 100) if total else 0,
                         "dash": f"{length:.2f} {circ - length:.2f}", "offset": f"{-offset:.2f}"})
        offset += length

    # Products table
    sales_by_pid = {}
    for r in cur_sales:
        sales_by_pid[r["pid"]] = sales_by_pid.get(r["pid"], 0) + 1
    listings = db.execute(
        "SELECT p.id, p.title, p.category, p.cover, p.price_cents FROM products p "
        "WHERE p.seller_id = ? AND p.active = 1" + cat_sql
        + " ORDER BY p.created_at DESC", (uid,) + cat_args).fetchall()
    show_all = request.args.get("all") == "1"
    products = [dict(p, sales=sales_by_pid.get(p["id"], 0)) for p in listings]

    # Recent activity: sales and downloads, newest first
    activity = [{"kind": "sale", "title": "New sale", "amount": r["price_cents"], "at": r["created_at"],
                 "sub": f"{r['title']} ({CATEGORY_SINGULAR[r['category']]})"} for r in sales]
    activity += [{"kind": "download", "title": "New download", "amount": None, "at": e["created_at"],
                  "sub": f"{e['title']} ({CATEGORY_SINGULAR[e['category']]})"}
                 for e in events if e["kind"] == "download"]
    activity.sort(key=lambda a: a["at"], reverse=True)

    return render_template(
        "dashboard.html", tab=tab, tabs=DASH_TABS, days=days, kpis=kpis, trend=trend,
        listeners_chart=listeners_chart, segments=segments, total=total, circ=circ,
        products=products if show_all else products[:5], product_count=len(products), show_all=show_all,
        activity=activity[:4])


# --------------------------------------------------------------------------- #
# Library, orders and notifications (top navbar)
# --------------------------------------------------------------------------- #
@app.post("/product/<int:pid>/favorite")
def favorite(pid):
    """Toggle a listing in the viewer's favourites. Always answers JSON."""
    if g.user is None:
        nxt = safe_next(request.form.get("next")) or url_for("discover")
        return jsonify(ok=False, login=url_for("login", next=nxt)), 401
    p = fetch_product(pid)
    if p is None or not p["active"]:
        abort(404)
    db = get_db()
    row = db.execute("SELECT 1 FROM favorites WHERE user_id = ? AND product_id = ?",
                     (g.user["id"], pid)).fetchone()
    if row:
        db.execute("DELETE FROM favorites WHERE user_id = ? AND product_id = ?", (g.user["id"], pid))
    else:
        db.execute("INSERT INTO favorites (user_id, product_id) VALUES (?, ?)", (g.user["id"], pid))
    db.commit()
    return jsonify(ok=True, favorited=row is None)


LISTENING_EVENTS = {"search", "search_empty", "search_converted", "preview_attempt",
                    "preview_started", "preview_failed", "saved_after_preview"}


@app.post("/listening-metrics")
def track_listening_metric():
    event = request.form.get("event")
    if event not in LISTENING_EVENTS:
        abort(400)
    db = get_db()
    db.execute(
        "INSERT INTO listening_metrics (day, event, total) VALUES (date('now'), ?, 1) "
        "ON CONFLICT(day, event) DO UPDATE SET total = total + 1",
        (event,),
    )
    db.commit()
    return "", 204


@app.post("/product/<int:pid>/preview-played")
def preview_played(pid):
    if g.user is None:
        abort(401)
    db = get_db()
    result = db.execute(
        "INSERT INTO preview_history (user_id, product_id, played_at) "
        "SELECT ?, id, strftime('%Y-%m-%d %H:%M:%f', 'now') FROM products "
        "WHERE id = ? AND active = 1 AND preview IS NOT NULL AND preview != '' "
        "ON CONFLICT(user_id, product_id) DO UPDATE SET played_at = excluded.played_at",
        (g.user["id"], pid),
    )
    if not result.rowcount:
        abort(404)
    db.commit()
    return "", 204


@app.get("/favorites")
@login_required
def favorites():
    uid = g.user["id"]
    db = get_db()
    section = request.args.get("section")
    if section != "saved":
        recent = db.execute(
            f"{DISCOVER_SELECT} JOIN preview_history h ON h.product_id = p.id "
            "WHERE h.user_id = ? AND p.active = 1 AND p.preview IS NOT NULL AND p.preview != '' "
            "ORDER BY h.played_at DESC, p.id DESC LIMIT 12",
            (uid,),
        ).fetchall()
        if section == "recent":
            return render_template("_listening_recent.html", products=recent, **row_state(recent))
    saved = db.execute(
        f"{DISCOVER_SELECT} JOIN favorites f ON f.product_id = p.id "
        "WHERE f.user_id = ? AND p.active = 1 ORDER BY f.created_at DESC, p.id DESC",
        (uid,),
    ).fetchall()
    if section == "saved":
        return render_template("_listening_saved.html", products=saved, **row_state(saved))
    followed = shelf("p.seller_id IN (SELECT creator_id FROM follows WHERE follower_id = ?)", [uid])
    return render_template("favorites.html", recent=recent, saved=saved, followed=followed,
                           **row_state(recent + saved + followed))


@app.get("/library")
@listener_required
def library():
    items = get_db().execute(
        "SELECT p.id, p.title, p.category, p.cover, p.preview, p.file_name, u.username AS seller, u.avatar AS seller_avatar, "
        "pu.created_at AS bought_at FROM purchases pu JOIN products p ON p.id = pu.product_id "
        "JOIN users u ON u.id = p.seller_id WHERE pu.user_id = ? ORDER BY pu.created_at DESC",
        (g.user["id"],)).fetchall()
    return render_template("library.html", items=items)


@app.get("/orders")
@listener_required
def orders():
    rows = get_db().execute(
        "SELECT pu.id, pu.price_cents, pu.created_at, p.id AS pid, p.title, p.category, p.cover, "
        "u.username AS seller, u.avatar AS seller_avatar FROM purchases pu JOIN products p ON p.id = pu.product_id "
        "JOIN users u ON u.id = p.seller_id WHERE pu.user_id = ? ORDER BY pu.created_at DESC, pu.id DESC",
        (g.user["id"],)).fetchall()
    # A checkout inserts all of its items in the same second, so rows sharing a
    # timestamp are shown as one order.
    grouped = {}
    for r in rows:
        grouped.setdefault(r["created_at"], []).append(r)
    orders_ = [{"number": min(r["id"] for r in rs), "placed": when, "items": rs,
                "total": sum(r["price_cents"] for r in rs)} for when, rs in grouped.items()]
    return render_template("orders.html", orders=orders_)


@app.get("/notifications")
@login_required
def notifications():
    items = get_db().execute(
        "SELECT id, kind, title, body, url, is_read, created_at FROM notifications "
        "WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 100", (g.user["id"],)).fetchall()
    return render_template("notifications.html", items=items)


@app.post("/notifications/read")
@login_required
def notifications_read():
    db = get_db()
    db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0", (g.user["id"],))
    db.commit()
    return redirect(url_for("notifications"))


# --------------------------------------------------------------------------- #
# Accounts
# --------------------------------------------------------------------------- #
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,24}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def start_session(user_id):
    session.clear()  # new session id + fresh CSRF token on login
    session["uid"] = user_id


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(home_for(g.user["role"]))
    if request.method == "GET":
        pre = request.args.get("role", "")
        return render_template("register.html", form={"role": pre if pre in ROLES else ""}, errors={})

    f = request.form
    username, email, password = f.get("username", "").strip(), f.get("email", "").strip(), f.get("password", "")
    role = f.get("role", "")
    errors = {}
    if role not in ROLES:
        errors["role"] = "Choose how you'll use 2.5 Studios."
    if not USERNAME_RE.match(username):
        errors["username"] = "Use 3-24 letters, numbers, dots, dashes or underscores."
    if not EMAIL_RE.match(email):
        errors["email"] = "Enter a valid email address."
    if len(password) < 8:
        errors["password"] = "Use at least 8 characters."
    if not errors:
        try:
            db = get_db()
            cur = db.execute("INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, ?)",
                             (username, email, generate_password_hash(password), role))
            welcome(cur.lastrowid, role)
            db.commit()
        except sqlite3.IntegrityError:
            errors["username"] = "That username or email is already registered."
    if errors:
        return render_template("register.html", form=f, errors=errors), 400
    start_session(cur.lastrowid)
    return redirect(url_for("account_created"))


def welcome(user_id, role):
    """First notification, written for the world the person just joined."""
    if role == "creator":
        notify(user_id, "account", "Welcome to your Studio",
               "Upload your first beat, song or pack and start earning.", url_for("sell"))
    else:
        notify(user_id, "account", "Welcome to 2.5 Studios",
               "Browse Discover and preview anything before you buy.", url_for("discover"))


@app.get("/welcome")
@login_required
def account_created():
    return render_template("account_created.html")


@app.route("/welcome/role", methods=["GET", "POST"])
@login_required
def choose_role():
    """One-time choice for accounts that have no role yet (first Google sign-in, old accounts)."""
    if g.user["role"] in ROLES:
        return redirect(home_for(g.user["role"]))
    if request.method == "GET":
        return render_template("choose_role.html", error=None)
    role = request.form.get("role", "")
    if role not in ROLES:
        return render_template("choose_role.html", error="Choose how you'll use 2.5 Studios."), 400
    db = get_db()
    db.execute("UPDATE users SET role = ? WHERE id = ? AND role IS NULL", (role, g.user["id"]))
    welcome(g.user["id"], role)
    db.commit()
    return redirect(url_for("account_created"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(home_for(g.user["role"]))
    if request.method == "GET":
        return render_template("login.html", form={}, error=None)

    ident, password = request.form.get("identifier", "").strip(), request.form.get("password", "")
    row = get_db().execute("SELECT * FROM users WHERE username = ? OR email = ?",
                           (ident, ident)).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        return render_template("login.html", form=request.form,
                               error="Incorrect username, email or password."), 400
    start_session(row["id"])
    # Each role opens in its own world; a `next` link only wins if that role may open it.
    target = safe_next(request.args.get("next"))
    if target and row["role"] != "creator" and target.split("?")[0].startswith("/studio"):
        target = None
    return redirect(target or home_for(row["role"]))


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


def unique_username(base):
    base = re.sub(r"[^A-Za-z0-9_.-]", "", base)[:18]
    if len(base) < 3:
        base = (base + "user")[:18]
    db, name, n = get_db(), base, 1
    while db.execute("SELECT 1 FROM users WHERE username = ?", (name,)).fetchone():
        n += 1
        name = f"{base}{n}"
    return name


@app.get("/auth/google")
def google_login():
    if not GOOGLE_ENABLED:
        flash("Google sign-in isn't set up yet. Use your email and password for now.", "info")
        return redirect(url_for("login"))
    pick = request.args.get("role", "")
    if pick in ROLES:
        session["signup_role"] = pick  # only used if this turns out to be a brand-new account
    return oauth.google.authorize_redirect(url_for("google_callback", _external=True))


@app.get("/auth/google/callback")
def google_callback():
    if not GOOGLE_ENABLED:
        abort(404)
    try:
        info = oauth.google.authorize_access_token().get("userinfo") or {}
    except Exception:
        flash("Google sign-in didn't work. Please try again.", "info")
        return redirect(url_for("login"))
    email = (info.get("email") or "").strip()
    if not email or not info.get("email_verified"):
        flash("Your Google email isn't verified, so we can't use it to sign you in.", "info")
        return redirect(url_for("login"))

    db = get_db()
    row = db.execute("SELECT id, role FROM users WHERE email = ?", (email,)).fetchone()
    pick = session.get("signup_role")
    pick = pick if pick in ROLES else None
    is_new = row is None
    if row:
        uid, role = row["id"], row["role"]
    else:
        role = pick  # None sends them to the role picker right after sign-in
        cur = db.execute(
            "INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, ?)",
            (unique_username(email.split("@")[0]), email,
             generate_password_hash(secrets.token_hex(32)), role))  # random: password login stays off
        if role:
            welcome(cur.lastrowid, role)
        db.commit()
        uid = cur.lastrowid
    start_session(uid)
    if role is None:
        return redirect(url_for("choose_role"))
    return redirect(url_for("account_created") if is_new else home_for(role))


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
@app.errorhandler(503)
def http_error(err):
    messages = {404: "We couldn't find that page.",
                413: "That upload is too large. The limit is 250 MB per listing."}
    msg = messages.get(err.code) or getattr(err, "description", "Something went wrong.")
    return render_template("error.html", code=err.code, message=msg), err.code


# --------------------------------------------------------------------------- #
# Dev helper: flask --app app seed
# --------------------------------------------------------------------------- #
# title, category, seller, tags, genre, bpm, key, price (cents), length (sec), cover style
DEMO_LISTINGS = [
    ("Midnight Drive",     "beat",        "KairoBeats", "Trap, Hip Hop, Dark",         "Trap",       140, "C# minor", 2999, 154, ("#14110d", "#4a3a28", "#c9a66b", "moon")),
    ("Golden Hour",        "beat",        "Solace",     "Afrobeats, R&B, Chill",       "Afrobeats",   98, "F major",  2499, 192, ("#f2a65a", "#b8452d", "#fff1c9", "sun")),
    ("Lost Files",         "beat",        "Vento",      "Boom Bap, Hip Hop, Lo-fi",    "Boom Bap",    86, "A minor",  1999, 168, ("#0c2b25", "#1f6b57", "#9fd6bf", "rings")),
    ("Night Session",      "beat",        "Juno",       "Trap, R&B, Melodic",          "Trap",       132, "F minor",  2799, 185, ("#0b0b0e", "#3a3338", "#d8c9b0", "ring")),
    ("Synthwave Dreams",   "beat",        "Nova",       "Synthwave, Electronic, Ambient", "Synthwave", 108, "D minor", 2299, 221, ("#2a0f4a", "#d4388f", "#ffd1a0", "grid")),
    ("Velvet Tape Vol. 1", "sample_pack", "Solace",     "Soul, Vinyl, Loops",          "Soul",      None, "",         1999, None, ("#6b3b2a", "#d29a6a", "#f6e3c4", "rings")),
    ("Dusty Drums",        "sample_pack", "Vento",      "Boom Bap, Drums, One-shots",  "Boom Bap",  None, "",            0, None, ("#3a3a2a", "#8c8a63", "#efe6c8", "ring")),
    ("Glass Hours",        "song",        "Juno",       "R&B, Vocal, Slow",            "R&B",         96, "F minor",  4999, 203, ("#1d2a44", "#6f8fc0", "#e6efff", "moon")),
    ("Swing Machine",      "tool",        "KairoBeats", "Plugin, Groove, Utility",     "Utility",   None, "",         1499, None, ("#2b2b2b", "#8a6a3a", "#f5f1e6", "grid")),
    ("Chord Atlas",        "tool",        "Nova",       "MIDI, Chords, Producer Tool", "Utility",   None, "",         1299, None, ("#3b1f3a", "#a65a8a", "#fbe3f0", "sun")),
]


def demo_cover_svg(title, c1, c2, accent, style):
    """A small generated cover so demo listings look like real artwork."""
    shapes = {
        "moon": f'<circle cx="300" cy="230" r="120" fill="{accent}" opacity=".9"/>'
                f'<circle cx="340" cy="205" r="110" fill="{c1}"/>',
        "sun": f'<circle cx="300" cy="270" r="130" fill="{accent}" opacity=".95"/>'
               f'<rect y="330" width="600" height="270" fill="{c1}" opacity=".55"/>',
        "rings": "".join(f'<circle cx="300" cy="300" r="{r}" fill="none" stroke="{accent}" '
                         f'stroke-width="3" opacity="{o}"/>'
                         for r, o in ((60, .95), (110, .75), (165, .55), (225, .35), (290, .2))),
        "ring": f'<circle cx="300" cy="290" r="130" fill="none" stroke="{accent}" stroke-width="14" opacity=".9"/>'
                f'<circle cx="300" cy="290" r="80" fill="{c1}" opacity=".85"/>',
        "grid": f'<circle cx="300" cy="300" r="120" fill="{accent}" opacity=".9"/>'
                + "".join(f'<line x1="0" y1="{y}" x2="600" y2="{y}" stroke="{accent}" stroke-opacity=".35"/>'
                          for y in range(380, 600, 28)),
    }
    safe = title.replace("&", "&amp;").replace("<", "&lt;").upper()
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">'
            f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
            f'<stop offset="0" stop-color="{c2}"/><stop offset="1" stop-color="{c1}"/></linearGradient></defs>'
            f'<rect width="600" height="600" fill="url(#g)"/>{shapes[style]}'
            f'<text x="300" y="548" text-anchor="middle" font-family="Georgia,serif" font-size="26" '
            f'letter-spacing="8" fill="{accent}" opacity=".85">{safe}</text></svg>')


def demo_preview_wav(path, bpm, seconds=12, rate=22050):
    """Synthesise a short drum-and-bass loop so the play buttons work in the demo."""
    beat = 60.0 / bpm
    frames = bytearray()
    for n in range(int(seconds * rate)):
        t = n / rate
        pos = (t % beat) / beat                      # position inside the beat, 0..1
        bar = int(t / beat) % 4
        kick = math.sin(2 * math.pi * (55 + 90 * math.exp(-pos * 30)) * pos * beat) * math.exp(-pos * 7)
        hat_pos = (t % (beat / 2)) / (beat / 2)
        hat = (random.random() * 2 - 1) * math.exp(-hat_pos * 22) * 0.25
        note = (55, 55, 65.4, 49)[bar]
        bass = math.sin(2 * math.pi * note * t) * 0.35 * (1 - 0.5 * pos)
        fade = min(1.0, t / 0.05, (seconds - t) / 0.4)
        sample = max(-1.0, min(1.0, (kick * 0.8 + hat + bass) * fade))
        frames += struct.pack("<h", int(sample * 20000))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


@app.cli.command("thumbs")
def thumbs():
    """Make 480px square thumbnails for existing covers that don't have one (needs Pillow)."""
    if Image is None:
        raise SystemExit("Pillow is not installed. Run: pip install Pillow")
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    made = skipped = 0
    for path in sorted((PUBLIC_DIR / "covers").iterdir()):
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue  # demo SVG covers are already tiny
        out = THUMB_DIR / f"{path.stem}.webp"
        if out.exists():
            continue
        try:
            with Image.open(path) as im:
                im.load()
                im = flatten_cover(ImageOps.exif_transpose(im))
            cover_square(im, COVER_THUMB).save(out, "WEBP", quality=82, method=4)
            made += 1
        except (OSError, ValueError):
            skipped += 1
    print(f"Thumbnails made: {made}. Skipped (unreadable): {skipped}.")


@app.cli.command("fit-covers")
@click.option("--dry-run", is_flag=True, help="Only list what would change.")
def fit_covers(dry_run):
    """Repair Discover thumbnails that were centre-cropped: rebuild them to show the whole cover.

    Only originals that are not square are touched. Covers cropped in the upload dialog are
    already square (the crop is baked in), so they are skipped.
    """
    if Image is None:
        raise SystemExit("Pillow is not installed. Run: pip install Pillow")
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    fixed = square = skipped = 0
    for path in sorted((PUBLIC_DIR / "covers").iterdir()):
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue
        try:
            with Image.open(path) as im:
                im.load()
                im = flatten_cover(ImageOps.exif_transpose(im))
        except (OSError, ValueError):
            skipped += 1
            continue
        if abs(im.width - im.height) <= 2:
            square += 1
            continue
        print(f"{'would fix' if dry_run else 'fixing'}: {path.name} ({im.width}x{im.height})")
        if not dry_run:
            cover_fit(im, COVER_THUMB).save(THUMB_DIR / f"{path.stem}.webp", "WEBP", quality=82, method=4)
        fixed += 1
    print(f"{'To fix' if dry_run else 'Fixed'}: {fixed}. Already square: {square}. Unreadable: {skipped}.")


@app.cli.command("seed")
def seed():
    """Fill Discover with mock sellers and listings (covers, playable previews, tags, lengths)."""
    random.seed(25)
    db = sqlite3.connect(DATA_DIR / "studios.db")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")

    legacy = db.execute("SELECT id FROM users WHERE username = 'demo_seller'").fetchone()
    if legacy:  # replace the first version of the demo data
        ids = [r[0] for r in db.execute("SELECT id FROM products WHERE seller_id = ?", (legacy[0],))]
        for pid in ids:
            db.execute("DELETE FROM purchases WHERE product_id = ?", (pid,))
        db.execute("DELETE FROM products WHERE seller_id = ?", (legacy[0],))
        db.execute("DELETE FROM users WHERE id = ?", (legacy[0],))

    sellers, added = {}, 0
    for title, cat, seller, tags, genre, bpm, key, price, length, art in DEMO_LISTINGS:
        if seller not in sellers:
            row = db.execute("SELECT id FROM users WHERE username = ?", (seller,)).fetchone()
            sellers[seller] = row["id"] if row else db.execute(
                "INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, 'creator')",
                (seller, f"{seller.lower()}@example.com",
                 generate_password_hash(secrets.token_hex(16)))).lastrowid
        if db.execute("SELECT 1 FROM products WHERE seller_id = ? AND title = ?",
                      (sellers[seller], title)).fetchone():
            continue
        tier = "premium" if len(title) % 2 else "basic"
        cover = f"{uuid.uuid4().hex}.svg"
        (PUBLIC_DIR / "covers" / cover).write_text(demo_cover_svg(title, *art), encoding="utf-8")
        preview = f"{uuid.uuid4().hex}.wav"
        demo_preview_wav(PUBLIC_DIR / "previews" / preview, bpm or 90)
        stored = f"{uuid.uuid4().hex}.pdf"
        (PRIVATE_DIR / stored).write_text("Demo file for " + title)
        db.execute(
            "INSERT INTO products (seller_id, title, description, category, genre, bpm, musical_key, "
            "tags, duration_sec, license, exclusive, formats, price_cents, cover, preview, file, file_name) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sellers[seller], title, f"Demo listing: {title}.", cat, genre, bpm, key, tags, length,
             tier, 1 if len(title) % 5 == 0 else 0, "MP3,WAV,Stems" if tier == "premium" else "MP3", price, cover, preview, stored, f"{secure_filename(title)}.pdf"))
        added += 1
    if added:   # a pretend audience, so Trending, follower counts and Top creators have something to show
        fans = []
        for i in range(1, 13):
            name = f"listener{i}"
            row = db.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
            fans.append(row["id"] if row else db.execute(
                "INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, 'listener')",
                (name, f"{name}@example.com", generate_password_hash(secrets.token_hex(16)))).lastrowid)
        creators = list(sellers.values())
        for fan in fans:
            for cid in random.sample(creators, k=min(len(creators), random.randint(1, 3))):
                db.execute("INSERT OR IGNORE INTO follows (follower_id, creator_id) VALUES (?, ?)", (fan, cid))
        for (pid,) in db.execute("SELECT id FROM products WHERE preview IS NOT NULL AND seller_id IN (%s)"
                                 % ",".join("?" * len(creators)), creators).fetchall():
            for _ in range(min(80, int(random.paretovariate(1.1) * 3))):
                db.execute("INSERT INTO events (product_id, kind, user_id, created_at) "
                           "VALUES (?, 'play', ?, datetime('now', ?))",
                           (pid, random.choice(fans), f"-{random.randint(0, 9)} days"))
    db.commit()
    print(f"Seeded {added} demo listing{'s' if added != 1 else ''}." if added else "Already seeded.")


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG", "1") == "1")  # dev server on http://127.0.0.1:5000