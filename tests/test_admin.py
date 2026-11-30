import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["STUDIOS_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as studios  # noqa: E402
import migrations  # noqa: E402
from admin import security as sec  # noqa: E402

PW = "password123"


def token(client, url):
    html = client.get(url, follow_redirects=True).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def db():
    d = sqlite3.connect(studios.DATA_DIR / "studios.db")
    d.row_factory = sqlite3.Row
    return d


def make_user(name, staff=None, role="listener"):
    c = studios.app.test_client()
    t = token(c, "/register")
    r = c.post("/register", data={"csrf_token": t, "username": name, "email": f"{name}@x.com",
                                  "password": PW, "role": role})
    assert r.status_code == 302, r.get_data(as_text=True)[:200]
    if staff:
        with db() as d:
            d.execute("UPDATE users SET staff_role = ? WHERE username = ?", (staff, name))
    return c


def unlock(c, next_url="/admin/"):
    t = token(c, "/admin/unlock")
    return c.post("/admin/unlock", data={"csrf_token": t, "password": PW, "next": next_url})


class Admin(unittest.TestCase):
    def audit_actions(self):
        with db() as d:
            return [r["action"] for r in d.execute("SELECT action FROM admin_audit ORDER BY id")]

    # -- access -------------------------------------------------------------
    def test_anonymous_and_non_staff_cannot_reach_any_admin_route(self):
        anon = studios.app.test_client()
        for url in ("/admin/", "/admin/audit", "/admin/settings", "/admin/listening", "/admin/unlock", "/admin/confirm"):
            r = anon.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/login", r.headers["Location"])
        user = make_user("plain_user")
        for url in ("/admin/", "/admin/audit", "/admin/settings", "/admin/listening", "/admin/unlock", "/admin/confirm"):
            self.assertEqual(user.get(url).status_code, 404, url)
        t = token(user, "/settings")
        self.assertEqual(user.post("/admin/lock", data={"csrf_token": t}).status_code, 404)

    def test_staff_needs_to_unlock_then_lands_on_the_dashboard(self):
        c = make_user("owner1", "owner")
        r = c.get("/admin/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/admin/unlock", r.headers["Location"])
        r = unlock(c)
        self.assertEqual(r.status_code, 302)
        page = c.get("/admin/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Dashboard", page.get_data(as_text=True))
        self.assertIn("admin.unlock", self.audit_actions())
        self.assertIn("default-src 'none'", page.headers["Content-Security-Policy"])

    def test_permission_matrix(self):
        mod = make_user("mod1", "moderator")
        unlock(mod)
        self.assertEqual(mod.get("/admin/").status_code, 200)
        self.assertEqual(mod.get("/admin/audit").status_code, 403)      # owner only
        self.assertEqual(mod.get("/admin/settings").status_code, 403)
        self.assertEqual(mod.get("/admin/listening").status_code, 403)
        html = mod.get("/admin/").get_data(as_text=True)
        self.assertNotIn(">Audit log<", html)
        owner = make_user("owner2", "owner")
        unlock(owner)
        self.assertEqual(owner.get("/admin/audit").status_code, 200)
        self.assertTrue(sec.has_perm("ads", "ads.publish"))
        self.assertFalse(sec.has_perm("moderator", "ads.publish"))
        self.assertFalse(sec.has_perm("nonsense", "admin.view"))

    def test_listening_report_aggregates_only_supported_events(self):
        client = studios.app.test_client()
        csrf = token(client, "/login")
        self.assertEqual(client.post("/listening-metrics", data={"event": "search"}).status_code, 400)
        events = ("search", "search_empty", "search_converted", "preview_attempt", "preview_attempt",
                  "preview_started", "preview_failed", "saved_after_preview")
        for event in (*events, "unknown"):
            response = client.post("/listening-metrics", data={
                "csrf_token": csrf, "event": event, "query": "private search",
            })
            self.assertEqual(response.status_code, 400 if event == "unknown" else 204)
        with db() as d:
            d.execute("INSERT INTO listening_metrics (day, event, total) VALUES ('2000-01-01', 'search', 500)")
        owner = make_user("listeningowner", "owner")
        self.assertIn("/admin/unlock", owner.get("/admin/listening").headers["Location"])
        unlock(owner)
        response = owner.get("/admin/listening")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("1 of 2 searches", html)
        self.assertIn("1 of 2 attempts", html)
        self.assertIn("1 saves after 1 starts", html)
        self.assertNotIn("private search", html)
        self.assertNotIn("2000-01-01", html)

    def test_staff_without_a_listener_creator_role_is_not_forced_to_pick_one(self):
        c = make_user("owner3", "owner")
        with db() as d:
            d.execute("UPDATE users SET role = NULL WHERE username = 'owner3'")
        self.assertEqual(c.get("/admin/unlock").status_code, 200)

    # -- locking ------------------------------------------------------------
    def test_idle_timeout_and_manual_lock(self):
        c = make_user("owner4", "owner")
        unlock(c)
        self.assertEqual(c.get("/admin/").status_code, 200)
        with c.session_transaction() as s:
            s["admin"] = {**s["admin"], "seen": s["admin"]["seen"] - sec.IDLE_SECONDS - 5}
        self.assertEqual(c.get("/admin/").status_code, 302)
        unlock(c)
        t = token(c, "/admin/")
        c.post("/admin/lock", data={"csrf_token": t})
        self.assertEqual(c.get("/admin/").status_code, 302)
        self.assertIn("admin.lock", self.audit_actions())

    def test_wrong_password_is_rate_limited(self):
        c = make_user("owner5", "owner")
        t = token(c, "/admin/unlock")
        for _ in range(sec.MAX_FAILS):
            r = c.post("/admin/unlock", data={"csrf_token": t, "password": "nope"})
            self.assertEqual(r.status_code, 400)
        r = c.post("/admin/unlock", data={"csrf_token": t, "password": PW})   # even the right one is refused now
        self.assertEqual(r.status_code, 429)
        self.assertEqual(c.get("/admin/").status_code, 302)
        self.assertIn("admin.locked_out", self.audit_actions())

    def test_open_redirect_is_blocked(self):
        c = make_user("owner6", "owner")
        r = unlock(c, "https://evil.example/")
        self.assertTrue(r.headers["Location"].endswith("/admin/"))
        r = unlock(make_user("owner7", "owner"), "//evil.example")
        self.assertTrue(r.headers["Location"].endswith("/admin/"))

    # -- CSRF, sudo, settings ----------------------------------------------
    def test_admin_posts_need_csrf(self):
        c = make_user("owner8", "owner")
        unlock(c)
        self.assertEqual(c.post("/admin/settings", data={"site.maintenance": "on"}).status_code, 400)
        self.assertEqual(c.post("/admin/lock", data={}).status_code, 400)

    def test_settings_need_fresh_password_and_are_audited(self):
        c = make_user("owner9", "owner")
        unlock(c)
        with c.session_transaction() as s:   # password check has gone stale
            s["admin"] = {**s["admin"], "sudo": s["admin"]["sudo"] - sec.SUDO_SECONDS - 5}
        t = token(c, "/admin/settings")
        r = c.post("/admin/settings", data={"csrf_token": t, "site.maintenance_message": "Back soon"},
                   headers={"Referer": "http://localhost/admin/settings"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/admin/confirm", r.headers["Location"])
        with db() as d:
            self.assertIsNone(d.execute("SELECT 1 FROM site_settings WHERE value_json LIKE '%Back soon%'").fetchone())   # nothing saved
        t = token(c, "/admin/confirm")
        c.post("/admin/confirm", data={"csrf_token": t, "password": PW, "next": "/admin/settings"})
        t = token(c, "/admin/settings")
        r = c.post("/admin/settings", data={"csrf_token": t, "site.maintenance_message": "Back soon"})
        self.assertEqual(r.status_code, 302)
        with db() as d:
            row = d.execute("SELECT * FROM admin_audit WHERE action = 'settings.update' AND actor_name = 'owner9'").fetchone()
        self.assertEqual(row["target_id"], "site.maintenance_message")
        self.assertEqual(json.loads(row["after_json"]), {"site.maintenance_message": "Back soon"})
        self.assertEqual(row["actor_name"], "owner9")

    def test_payment_switch_requires_owner_and_is_audited(self):
        staff = make_user("payment_ads", "ads")
        unlock(staff)
        t = token(staff, "/settings")
        self.assertEqual(staff.post("/admin/settings/payments", data={"csrf_token": t, "enabled": "1"}).status_code, 403)
        owner = make_user("payment_owner", "owner")
        unlock(owner)
        t = token(owner, "/admin/settings")
        self.assertEqual(owner.post("/admin/settings/payments", data={"enabled": "1"}).status_code, 400)
        for enabled, value in (("1", True), ("0", False)):
            response = owner.post("/admin/settings/payments", data={"csrf_token": t, "enabled": enabled})
            self.assertEqual(response.status_code, 302)
            with db() as d:
                row = d.execute("SELECT value_json FROM site_settings WHERE key = 'payments.enabled'").fetchone()
                entry = d.execute(
                    "SELECT after_json FROM admin_audit WHERE target_id = 'payments.enabled' ORDER BY id DESC"
                ).fetchone()
            self.assertIs(json.loads(row["value_json"]), value)
            self.assertEqual(json.loads(entry["after_json"]), {"payments.enabled": value})

    def test_maintenance_mode_blocks_visitors_but_not_staff(self):
        owner = make_user("owner10", "owner")
        unlock(owner)
        t = token(owner, "/admin/settings")
        owner.post("/admin/settings", data={"csrf_token": t, "site.maintenance": "on",
                                            "site.maintenance_message": "Down for a bit"})
        visitor = studios.app.test_client()
        try:
            r = visitor.get("/discover")
            self.assertEqual(r.status_code, 503)
            self.assertIn("Down for a bit", r.get_data(as_text=True))
            self.assertEqual(visitor.get("/login").status_code, 200)         # staff must still be able to sign in
            self.assertEqual(owner.get("/discover").status_code, 200)         # staff browse normally
            self.assertEqual(owner.get("/admin/settings").status_code, 200)
        finally:
            t = token(owner, "/admin/settings")
            owner.post("/admin/settings", data={"csrf_token": t, "site.maintenance_message": "Down for a bit"})
        self.assertEqual(visitor.get("/discover").status_code, 200)

    # -- audit log ----------------------------------------------------------
    def test_audit_log_is_append_only(self):
        with db() as d:
            d.execute("INSERT INTO admin_audit (actor_name, action) VALUES ('t', 'test.event')")
        with self.assertRaises(sqlite3.DatabaseError):
            with db() as d:
                d.execute("UPDATE admin_audit SET action = 'x'")
        with self.assertRaises(sqlite3.DatabaseError):
            with db() as d:
                d.execute("DELETE FROM admin_audit")

    def test_audit_view_sorting_filtering_and_csv(self):
        c = make_user("owner11", "owner")
        unlock(c)
        with db() as d:
            d.execute("INSERT INTO admin_audit (actor_name, action, target_id) VALUES ('t', 'test.formula', '=1+1')")
        html = c.get("/admin/audit?q=test.formula&sort=DROP TABLE users&dir=sideways").get_data(as_text=True)
        self.assertIn("test.formula", html)                                   # bad sort name falls back safely
        self.assertIn("Nothing" if False else "No entries", c.get("/admin/audit?q=zzzzqq").get_data(as_text=True))
        self.assertEqual(c.get("/admin/audit?area=test&from=2000-01-01&to=2100-01-01&per=25").status_code, 200)
        r = c.get("/admin/audit?q=test.formula&format=csv")
        self.assertEqual(r.mimetype, "text/csv")
        self.assertIn("'=1+1", r.get_data(as_text=True))                      # formula cells are defused
        self.assertIn("audit.export", self.audit_actions())

    def test_secrets_are_redacted_in_audit(self):
        from admin.audit import audit
        with studios.app.test_request_context("/"):
            studios.g.user = None
            audit("test.redact", after={"password": "hunter2", "ok": 1}, actor=(None, "t"))
            studios.get_db().commit()
        with db() as d:
            row = d.execute("SELECT after_json FROM admin_audit WHERE action = 'test.redact'").fetchone()
        self.assertNotIn("hunter2", row["after_json"])

    # -- CLI + migrations ---------------------------------------------------
    def test_cli_grant_revoke_and_last_owner_guard(self):
        make_user("cli_user")
        runner = studios.app.test_cli_runner()
        self.assertEqual(runner.invoke(args=["staff-grant", "cli_user", "owner"]).exit_code, 0)
        with db() as d:
            self.assertEqual(d.execute("SELECT staff_role FROM users WHERE username='cli_user'").fetchone()[0], "owner")
        self.assertNotEqual(runner.invoke(args=["staff-grant", "ghost", "owner"]).exit_code, 0)
        self.assertNotEqual(runner.invoke(args=["staff-grant", "cli_user", "root"]).exit_code, 0)
        with db() as d:                                                       # make cli_user the only owner
            d.execute("UPDATE users SET staff_role = 'moderator' WHERE staff_role = 'owner' AND username != 'cli_user'")
        self.assertNotEqual(runner.invoke(args=["staff-revoke", "cli_user"]).exit_code, 0)
        self.assertIn("staff.grant", self.audit_actions())

    def test_migrations_upgrade_a_real_old_database_and_rerun_cleanly(self):
        old = Path(__file__).resolve().parent.parent / "instance" / "studios.db"
        if not old.exists():
            self.skipTest("no sample database")
        tmp = Path(tempfile.mkdtemp()) / "old.db"
        shutil.copy(old, tmp)
        conn = sqlite3.connect(tmp)
        before = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        for _ in range(2):                                                    # second run must be a no-op
            migrations.run(conn)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], before)
        self.assertEqual([r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY 1")],
                         [v for v, _, _ in migrations.MIGRATIONS])
        self.assertIn("staff_role", {r[1] for r in conn.execute("PRAGMA table_info(users)")})


if __name__ == "__main__":
    unittest.main()
