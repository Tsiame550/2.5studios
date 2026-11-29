"""Staff accounts are created from the command line only - there is no signup path to the console.

    flask --app app staff-grant <username> <owner|moderator|ads|support>
    flask --app app staff-revoke <username>
    flask --app app staff-list
"""
import getpass

import click
from flask.cli import with_appcontext

from .audit import audit
from .db import get_db
from .security import STAFF_ROLES


def _actor():
    return (None, f"cli:{getpass.getuser()}")


def _find(db, username):
    row = db.execute("SELECT id, username, staff_role FROM users WHERE username = ?", (username,)).fetchone()
    if row is None:
        raise click.ClickException(f"No account named '{username}'. They need to register on the site first.")
    return row


@click.command("staff-grant")
@click.argument("username")
@click.argument("role", type=click.Choice(STAFF_ROLES))
@with_appcontext
def staff_grant(username, role):
    """Give an existing account staff access to the admin console."""
    db = get_db()
    user = _find(db, username)
    if user["staff_role"] == role:
        click.echo(f"{user['username']} is already {role}.")
        return
    db.execute("UPDATE users SET staff_role = ? WHERE id = ?", (role, user["id"]))
    audit("staff.grant", "user", user["id"], before={"staff_role": user["staff_role"]},
          after={"staff_role": role}, actor=_actor())
    db.commit()
    click.echo(f"{user['username']} is now {role}.")


@click.command("staff-revoke")
@click.argument("username")
@with_appcontext
def staff_revoke(username):
    """Remove an account's staff access."""
    db = get_db()
    user = _find(db, username)
    if not user["staff_role"]:
        click.echo(f"{user['username']} is not staff.")
        return
    owners = db.execute("SELECT COUNT(*) FROM users WHERE staff_role = 'owner'").fetchone()[0]
    if user["staff_role"] == "owner" and owners <= 1:
        raise click.ClickException("That is the only owner. Grant owner to someone else first.")
    db.execute("UPDATE users SET staff_role = NULL WHERE id = ?", (user["id"],))
    audit("staff.revoke", "user", user["id"], before={"staff_role": user["staff_role"]},
          after={"staff_role": None}, actor=_actor())
    db.commit()
    click.echo(f"{user['username']} is no longer staff.")


@click.command("staff-list")
@with_appcontext
def staff_list():
    """Show everyone with staff access."""
    rows = get_db().execute(
        "SELECT username, email, staff_role FROM users WHERE staff_role IS NOT NULL ORDER BY staff_role, username"
    ).fetchall()
    if not rows:
        click.echo("No staff yet. Try: flask --app app staff-grant <username> owner")
    for r in rows:
        click.echo(f"{r['staff_role']:<10} {r['username']:<24} {r['email']}")


COMMANDS = (staff_grant, staff_revoke, staff_list)
