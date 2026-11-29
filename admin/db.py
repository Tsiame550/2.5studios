"""The console shares the public site's database connection; app.py hands the opener over in init_admin()."""
from flask import current_app


def get_db():
    return current_app.config["STUDIOS_GET_DB"]()
