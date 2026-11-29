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
        part = self.buyer.get("/discover?partial=1&q=lo-fi&category=beat").get_data(as_text=True)
        self.assertIn("Night Tape", part)
        self.assertNotIn("<html", part)
        self.assertIn("Nothing matches", self.buyer.get("/discover?partial=1&q=zzz").get_data(as_text=True))
        self.assertIn("Nothing matches", self.buyer.get("/discover?partial=1&q=%25").get_data(as_text=True))

        # buyer: CSRF, gated download, buy, download
        register(self.buyer, "bob", "listener")
        self.assertEqual(self.buyer.post(f"/product/{pid}/buy", data={}).status_code, 400)
        self.assertEqual(self.buyer.get(f"/product/{pid}/download").status_code, 403)
        t = token(self.buyer, f"/product/{pid}")
        self.assertEqual(self.buyer.post(f"/product/{pid}/buy", data={"csrf_token": t}).status_code, 302)
        d = self.buyer.get(f"/product/{pid}/download")
        self.assertEqual(d.status_code, 200)
        self.assertEqual(d.data, b"PKzip")

        # seller dashboard shows sale; preview is public
        dash = self.seller.get("/studio").get_data(as_text=True)
        self.assertIn("$9.99", dash)
        prev = re.search(r"/media/previews/[\w.]+", self.buyer.get(f"/product/{pid}").get_data(as_text=True))
        self.assertEqual(self.buyer.get(prev.group(0)).status_code, 200)

        # remove listing: hidden from discover, buyer keeps access
        t = token(self.seller, "/dashboard")
        self.seller.post(f"/product/{pid}/remove", data={"csrf_token": t})
        self.assertNotIn("Night Tape", self.buyer.get("/discover").get_data(as_text=True))
        self.assertEqual(self.buyer.get(f"/product/{pid}/download").status_code, 200)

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
