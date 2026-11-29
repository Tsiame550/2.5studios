"""Append-only audit trail. Call `audit(...)` in the same transaction as the change it describes,
then commit once: either both are saved or neither is."""
import json

from flask import g, has_request_context, request

from .db import get_db

REDACT = {"password", "password_hash", "token", "secret", "csrf_token"}
MAX_JSON = 20_000


def _clean(value):
    if isinstance(value, dict):
        return {k: ("[redacted]" if str(k).lower() in REDACT else _clean(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _dump(value):
    if value is None:
        return None
    text = json.dumps(_clean(value), default=str, sort_keys=True, ensure_ascii=False)
    return text if len(text) <= MAX_JSON else json.dumps({"truncated": True, "preview": text[:MAX_JSON // 4]})


def changes(before, after):
    """Keep only the keys whose value changed, so each entry shows exactly what moved."""
    before, after = before or {}, after or {}
    keys = [k for k in {**before, **after} if before.get(k) != after.get(k)]
    return {k: before.get(k) for k in keys}, {k: after.get(k) for k in keys}


def audit(action, target_type="", target_id="", before=None, after=None, actor=None):
    """Write one entry. `actor` is (id, name) and defaults to the signed-in person (CLI commands pass their own)."""
    if actor is None:
        user = g.get("user")
        actor = (user["id"], user["username"]) if user is not None else (None, "anonymous")
    ip = ua = ""
    if has_request_context():
        ip, ua = request.remote_addr or "", request.user_agent.string[:300]
    get_db().execute(
        "INSERT INTO admin_audit (actor_id, actor_name, action, target_type, target_id, "
        "before_json, after_json, ip, user_agent) VALUES (?,?,?,?,?,?,?,?,?)",
        (actor[0], actor[1], action, target_type, str(target_id), _dump(before), _dump(after), ip, ua))
