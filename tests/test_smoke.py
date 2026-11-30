import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["STUDIOS_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as studios  # noqa: E402
from admin.settings import PAYMENTS_ENABLED, save  # noqa: E402


def token(client, url="/login"):
    html = client.get(url, follow_redirects=True).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def register(client, name, role="creator"):
    t = token(client, "/register")
    return client.post("/register", data={"csrf_token": t, "username": name,
                                          "email": f"{name}@x.com", "password": "password123", "role": role})


class Smoke(unittest.TestCase):
    def setUp(self):
        self.seller, self.buyer = studios.app.test_client(), studios.app.test_client()

    def test_full_flow(self):
        self.assertEqual(self.seller.get("/").status_code, 200)
        self.assertEqual(self.seller.get("/discover").status_code, 200)
        self.assertEqual(self.seller.get("/studio/new").status_code, 302)  # needs login

        self.assertEqual(register(self.seller, "alice").status_code, 302)
        t = token(self.seller, "/studio/new")
        r = self.seller.post("/studio/new", content_type="multipart/form-data", data={
            "csrf_token": t, "title": "Night Tape", "category": "beat", "price": "9.99",
            "bpm": "90", "genre": "Lo-fi", "description": "chill",
            "preview": (io.BytesIO(b"ID3fake"), "p.mp3"),
            "file": (io.BytesIO(b"PKzip"), "pack.zip")})
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:300])
        pid = int(r.headers["Location"].rsplit("/", 1)[-1])

        # bad upload type is rejected
        t = token(self.seller, "/studio/new")
        r = self.seller.post("/studio/new", content_type="multipart/form-data", data={
            "csrf_token": t, "title": "x", "category": "beat", "price": "1",
            "file": (io.BytesIO(b"MZ"), "evil.exe")})
        self.assertEqual(r.status_code, 400)

        # discover + live partial + search
        self.assertIn("Night Tape", self.buyer.get("/discover").get_data(as_text=True))
        part = self.buyer.get("/discover", query_string={
            "partial": 1, "q": "tape  ALICE lo-fi", "category": "beat",
        }).get_data(as_text=True)
        self.assertIn("Night Tape", part)
        self.assertIn('aria-label="Remove filter: Beats"', part)
        self.assertNotIn("<html", part)
        for query in ("zzz", "%", "_"):
            empty = self.buyer.get("/discover", query_string={
                "partial": 1, "q": query, "bpm_min": 90, "bpm_max": 119,
            }).get_data(as_text=True)
            self.assertIn('data-total="0"', empty)
            self.assertIn("No tracks found", empty)
            self.assertRegex(empty, r'href="/discover\?bpm_min=90&amp;bpm_max=119"[^>]*>Clear search')
        tempo = self.buyer.get("/discover?partial=1&bpm_min=90&bpm_max=119").get_data(as_text=True)
        self.assertIn("Night Tape", tempo)
        self.assertIn('aria-label="Remove filter: 90–119 BPM"', tempo)

        remix = self.seller.post("/studio/new", content_type="multipart/form-data", data={
            "csrf_token": token(self.seller, "/studio/new"), "title": "Night Remix Tape",
            "category": "beat", "price": "0", "description": "Remix", "file": (io.BytesIO(b"PKzip"), "remix.zip"),
        })
        self.assertEqual(remix.status_code, 302)
        remix_id = int(remix.headers["Location"].rsplit("/", 1)[-1])
        search_url = "/discover?partial=1&q=night+tape"
        recommended = self.buyer.get(search_url).get_data(as_text=True)
        newest = self.buyer.get(search_url + "&sort=new").get_data(as_text=True)
        self.assertLess(recommended.index(">Night Tape</a>"), recommended.index(">Night Remix Tape</a>"))
        self.assertLess(newest.index(">Night Remix Tape</a>"), newest.index(">Night Tape</a>"))

        # buyer: CSRF, gated download, buy, download
        register(self.buyer, "bob", "listener")
        self.assertEqual(self.buyer.post(f"/product/{pid}/buy", data={}).status_code, 400)
        self.assertEqual(self.buyer.get(f"/product/{pid}/download").status_code, 403)
        t = token(self.buyer, f"/product/{remix_id}")
        for enabled in (False, True):
            with studios.app.app_context():
                save(PAYMENTS_ENABLED, enabled, None)
                studios.get_db().commit()
            expected = ("waiting for an M-Pesa connection" if enabled else "off during the beta")
            self.assertIn(expected, self.buyer.get(f"/product/{pid}").get_data(as_text=True))
            self.assertEqual(self.buyer.post(f"/product/{pid}/buy", data={"csrf_token": t}).status_code, 302)
            self.assertEqual(self.buyer.get(f"/product/{pid}/download").status_code, 403)
            self.buyer.post(f"/cart/add/{pid}", data={"csrf_token": t})
            self.buyer.post(f"/cart/add/{remix_id}", data={"csrf_token": t})
            self.assertEqual(self.buyer.post("/cart/checkout", data={"csrf_token": t}).status_code, 302)
            self.assertEqual(self.buyer.get(f"/product/{pid}/download").status_code, 403)
            self.assertEqual(self.buyer.get(f"/product/{remix_id}/download").status_code, 403)

        self.buyer.post(f"/cart/remove/{pid}", data={"csrf_token": t})
        self.assertEqual(self.buyer.post("/cart/checkout", data={"csrf_token": t}).status_code, 302)
        with self.buyer.get(f"/product/{remix_id}/download") as download:
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.data, b"PKzip")

        prev = re.search(r"/media/previews/[\w.]+", self.buyer.get(f"/product/{pid}").get_data(as_text=True))
        with self.buyer.get(prev.group(0)) as preview:
            self.assertEqual(preview.status_code, 200)

        # Removed listings stay available to buyers who already claimed them.
        t = token(self.seller, "/dashboard")
        self.seller.post(f"/product/{remix_id}/remove", data={"csrf_token": t})
        self.assertNotIn("Night Remix Tape", self.buyer.get("/discover").get_data(as_text=True))
        with self.buyer.get(f"/product/{remix_id}/download") as download:
            self.assertEqual(download.status_code, 200)

    def test_listening_hub_is_personal_and_tracks_replays(self):
        listener = self.buyer
        guest = studios.app.test_client()
        self.assertEqual(register(self.seller, "hubcreator").status_code, 302)
        self.assertEqual(register(listener, "hublistener", "listener").status_code, 302)
        self.assertEqual(guest.get("/favorites").status_code, 302)
        self.assertEqual(listener.get("/favorites").status_code, 200)
        with listener.session_transaction() as session:
            csrf = session["csrf"]
        self.assertEqual(listener.post("/u/hubcreator/follow", data={"csrf_token": csrf}).status_code, 200)

        product_ids = []
        for title in ("Hub First", "Hub Second", "Hub Unplayable"):
            form = {
                "csrf_token": token(self.seller, "/studio/new"), "title": title,
                "category": "beat", "price": "0", "description": "Listening hub fixture",
                "file": (io.BytesIO(b"PKzip"), "hub.zip"),
            }
            if title != "Hub Unplayable":
                form["preview"] = (io.BytesIO(b"ID3fake"), "hub.mp3")
            created = self.seller.post("/studio/new", data=form)
            self.assertEqual(created.status_code, 302)
            product_ids.append(int(created.headers["Location"].rsplit("/", 1)[-1]))
        first, second, unplayable = product_ids
        hub = listener.get("/favorites").get_data(as_text=True)
        self.assertIn("New from creators you follow", hub)
        self.assertIn("Hub Second", hub)
        self.assertIn("Play a preview to find it here", hub)

        self.assertEqual(listener.post(f"/product/{first}/favorite", data={"csrf_token": csrf}).status_code, 200)
        self.assertIn("Hub First", listener.get("/favorites?section=saved").get_data(as_text=True))
        self.assertEqual(listener.post(f"/product/{first}/preview-played").status_code, 400)
        self.assertEqual(listener.post(f"/product/{unplayable}/preview-played", data={"csrf_token": csrf}).status_code, 404)
        for pid in (first, second):
            self.assertEqual(listener.post(f"/product/{pid}/preview-played", data={"csrf_token": csrf}).status_code, 204)
        with studios.app.app_context():
            db = studios.get_db()
            db.execute("UPDATE preview_history SET played_at = '2000-01-01' WHERE product_id = ?", (first,))
            db.commit()
        self.assertEqual(listener.post(f"/product/{first}/preview-played", data={"csrf_token": csrf}).status_code, 204)
        recent = listener.get("/favorites?section=recent").get_data(as_text=True)
        self.assertLess(recent.index("Hub First"), recent.index("Hub Second"))
        self.assertEqual(recent.count(">Hub First</a>"), 1)
        self.assertNotIn("Hub Unplayable", recent)
        self.assertNotIn("Hub First", self.seller.get("/favorites?section=recent").get_data(as_text=True))

    def test_login_and_open_redirect(self):
        c = studios.app.test_client()
        register(c, "carol")
        t = token(c, "/dashboard")
        c.post("/logout", data={"csrf_token": t})
        t = token(c)
        r = c.post("/login?next=//evil.com", data={"csrf_token": t, "identifier": "carol", "password": "password123"})
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("evil.com", r.headers["Location"])
        t = token(c, "/dashboard")
        c.post("/logout", data={"csrf_token": t})
        t = token(c)
        r = c.post("/login", data={"csrf_token": t, "identifier": "carol", "password": "wrong"})
        self.assertEqual(r.status_code, 400)

    def test_static_pages(self):
        c = studios.app.test_client()
        for slug in ("about", "help", "terms", "contact"):
            self.assertEqual(c.get(f"/p/{slug}").status_code, 200)
        self.assertEqual(c.get("/p/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()
