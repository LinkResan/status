#!/usr/bin/env python3
"""LinkResan SEO / GEO / Backlink monitor — status-dashboard v2.2 (2026-12-07).

Founder request: "update the status dashboard so I can check the SEO/GEO
keywords and the backlinks we are monitoring online."

What this script measures AUTOMATICALLY (no API keys needed):

  1. On-page SEO health of every key marketing page:
     HTTP status, TTFB, title & meta-description length, canonical URL,
     OpenGraph tags, JSON-LD structured data, H1 presence, noindex check.
  2. GEO (Generative Engine Optimization) readiness:
     /llms.txt, robots.txt content-signals (ai-input / ai-train),
     sitemap.xml size, schema.org types present on the homepage.
  3. Backlink monitoring: for every known/scheduled backlink source it
     fetches the page and verifies (a) the page is alive, (b) it actually
     links to linkresan.ir, (c) the anchor text, (d) dofollow vs nofollow.

Keyword positions come from Search Console exports and CANNOT be scraped
here, so they are stored under `keywords` and preserved between runs —
update them whenever a new GSC Performance export arrives.

Output: data/seo.json (committed by the workflow when it changes).
The dashboard at https://linkresan.github.io/status/ renders this file in
its "SEO / GEO / Backlinks" section.
"""

import json
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DATA_PATH = REPO / "data" / "seo.json"

UA = "Mozilla/5.0 (compatible; LinkResanStatusBot/2.2; +https://linkresan.github.io/status/)"
SITE = "https://linkresan.ir"
TIMEOUT = 25
CTX = ssl.create_default_context()

# --- monitored marketing pages ------------------------------------------------
PAGES = [
    {"key": "home",      "name": "صفحه اصلی",            "url": f"{SITE}/"},
    {"key": "en",        "name": "نسخه انگلیسی",          "url": f"{SITE}/en"},
    {"key": "pricing",   "name": "قیمت‌گذاری",             "url": f"{SITE}/pricing"},
    {"key": "shortener", "name": "محصول کوتاه‌کننده",       "url": f"{SITE}/products/shortener"},
    {"key": "bulk",      "name": "ساخت انبوه",            "url": f"{SITE}/products/bulk"},
    {"key": "analytics", "name": "تحلیل حرفه‌ای",          "url": f"{SITE}/products/advanced-analytics"},
    {"key": "smartlink", "name": "لینک هوشمند",            "url": f"{SITE}/products/smart-link"},
    {"key": "knowledge", "name": "دانش‌نامه",              "url": f"{SITE}/knowledge"},
    {"key": "compare",   "name": "مقایسه رقبا",            "url": f"{SITE}/compare"},
    {"key": "faq",       "name": "سوالات متداول",          "url": f"{SITE}/faq"},
]

# --- backlink sources (week-1 directory program + owned properties) ----------
# status: live | pending  (pending = planned, not submitted yet)
BACKLINKS = [
    {"key": "github-org",      "source": "GitHub — سازمان رسمی LinkResan", "category": "برند / تکنولوژی",
     "url": "https://github.com/LinkResan", "phase": "week1", "status": "live",
     "note": "لینک سایت در README سازمان"},
    {"key": "github-main",     "source": "GitHub — ریپوی عمومی LinkResan", "category": "برند / تکنولوژی",
     "url": "https://github.com/LinkResan/LinkResan", "phase": "week1", "status": "live",
     "note": "لینک‌سازی از README محصول"},
    {"key": "markaztamas",     "source": "مرکز تماس — دایرکتوری مشاغل", "category": "دایرکتوری ایرانی",
     "url": "https://markaztamas.com/businesses/118286/", "phase": "week1", "status": "live",
     "note": "ثبت شده؛ در انتظار claim و اصلاح اینستاگرام به @linkresan"},
    {"key": "behtarino",       "source": "بهترینو — دایرکتوری کسب‌وکار", "category": "دایرکتوری ایرانی",
     "url": "https://behtarino.com/", "phase": "week1", "status": "pending",
     "note": "در انتظار ثبت (فقط نام کسب‌وکار لازم است)"},
    {"key": "tehranvibe",      "source": "TehranVibe — دایرکتوری تهران", "category": "دایرکتوری ایرانی",
     "url": "https://tehranvibe.com/", "phase": "week1", "status": "pending",
     "note": "در انتظار ثبت با رویکرد «سرویس آنلاین فعال در تهران»"},
    {"key": "avval",           "source": "اول — دایرکتوری اصناف ایران", "category": "دایرکتوری ایرانی",
     "url": "https://avval.ir/", "phase": "week1", "status": "pending",
     "note": "در انتظار ثبت؛ فرم چند مرحله‌ای"},
]


