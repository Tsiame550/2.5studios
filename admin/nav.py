"""The console's navigation map. Only screens that exist (an endpoint) are shown; planned ones are listed here
so the structure is decided up front, and appear in the sidebar the moment they get an endpoint."""
from .security import has_perm

# (section, [(label, endpoint or None, permission, phase when it ships, icon name)])
NAV = [
    ("Overview", [("Dashboard", "admin.index", "admin.view", 0, "dashboard"),
                  ("Listening metrics", "admin.listening_metrics", "metrics.view", 0, "dashboard")]),
    ("Appearance", [("Backgrounds", None, "appearance.view", 1, None),
                    ("Announcements", None, "content.view", 4, None)]),
    ("Advertising", [("Ads", "admin.ads", "ads.view", 2, "ads"),
                     ("Campaigns", None, "ads.view", 2, None),
                     ("Reports", None, "ads.view", 2, None)]),
    ("Catalog", [("Listings", None, "catalog.view", 3, None),
                 ("Moderation queue", None, "catalog.moderate", 3, None)]),
    ("People", [("Users", None, "users.view", 3, None)]),
    ("Commerce", [("Orders", None, "commerce.view", 4, None),
                  ("Refunds", None, "commerce.refund", 4, None)]),
    ("Content", [("Pages", None, "content.view", 4, None),
                 ("Broadcasts", None, "content.view", 4, None)]),
    ("System", [("Media library", None, "media.view", 1, None),
                ("Settings", "admin.settings", "settings.edit", 0, "settings"),
                ("Audit log", "admin.audit_log", "audit.view", 0, "audit")]),
]


def visible_nav(role):
    """Flat list of the screens that exist and that this staff role may open."""
    return [dict(label=label, endpoint=endpoint, icon=icon or "dashboard", section=section)
            for section, items in NAV
            for label, endpoint, perm, _phase, icon in items
            if endpoint and has_perm(role, perm)]