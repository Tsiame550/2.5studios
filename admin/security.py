"""Who may open the console, what each staff role may do, and how the console stays locked.

Three layers, checked in this order by `staff_required`:
  1. You are signed in and have a staff role (anyone else gets a plain 404 - the console does not advertise itself).
  2. Your role has the permission the screen needs (otherwise 403).
  3. The console is unlocked: you re-entered your password recently and have not been idle too long.
Destructive actions add a fourth, `sudo_required`: a password check within the last few minutes.
"""
import time
from functools import wraps

from flask import abort, flash, g, redirect, request, session, url_for
from urllib.parse import urlparse

from .db import get_db

STAFF_ROLES = ("owner", "moderator", "ads", "support")

# The single place that decides what each staff role can do. "*" means everything.
# Later phases only need to use these names (or add new ones here); nothing else has to change.
PERMISSIONS = {
    "owner": {"*"},
    "moderator": {"admin.view", "catalog.view", "catalog.moderate", "users.view", "users.moderate",
                  "reports.view", "reports.handle", "content.view"},
    "ads": {"admin.view", "appearance.view", "ads.view", "ads.edit", "ads.publish", "media.view", "media.upload"},
    "support": {"admin.view", "users.view", "catalog.view", "commerce.view", "commerce.refund",
                "reports.view"},
}

IDLE_SECONDS = 30 * 60        # the console locks itself after this long without a request
MAX_SESSION_SECONDS = 8 * 3600  # ...and after this long regardless of activity
SUDO_SECONDS = 5 * 60         # how long a password check stays good for destructive actions
MAX_FAILS = 5                 # wrong passwords allowed...
FAIL_WINDOW = "-15 minutes"   # ...within this window (per account and per IP)


def staff_role(user=None):
    user = user if user is not None else g.get("user")
    if user is None:
        return None
    role = user["staff_role"]
    return role if role in STAFF_ROLES else None


def has_perm(role, permission):
    perms = PERMISSIONS.get(role, ())
    return "*" in perms or permission in perms


def can(permission):
    """For templates and views: may the signed-in person do this?"""
    role = staff_role()
    return bool(role and has_perm(role, permission))


# --------------------------------------------------------------------------- #
# Unlock state (kept in the signed session cookie)
# --------------------------------------------------------------------------- #
def _state():
    state = session.get("admin")
    if not isinstance(state, dict) or g.user is None or state.get("uid") != g.user["id"]:
        return None
    return state


def is_unlocked():
    state = _state()
    if state is None:
        return False
    now = time.time()
    return now - state["seen"] <= IDLE_SECONDS and now - state["since"] <= MAX_SESSION_SECONDS


def unlock_expires_at():
    """Epoch second when the console will lock if nothing else happens (None when locked)."""
    state = _state()
    if state is None or not is_unlocked():
        return None
    return int(min(state["seen"] + IDLE_SECONDS, state["since"] + MAX_SESSION_SECONDS))


def sudo_active():
    state = _state()
    return bool(state and is_unlocked() and time.time() - state.get("sudo", 0) <= SUDO_SECONDS)


def mark_unlocked():
    now = time.time()
    session["admin"] = {"uid": g.user["id"], "since": now, "seen": now, "sudo": now}
    session.modified = True


def mark_sudo():
    state = _state()
    if state is not None:
        state["sudo"] = time.time()
        session["admin"] = state
        session.modified = True


def lock():
    session.pop("admin", None)


def touch():
    state = _state()
    if state is not None:
        state["seen"] = time.time()
        session["admin"] = state
        session.modified = True


# --------------------------------------------------------------------------- #
# Redirect targets
# --------------------------------------------------------------------------- #
def safe_admin_next(target):
    """Only ever send people back to somewhere inside the console."""
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/admin") or target.startswith("//"):
        return None
    return target


def _return_target():
    """Where to come back to after a password prompt. A POST cannot be replayed, so send people to the page they were on."""
    if request.method == "GET":
        return request.full_path.rstrip("?")
    ref = urlparse(request.referrer or "")
    return safe_admin_next(ref.path + (f"?{ref.query}" if ref.query else "")) or url_for("admin.index")


# --------------------------------------------------------------------------- #
# Decorators
# --------------------------------------------------------------------------- #
def staff_session(view):
    """Signed in with a staff role. Used by the password prompts, which must work while the console is locked."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Sign in to continue.", "info")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if staff_role() is None:
            abort(404)
        return view(*args, **kwargs)
    return wrapped


def staff_required(permission="admin.view"):
    def decorator(view):
        @wraps(view)
        @staff_session
        def wrapped(*args, **kwargs):
            if not has_perm(staff_role(), permission):
                abort(403, "Your staff role doesn't include that part of the console.")
            if not is_unlocked():
                lock()
                return redirect(url_for("admin.unlock", next=_return_target()))
            touch()
            return view(*args, **kwargs)
        return wrapped
    return decorator


def sudo_required(view):
    """Add under @staff_required on anything destructive: needs a password check in the last few minutes."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not sudo_active():
            flash("Confirm your password to continue.", "info")
            return redirect(url_for("admin.confirm", next=_return_target()))
        return view(*args, **kwargs)
    return wrapped


# --------------------------------------------------------------------------- #
# Password prompt rate limiting
# --------------------------------------------------------------------------- #
def recent_failures(user_id, ip):
    db = get_db()
    row = db.execute(
        "SELECT (SELECT COUNT(*) FROM admin_attempts WHERE user_id = ? AND at > datetime('now', ?)), "
        "       (SELECT COUNT(*) FROM admin_attempts WHERE ip = ? AND at > datetime('now', ?))",
        (user_id, FAIL_WINDOW, ip, FAIL_WINDOW)).fetchone()
    return max(row[0], row[1])


def record_failure(user_id, ip):
    db = get_db()
    db.execute("INSERT INTO admin_attempts (user_id, ip) VALUES (?, ?)", (user_id, ip))
    db.execute("DELETE FROM admin_attempts WHERE at < datetime('now', '-1 day')")