def fetch(url: str):
    """Return (status, headers, body, ttfb_ms) or (None, None, None, None)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fa,en"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX) as r:
            body = r.read(1_500_000).decode("utf-8", "replace")
            return r.status, dict(r.headers), body, int((time.time() - t0) * 1000)
    except urllib.error.HTTPError as e:
        try:
            body = e.read(400_000).decode("utf-8", "replace")
        except Exception:
            body = ""
        return e.code, dict(e.headers or {}), body, None
    except Exception:
        return None, None, None, None


def tag_content(html: str, prop: str):
    """Content of <meta property=...> or <meta name=...>."""
    m = re.search(
        r'<meta[^>]+(?:property|name)=["\']' + re.escape(prop) + r'["\'][^>]*>',
        html, re.I)
    if not m:
        return None
    c = re.search(r'content=["\'](.*)["\']', m.group(0), re.I)
    return c.group(1) if c else None


def check_page(page):
    status, _headers, html, ttfb = fetch(page["url"])
    out = {
        "url": page["url"], "status": status, "ttfb_ms": ttfb,
        "title": None, "title_len": 0, "desc_len": 0,
        "canonical": False, "og": False, "jsonld": 0, "h1": 0,
        "noindex": False, "ok": False,
    }
    if status != 200 or not html:
        return out
    t = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if t:
        out["title"] = re.sub(r"\s+", " ", t.group(1)).strip()
        out["title_len"] = len(out["title"])
    d = tag_content(html, "description")
    out["desc_len"] = len(d) if d else 0
    out["canonical"] = bool(re.search(r'<link[^>]+rel=["\']canonical["\']', html, re.I))
    out["og"] = bool(tag_content(html, "og:title") or tag_content(html, "og:description"))
    out["jsonld"] = len(re.findall(r'<script[^>]+application/ld\+json', html, re.I))
    out["h1"] = len(re.findall(r"<h1[\s>]", html, re.I))
    robots_meta = re.search(r'<meta[^>]+name=["\']robots["\'][^>]*>', html, re.I)
    out["noindex"] = bool(robots_meta and "noindex" in robots_meta.group(0).lower())
    out["ok"] = (
        10 <= out["title_len"] <= 70
        and 50 <= out["desc_len"] <= 320
        and out["canonical"] and out["og"]
        and out["jsonld"] >= 1 and out["h1"] >= 1
        and not out["noindex"]
    )
    return out


def check_geo():
    geo = {"llms_txt": False, "robots_signals": False, "sitemap_urls": 0, "schema_types": []}
    s, _h, body, _t = fetch(f"{SITE}/llms.txt")
    geo["llms_txt"] = s == 200 and "linkresan" in (body or "").lower()
    s, _h, body, _t = fetch(f"{SITE}/robots.txt")
    geo["robots_signals"] = s == 200 and bool(re.search(r"ai-input|ai-train|search:", body or "", re.I))
    s, _h, body, _t = fetch(f"{SITE}/sitemap.xml")
    if s == 200 and body:
        geo["sitemap_urls"] = len(re.findall(r"<loc>", body))
    s, _h, body, _t = fetch(f"{SITE}/")
    types = sorted(set(re.findall(r'"@type"\s*:\s*"([A-Za-z]+)"', body or "")))
    geo["schema_types"] = types[:12]
    return geo


LINK_RE = re.compile(
    r'<a\b[^>]*href=["\']([^"\']*linkresan\.ir[^"\']*)["\'][^>]*>(.*?)</a>',
    re.I | re.S)


def check_backlink(bl):
    status, _headers, html, _ttfb = fetch(bl["url"])
    out = {"url": bl["url"], "page_status": status, "linked": False,
           "anchor": None, "dofollow": None, "checked": now_iso()}
    # 403/405/429/503 from these directories is bot protection (JS challenge /
    # datacenter-IP blocking), not a dead page — the dashboard marks those as
    # "auto-check blocked" so a red herring never lands in the founder's face.
    if status in (403, 405, 429, 503):
        out["blocked"] = True
        return out
    if status != 200 or not html:
        return out
    m = LINK_RE.search(html)
    if not m:
        return out
    out["linked"] = True
    anchor = re.sub(r"<[^>]+>", "", m.group(2))
    out["anchor"] = re.sub(r"\s+", " ", anchor).strip()[:60] or "(بدون متن)"
    tag = m.group(0)
    out["dofollow"] = "nofollow" not in tag.lower()
    return out


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    existing = {}
    if DATA_PATH.exists():
        try:
            existing = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    pages = []
    for p in PAGES:
        pages.append({"key": p["key"], "name": p["name"], **check_page(p)})
        print(f"page {p['key']}: status={pages[-1]['status']} ok={pages[-1]['ok']}", flush=True)

    geo = check_geo()
    print(f"geo: llms={geo['llms_txt']} robots={geo['robots_signals']} "
          f"sitemap={geo['sitemap_urls']}", flush=True)

    links = []
    for bl in BACKLINKS:
        res = check_backlink(bl)
        links.append({
            "key": bl["key"], "source": bl["source"], "category": bl["category"],
            "phase": bl["phase"], "note": bl["note"], "declared": bl["status"],
            "page_status": res["page_status"], "linked": res["linked"],
            "anchor": res["anchor"], "dofollow": res["dofollow"],
            "blocked": res.get("blocked", False),
            "last_checked": res["checked"],
        })
        print(f"backlink {bl['key']}: page={res['page_status']} "
              f"linked={res['linked']}", flush=True)

    data = {
        "checked_at": now_iso(),
        "pages": pages,
        "geo": geo,
        "backlinks": links,
        # keyword data is preserved between runs (comes from GSC exports)
        "keywords": existing.get("keywords", []),
        "gsc_snapshot": existing.get("gsc_snapshot", {}),
    }
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    print(f"wrote {DATA_PATH}", flush=True)

    # commit when running under GitHub Actions
    if "--commit" in sys.argv:
        changed = subprocess.run(
            ["git", "status", "--porcelain", "data/seo.json"],
            cwd=REPO, capture_output=True, text=True).stdout.strip()
        if changed:
            subprocess.run(["git", "add", "data/seo.json"], cwd=REPO, check=True)
            subprocess.run(
                ["git", "commit", "-m",
                 "chore(seo): refresh SEO/GEO + backlink monitoring data"],
                cwd=REPO, check=True)
            push = subprocess.run(["git", "push"], cwd=REPO,
                                  capture_output=True, text=True)
            print(push.stdout or push.stderr, flush=True)
        else:
            print("no data change — nothing to commit", flush=True)


if __name__ == "__main__":
    main()
