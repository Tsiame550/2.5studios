# 2.5 Studios

A marketplace to sell, buy and discover beats, songs, sample packs and music tools.
Flask + SQLite on the backend, plain HTML/CSS/JS on the front.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
flask --app app seed        # optional: adds demo listings
flask --app app run --debug
```

Open http://127.0.0.1:5000. Run tests with `python tests/test_smoke.py`.

## Layout

```
app.py              routes, database, uploads, auth
templates/          Jinja pages (base, landing, discover, product, sell, dashboard, auth)
static/css/style.css  design tokens + all styling
static/js/main.js   audio previews (one at a time) and live Discover filtering
instance/           created on first run: SQLite db + uploads (git-ignore this)
```

## What works now

- Landing page, matching the design
- Create account, sign in, sign out (hashed passwords, CSRF protection)
- Discover: live search, category filters, sorting
- Sell: cover image, public preview clip, private download file, price (free allowed)
- Product page with preview player, buy and download
- Dashboard: your listings, sales, earnings, and your purchased library
- Downloads are gated: only the seller and buyers can fetch the real file

## Before you launch

1. **Payments.** `buy()` is simulated. Replace it with Stripe Checkout (or Stripe Connect so sellers
   get paid) and only record the purchase after the payment webhook confirms it.
2. **Secret key + HTTPS.** Set `SECRET_KEY`, serve over HTTPS and set `SESSION_COOKIE_SECURE=True`.
3. **Production server.** Run behind gunicorn and nginx, not `flask run`.
4. **Storage.** Move uploads to S3/R2 and move SQLite to Postgres when traffic grows.
5. **Previews.** Cut or watermark preview audio server-side so full tracks can't be ripped from the public file.
6. **Trust and safety.** Email verification, rate limiting on login, upload virus scanning,
   and real Terms, licensing and refund pages (the footer pages are placeholders).

## Admin console

Staff sign in on the normal site, then open `/admin`. There is no signup path: staff access is granted from the command line.

```
flask --app app staff-grant <username> <owner|moderator|ads|support>
flask --app app staff-revoke <username>
flask --app app staff-list
```

- The console asks for your password to unlock, and locks itself after 30 minutes idle. Destructive actions ask again if the last check was over 5 minutes ago.
- What each staff role may do lives in one place: `PERMISSIONS` in `admin/security.py`.
- Every change is written to the append-only audit log (System → Audit log).
- New database changes go in `migrations.py` as numbered steps; they run automatically at startup.
- If you run behind nginx or another proxy, make sure the real client IP reaches Flask (e.g. werkzeug `ProxyFix`), or the audit log and login rate limit will see the proxy's address.
- Tests: `python tests/test_admin.py` and `python tests/test_ads.py`

### Ads (Advertising → Ads)

Staff with the `ads` (or `owner`) role manage landing-page and Discover adverts at `/admin/ads`: upload an image (JPG/PNG/WebP, 5 MB) or a video (MP4/WebM, 30 MB), add an optional headline, supporting line, button and link, set optional start/end dates, then Publish or Pause.

- New ads start as drafts. Videos play muted, looping and only while on screen; with "reduce motion" on they show the poster instead. Every ad carries a "Sponsored" label.
- Where ads can appear is one list: `PLACEMENTS` in `admin/ads_core.py`. To add a spot, add an entry there and put `{{ ad_slot(ad_for("your_key"), "card") }}` in a template (`templates/_ad.html` holds the shared look).
- If several ads are live in one spot, one is picked at random on each page load. A spot with no live ad renders nothing.
- Views and clicks are counted (staff views are not). Clicks go through `/ad/<id>/go`, which counts then redirects to the ad's link.
- Uploads are checked by their file contents, not their name. Files live in `instance/uploads/public/ads`. Deleting an ad asks for your password and removes its files.