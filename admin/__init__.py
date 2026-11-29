"""2.5 Studios admin console. Registered by app.py with `init_admin(app, get_db)`.

Nothing in this package imports app.py: it reaches the database and settings through Flask's `current_app`,
so the public site and the console stay independent."""
from flask import abort, g, request

from .cli import COMMANDS
from .security import staff_role
from .settings import get_setting
from .views import bp
from . import ads as _ads  # noqa: F401  (registers the advert screens on the blueprint)
from .ads_core import click as ad_click, pick as pick_ad  # noqa: F401  (used by the public site)

# Pages that stay reachable during maintenance so staff can still sign in.
MAINTENANCE_OPEN = {"static", "login", "logout", "google_login", "google_callback"}


def init_admin(app, get_db, ads_dir):
    app.config["STUDIOS_GET_DB"] = get_db
    app.config["STUDIOS_ADS_DIR"] = ads_dir
    app.register_blueprint(bp)
    for command in COMMANDS:
        app.cli.add_command(command)


def enforce_maintenance():
    """Call from the public before_request hook: shows the maintenance notice to everyone except staff."""
    if request.blueprint == "admin" or request.endpoint in MAINTENANCE_OPEN:
        return
    if get_setting("site.maintenance") and staff_role() is None:
        abort(503, get_setting("site.maintenance_message"))