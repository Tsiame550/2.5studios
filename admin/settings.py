"""Site settings: a code-defined registry (so every key has a type, default and validation) with values
stored in `site_settings`. Add a setting by adding one line to SETTINGS; nothing else needs to change."""
import json
from dataclasses import dataclass

from flask import g, has_request_context

from .db import get_db


@dataclass(frozen=True)
class Setting:
    key: str
    kind: str                  # "bool" | "text" | "int"
    default: object
    label: str
    help: str = ""
    group: str = "Site"
    max_len: int = 200         # text
    minimum: int = 0           # int
    maximum: int = 1_000_000   # int


PAYMENTS_ENABLED = "payments.enabled"

SETTINGS = {s.key: s for s in (
    Setting(PAYMENTS_ENABLED, "bool", False, "Paid checkout"),
    Setting("site.maintenance", "bool", False, "Maintenance mode",
            "Visitors see a notice instead of the site. Staff can still sign in and use the console."),
    Setting("site.maintenance_message", "text", "We're making some improvements and will be back shortly.",
            "Maintenance message", "Shown to visitors while maintenance mode is on.", max_len=200),
)}


class SettingError(ValueError):
    pass


def parse(setting, raw):
    """Turn a submitted form value into the stored value, or raise SettingError with a human message."""
    if setting.kind == "bool":
        return str(raw).lower() in ("1", "true", "on", "yes")
    if setting.kind == "text":
        text = str(raw or "").strip()
        if len(text) > setting.max_len:
            raise SettingError(f"{setting.label}: keep it under {setting.max_len} characters.")
        return text
    if setting.kind == "int":
        try:
            number = int(str(raw).strip())
        except ValueError:
            raise SettingError(f"{setting.label}: enter a whole number.") from None
        if not setting.minimum <= number <= setting.maximum:
            raise SettingError(f"{setting.label}: use a number from {setting.minimum} to {setting.maximum}.")
        return number
    raise SettingError(f"Unknown setting type for {setting.key}.")


def _load():
    values = {k: s.default for k, s in SETTINGS.items()}
    for row in get_db().execute("SELECT key, value_json FROM site_settings"):
        if row["key"] in SETTINGS:
            try:
                values[row["key"]] = json.loads(row["value_json"])
            except ValueError:
                pass                          # a damaged row falls back to the default
    return values


def all_settings():
    """Every setting's current value. Read at most once per request."""
    if not has_request_context():
        return _load()
    if "settings_cache" not in g:
        g.settings_cache = _load()
    return g.settings_cache


def get_setting(key):
    return all_settings()[key]


def save(key, value, user_id):
    """Store a value (the caller commits, together with its audit entry)."""
    get_db().execute(
        "INSERT INTO site_settings (key, value_json, updated_by, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, "
        "updated_by = excluded.updated_by, updated_at = CURRENT_TIMESTAMP",
        (key, json.dumps(value), user_id))
    if has_request_context():
        g.pop("settings_cache", None)
