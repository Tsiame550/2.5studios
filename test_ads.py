import io
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["STUDIOS_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as studios  # noqa: E402

PW = "password123"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64
EXE = b"MZ" + b"\x00" * 64


def token(client, url):
    html = client.get(url, follow_redirects=True).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def db():
    d = sqlite3.connect(studios.DATA_DIR / "studios.db")
    d.row_factory = sqlite3.Row
    return d


def make_user(name, staff=None):
    c = studios.app.test_client()
    r = c.post("/register", data={"csrf_token": token(c, "/register"), "username": name,
                                  "email": f"{name}@x.com", "password": PW, "role": "listener"})
    assert r.status_code == 302
    if staff:
        with db() as d:
            d.execute("UPDATE users SET staff_role = ? WHERE username = ?", (staff, name))
    return c


def unlock(c):
    return c.post("/admin/unlock", data={"csrf_token": token(c, "/admin/unlock"), "password": PW, "next": "/admin/"})


def ad_form(c, media=(JPEG, "a.jpg"), **over):
    data = {"csrf_token": token(c, "/admin/ads/new"), "placement": "discover_banner", "name": "Test ad",
            "alt_text": "A test banner", "headline": "Big sale", "cta_label": "Shop", "link_type": "custom",
            "link_url": "https://example.com/x"}
    data.update(over)
    if media:
        data["media"] = (io.BytesIO(media[0]), media[1])
    return data


class Ads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ads = make_user("adsguy", "ads")
        unlock(cls.ads)
        cls.mod = make_user("modguy", "moderator")
        unlock(cls.mod)
        cls.owner = make_user("boss", "owner")
        unlock(cls.owner)

    def setUp(self):
        with db() as d:
            d.execute("DELETE FROM ads")
        for f in studios.ADS_DIR.iterdir():
            f.unlink()

    def create(self, **kw):
        r = self.ads.post("/admin/ads/new", data=ad_form(self.ads, **kw), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:600])
        with db() as d:
            return d.execute("SELECT * FROM ads ORDER BY id DESC LIMIT 1").fetchone()

    def publish(self, ad_id):
        t = token(self.ads, "/admin/ads")
        self.ads.post(f"/admin/ads/{ad_id}/status", data={"csrf_token": t, "status": "live"})

    # -- access ------------------------------------------------------------
    def test_only_ad_staff_reach_the_screens(self):
        self.assertEqual(self.ads.get("/admin/ads").status_code, 200)
        self.assertEqual(self.owner.get("/admin/ads").status_code, 200)
        self.assertEqual(self.mod.get("/admin/ads").status_code, 403)
        self.assertEqual(self.mod.get("/admin/ads/new").status_code, 403)
        anon = studios.app.test_client()
        self.assertEqual(anon.get("/admin/ads").status_code, 302)

    # -- creating ----------------------------------------------------------
    def test_create_image_ad_starts_as_draft_and_is_not_public(self):
        ad = self.create()
        self.assertEqual((ad["status"], ad["kind"]), ("draft", "image"))
        self.assertTrue((studios.ADS_DIR / ad["media"]).exists())
        html = studios.app.test_client().get("/discover").get_data(as_text=True)
        self.assertNotIn("Sponsored", html)

    def test_rejects_bad_uploads_and_links(self):
        cases = [dict(media=(EXE, "evil.jpg")),                       # wrong content, right extension
                 dict(media=None),                                    # no file
                 dict(alt_text=""),                                   # image needs a description
                 dict(link_url="javascript:alert(1)"),
                 dict(link_url="//evil.com"),
                 dict(placement="nowhere"),
                 dict(starts_at="2026-02-01", ends_at="2026-01-01"),
                 dict(cta_label="Go", link_type="none", link_url="")]
        for over in cases:
            r = self.ads.post("/admin/ads/new", data=ad_form(self.ads, **over), content_type="multipart/form-data")
            self.assertEqual(r.status_code, 400, over)
        with db() as d:
            self.assertEqual(d.execute("SELECT COUNT(*) FROM ads").fetchone()[0], 0)
        self.assertEqual(list(studios.ADS_DIR.iterdir()), [])         # nothing left on disk either

    def test_poster_only_for_video(self):
        data = ad_form(self.ads)
        data["poster"] = (io.BytesIO(PNG), "p.png")
        r = self.ads.post("/admin/ads/new", data=data, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)

    # -- showing -----------------------------------------------------------
    def test_published_image_shows_on_discover_and_counts_views(self):
        ad = self.create()
        self.publish(ad["id"])
        pub = studios.app.test_client()
        html = pub.get("/discover").get_data(as_text=True)
        self.assertIn("Sponsored", html)
        self.assertIn("Big sale", html)
        self.assertIn(f"/ad/{ad['id']}/go", html)
        self.assertIn(f"/media/ads/{ad['media']}", html)
        with pub.get(f"/media/ads/{ad['media']}") as media:
            self.assertEqual(media.status_code, 200)
        with db() as d:
            self.assertEqual(d.execute("SELECT views FROM ads").fetchone()[0], 1)

    def test_video_ad_on_landing_page(self):
        ad = self.create(media=(MP4, "v.mp4"), placement="landing_feature", alt_text="")
        self.assertEqual(ad["kind"], "video")
        self.publish(ad["id"])
        html = studios.app.test_client().get("/").get_data(as_text=True)
        self.assertIn('<video class="ad-video"', html)
        self.assertIn("muted", html)
        self.assertNotIn("Sponsored", studios.app.test_client().get("/discover").get_data(as_text=True))

    def test_staff_views_are_not_counted(self):
        ad = self.create()
        self.publish(ad["id"])
        self.ads.get("/discover")
        with db() as d:
            self.assertEqual(d.execute("SELECT views FROM ads").fetchone()[0], 0)

    def test_schedule_and_pause_hide_the_ad(self):
        future = self.create(starts_at="2999-01-01")
        self.publish(future["id"])
        self.assertNotIn("Sponsored", studios.app.test_client().get("/discover").get_data(as_text=True))
        with db() as d:
            d.execute("UPDATE ads SET starts_at = NULL, ends_at = '2000-01-01'")
        self.assertNotIn("Sponsored", studios.app.test_client().get("/discover").get_data(as_text=True))
        with db() as d:
            d.execute("UPDATE ads SET ends_at = NULL")
        self.assertIn("Sponsored", studios.app.test_client().get("/discover").get_data(as_text=True))
        t = token(self.ads, "/admin/ads")
        self.ads.post(f"/admin/ads/{future['id']}/status", data={"csrf_token": t, "status": "paused"})
        self.assertNotIn("Sponsored", studios.app.test_client().get("/discover").get_data(as_text=True))

    def test_click_redirects_and_counts_only_when_live(self):
        ad = self.create()
        pub = studios.app.test_client()
        r = pub.get(f"/ad/{ad['id']}/go")                          # draft: still redirects, not counted
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "https://example.com/x"))
        self.publish(ad["id"])
        pub.get(f"/ad/{ad['id']}/go")
        with db() as d:
            self.assertEqual(d.execute("SELECT clicks FROM ads").fetchone()[0], 1)
        self.assertEqual(pub.get("/ad/99999/go").status_code, 404)

    def test_ad_without_link_is_not_clickable(self):
        ad = self.create(link_type="none", link_url="", cta_label="")
        self.publish(ad["id"])
        html = studios.app.test_client().get("/discover").get_data(as_text=True)
        self.assertIn("Sponsored", html)
        self.assertNotIn("/go", html)
        self.assertEqual(studios.app.test_client().get(f"/ad/{ad['id']}/go").status_code, 404)

    # -- link targets ------------------------------------------------------
    def _seed_creators(self):
        with db() as d:
            for name, n in (("fewlistings", 1), ("toplistings", 3)):
                d.execute("INSERT OR IGNORE INTO users (username, email, password_hash, role) VALUES (?,?,?,'creator')",
                          (name, f"{name}@x.com", "x"))
                uid = d.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]
                if not d.execute("SELECT 1 FROM products WHERE seller_id = ?", (uid,)).fetchone():
                    for i in range(n):
                        d.execute("INSERT INTO products (seller_id, title, category, price_cents, file, file_name) "
                                  "VALUES (?,?,?,0,'f.mp3','f.mp3')", (uid, f"{name} track {i}", "beat"))
            return {r["username"]: r["id"] for r in d.execute("SELECT id, username FROM users")}

    def test_link_to_creator_and_listing(self):
        ids = self._seed_creators()
        html = self.ads.get("/admin/ads/new").get_data(as_text=True)
        self.assertLess(html.index("toplistings · 3"), html.index("fewlistings · 1"))   # most listings first
        ad = self.create(link_type="creator", link_creator_id=str(ids["toplistings"]), link_url="", cta_label="Visit")
        self.assertEqual(ad["link_url"], "/u/toplistings")
        self.publish(ad["id"])
        r = studios.app.test_client().get(f"/ad/{ad['id']}/go")              # signed out: sign in first
        self.assertEqual(r.headers["Location"], "/login?next=/u/toplistings")
        self.assertEqual(self.ads.get(f"/ad/{ad['id']}/go").headers["Location"], "/u/toplistings")  # signed in
        with db() as d:
            pid = d.execute("SELECT id FROM products WHERE seller_id = ?", (ids["fewlistings"],)).fetchone()[0]
        ad2 = self.create(link_type="product", link_product_id=str(pid), link_url="")
        self.assertEqual(ad2["link_url"], f"/product/{pid}")
        with db() as d:
            d.execute("UPDATE products SET active = 0 WHERE id = ?", (pid,))
        r = self.ads.get(f"/ad/{ad2['id']}/go")
        self.assertEqual(r.headers["Location"], "/discover")                          # removed listing: no dead link

    def test_rejects_unknown_creator_or_listing(self):
        for over in (dict(link_type="creator", link_creator_id="99999"), dict(link_type="product", link_product_id="x"),
                     dict(link_type="creator"), dict(link_type="bogus")):
            r = self.ads.post("/admin/ads/new", data=ad_form(self.ads, **over), content_type="multipart/form-data")
            self.assertEqual(r.status_code, 400, over)

    # -- editing and deleting ----------------------------------------------
    def test_edit_replaces_file_and_audits(self):
        ad = self.create()
        old = studios.ADS_DIR / ad["media"]
        data = ad_form(self.ads, media=(PNG, "n.png"), headline="New headline")
        r = self.ads.post(f"/admin/ads/{ad['id']}", data=data, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        with db() as d:
            row = d.execute("SELECT * FROM ads").fetchone()
            acts = [a[0] for a in d.execute("SELECT action FROM admin_audit")]
        self.assertEqual(row["headline"], "New headline")
        self.assertNotEqual(row["media"], ad["media"])
        self.assertFalse(old.exists())
        self.assertTrue((studios.ADS_DIR / row["media"]).exists())
        self.assertIn("ads.create", acts)
        self.assertIn("ads.update", acts)

    def test_edit_form_prefills(self):
        ad = self.create()
        html = self.ads.get(f"/admin/ads/{ad['id']}").get_data(as_text=True)
        self.assertIn('value="Test ad"', html)

    def test_delete_needs_recent_password_then_removes_files(self):
        ad = self.create()
        path = studios.ADS_DIR / ad["media"]
        with self.ads.session_transaction() as s:
            s["admin"] = {**s["admin"], "sudo": 0}                 # last password check was long ago
        t = token(self.ads, "/admin/ads")
        r = self.ads.post(f"/admin/ads/{ad['id']}/delete", data={"csrf_token": t})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/admin/confirm", r.headers["Location"])
        self.assertTrue(path.exists())
        unlock(self.ads)                                           # fresh password check
        t = token(self.ads, "/admin/ads")
        self.ads.post(f"/admin/ads/{ad['id']}/delete", data={"csrf_token": t})
        self.assertFalse(path.exists())
        with db() as d:
            self.assertEqual(d.execute("SELECT COUNT(*) FROM ads").fetchone()[0], 0)

    def test_admin_list_renders_with_ads(self):
        self.create()
        html = self.ads.get("/admin/ads").get_data(as_text=True)
        self.assertIn("Test ad", html)
        self.assertIn("Landing page", html)
        self.assertIn("Content-Security-Policy", str(self.ads.get("/admin/ads").headers))


if __name__ == "__main__":
    unittest.main()