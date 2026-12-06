#!/usr/bin/env python3
"""
Turn a Reddit user's /upvoted listing (JSON) into an Atom/RSS feed and/or JSON.
Upvoted lists are private: you must use the session cookie of THAT account.
This script has its OWN cookie setting, separate from the one reddit_posts/comments use,
so a different account can run the other tools.

Usage:
    python reddit_upvoted.py USERNAME                       # writes USERNAME.upvoted.rss + .json (limit 20)
    python reddit_upvoted.py USERNAME --limit 50 -f rss -o -
    python reddit_upvoted.py USERNAME --pages 3             # follow 'after' for more
    python reddit_upvoted.py USERNAME --file upvoted.json   # parse a saved listing, no network/cookie

Cookie (checked in this order; NO fallback to the other tools' cookie):
    $REDDIT_UPVOTED_COOKIE  (full Cookie header)  or  $REDDIT_UPVOTED_SESSION  (reddit_session value)
    .env-reddit-upvoted next to this script (or in the current dir):
        REDDIT_UPVOTED_SESSION=<reddit_session cookie of the account whose upvotes you want>
        TOKEN=<secret for the CGI/WSGI endpoints, see reddit_web.py>
Requires: pip install curl_cffi   (Reddit blocks plain clients; the cookie is only sent to *.reddit.com)
"""
import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import escape, unescape
from urllib.parse import urlparse

BASE = "https://www.reddit.com"
HOSTS = {"www": "https://www.reddit.com", "old": "https://old.reddit.com"}
ENV_FILE = ".env-reddit-upvoted"
IMG_RE = re.compile(r"\.(jpe?g|png|gif|webp|avif)$", re.I)
USER_RE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")


def read_env_file():
    """Parse KEY=VALUE lines of .env-reddit-upvoted (script dir, then cwd) into a dict."""
    for d in (os.path.dirname(os.path.realpath(__file__)), os.getcwd()):
        try:
            lines = open(os.path.join(d, ENV_FILE), encoding="utf-8").read().splitlines()
        except OSError:
            continue
        out = {}
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            if ln.startswith("export "):
                ln = ln[7:].strip()
            k, sep, v = ln.partition("=")
            out[k.strip() if sep else "REDDIT_UPVOTED_SESSION"] = (v if sep else ln).strip().strip("\"'")
        return out
    return {}


def load_cookie():
    env = read_env_file()
    get = lambda k: os.environ.get(k) or env.get(k)
    if get("REDDIT_UPVOTED_COOKIE"):
        return get("REDDIT_UPVOTED_COOKIE").strip()
    v = (get("REDDIT_UPVOTED_SESSION") or "").strip()
    if v:
        return v if v.startswith("reddit_session=") else f"reddit_session={v}"
    return None


def fetch_json(url):
    try:
        from curl_cffi import requests as cr
    except ImportError:
        raise RuntimeError("curl_cffi is required: pip install curl_cffi")
    cookie = load_cookie()
    if not cookie:
        raise RuntimeError(f"no cookie for the upvoted feed: put REDDIT_UPVOTED_SESSION=<value> in {ENV_FILE}")
    host = urlparse(url).hostname or ""
    if not (host == "reddit.com" or host.endswith(".reddit.com")):
        raise RuntimeError(f"refusing to send the Reddit cookie to {host!r}")
    r = cr.get(url, headers={"Cookie": cookie}, impersonate="chrome120", timeout=30)
    if r.status_code >= 400:
        body = " ".join((r.text or "")[:300].split())
        raise RuntimeError(f"HTTP {r.status_code} from {url} (cookie expired, or not the account named "
                           f"in the URL?); response starts: {body!r}")
    try:
        return r.json()
    except ValueError:
        raise RuntimeError("response was not JSON (captcha/login page?): " + " ".join(r.text[:200].split()))


def _u(url):
    return unescape(url) if url else url


def _images(p):
    """(list of image URLs to display, video URL or None)."""
    imgs = []
    meta = p.get("media_metadata") or {}
    if p.get("is_gallery") and meta:
        for it in (p.get("gallery_data") or {}).get("items", []):
            m = meta.get(it.get("media_id"))
            if not m or m.get("status") != "valid":
                continue
            sizes = [s for s in m.get("p", []) if s.get("x", 0) <= 960]      # skip the multi-MB original
            src = (sizes[-1] if sizes else m.get("s") or {}).get("u") or (m.get("s") or {}).get("u")
            if src:
                imgs.append(_u(src))
    url = p.get("url_overridden_by_dest") or p.get("url") or ""
    if not imgs and (p.get("post_hint") == "image" or IMG_RE.search(urlparse(url).path)) and not p.get("is_self"):
        imgs.append(_u(url))
    if not imgs:
        prev = ((p.get("preview") or {}).get("images") or [{}])[0]
        res = [r for r in prev.get("resolutions", []) if r.get("width", 0) <= 960]
        src = (res[-1] if res else prev.get("source") or {}).get("url")
        if not src and (p.get("thumbnail") or "").startswith("http"):
            src = p["thumbnail"]
        if src:
            imgs.append(_u(src))
    video = None
    if p.get("is_video"):
        video = ((p.get("secure_media") or {}).get("reddit_video") or {}).get("fallback_url")
    return imgs, _u(video) if video else None


def parse_listing(data):
    """Reddit listing JSON -> (items, after)."""
    out = []
    for ch in data.get("data", {}).get("children", []):
        p, kind = ch.get("data", {}), ch.get("kind")
        created = int(p.get("created_utc") or 0)
        iso = datetime.fromtimestamp(created, timezone.utc).isoformat() if created else None
        ed = p.get("edited")
        edited = int(ed) if isinstance(ed, (int, float)) and not isinstance(ed, bool) else bool(ed)
        if kind == "t3":
            imgs, video = _images(p)
            html = p.get("selftext_html") or ""
            if html.startswith("&lt;"):
                html = unescape(html)                      # without raw_json=1 it arrives escaped
            link = _u(p.get("url_overridden_by_dest") or p.get("url") or "")
            out.append({
                "kind": "post", "id": p.get("id"), "name": p.get("name"), "title": unescape(p.get("title", "")),
                "author": p.get("author"), "subreddit": p.get("subreddit"),
                "subreddit_name_prefixed": p.get("subreddit_name_prefixed"),
                "created_utc": created, "created_iso": iso, "edited": edited,
                "permalink": p.get("permalink"), "url": link, "domain": p.get("domain"),
                "is_self": bool(p.get("is_self")), "is_gallery": bool(p.get("is_gallery")),
                "is_video": bool(p.get("is_video")), "video_url": video, "images": imgs,
                "selftext": p.get("selftext") or "", "selftext_html": html,
                "link_flair_text": p.get("link_flair_text"), "over_18": bool(p.get("over_18")),
                "spoiler": bool(p.get("spoiler")), "locked": bool(p.get("locked")),
                "stickied": bool(p.get("stickied")), "score": p.get("score"), "ups": p.get("ups"),
                "upvote_ratio": p.get("upvote_ratio"), "num_comments": p.get("num_comments"),
            })
        elif kind == "t1":
            html = p.get("body_html") or ""
            if html.startswith("&lt;"):
                html = unescape(html)
            out.append({
                "kind": "comment", "id": p.get("id"), "name": p.get("name"),
                "title": f"Comment on {unescape(p.get('link_title', ''))}",
                "author": p.get("author"), "subreddit": p.get("subreddit"),
                "subreddit_name_prefixed": p.get("subreddit_name_prefixed"),
                "created_utc": created, "created_iso": iso, "edited": edited,
                "permalink": p.get("permalink") or "", "url": BASE + (p.get("permalink") or ""),
                "images": [], "selftext": p.get("body") or "", "selftext_html": html,
                "score": p.get("score"), "ups": p.get("ups"), "link_title": p.get("link_title"),
            })
    return out, data.get("data", {}).get("after")


ATOM = "http://www.w3.org/2005/Atom"


def to_atom(items, user):
    ET.register_namespace("", ATOM)
    q = lambda n: f"{{{ATOM}}}{n}"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    feed = ET.Element(q("feed"))
    ET.SubElement(feed, q("updated")).text = now
    ET.SubElement(feed, q("icon")).text = "https://www.redditstatic.com/icon.png/"
    ET.SubElement(feed, q("id")).text = f"/user/{user}/upvoted/.rss"
    ET.SubElement(feed, q("link"), rel="alternate", href=f"{BASE}/user/{user}/upvoted/", type="text/html")
    ET.SubElement(feed, q("title")).text = f"upvoted by {user}"
    for c in items:
        e = ET.SubElement(feed, q("entry"))
        a = ET.SubElement(e, q("author"))
        ET.SubElement(a, q("name")).text = f"/u/{c['author']}"
        ET.SubElement(a, q("uri")).text = f"{BASE}/user/{c['author']}"
        if c.get("subreddit"):
            ET.SubElement(e, q("category"), term=c["subreddit"], label=f"r/{c['subreddit']}")
        full = BASE + (c["permalink"] or "")
        media = "".join(f'<p><a href="{escape(c["url"] or full)}"><img src="{escape(i)}" '
                        f'alt="{escape(c["title"])}" style="max-width:100%"/></a></p>' for i in c["images"])
        if c.get("video_url"):
            media += f'<p><a href="{escape(full)}">[video]</a></p>'
        body = f'<div class="md">{c["selftext_html"]}</div>' if c["selftext_html"] else ""
        extra = f' <span><a href="{escape(c["url"])}">[{escape(c.get("domain") or "link")}]</a></span>' \
            if c["kind"] == "post" and not c["is_self"] else ""
        footer = (f' &#32; submitted by &#32; <a href="{BASE}/user/{c["author"]}"> /u/{c["author"]} </a>'
                  f' in <a href="{BASE}/{c["subreddit_name_prefixed"]}">{c["subreddit_name_prefixed"]}</a> <br/>'
                  f'{extra} <span><a href="{escape(full)}">[{c.get("num_comments", 0)} comments]</a></span>'
                  f' &#32; <span>score: {c["score"]}</span>')
        ET.SubElement(e, q("content"), type="html").text = f"<!-- SC_OFF -->{media}{body}{footer}<!-- SC_ON -->"
        ET.SubElement(e, q("id")).text = c["name"]
        ET.SubElement(e, q("link"), href=full)
        if c["created_iso"]:
            upd = c["created_iso"]
            if isinstance(c["edited"], int) and not isinstance(c["edited"], bool):
                upd = datetime.fromtimestamp(c["edited"], timezone.utc).isoformat()
            ET.SubElement(e, q("updated")).text = upd
            ET.SubElement(e, q("published")).text = c["created_iso"]
        ET.SubElement(e, q("title")).text = c["title"]
    ET.indent(feed)
    return ET.tostring(feed, encoding="unicode", xml_declaration=False).join(
        ['<?xml version="1.0" encoding="UTF-8"?>\n', "\n"])


def scrape(user, limit=20, pages=1, delay=2.0, host="www"):
    """Fetch up to `pages` pages of `limit` upvoted items (newest-upvoted first)."""
    items, after = [], None
    for i in range(pages):
        url = f"{HOSTS[host]}/user/{user}/upvoted/.json?raw_json=1&limit={int(limit)}"
        if after:
            url += f"&after={after}"
        page, after = parse_listing(fetch_json(url))
        items += page
        if not after:
            break
        if i + 1 < pages:
            time.sleep(delay)
    return items


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("user")
    ap.add_argument("--limit", type=int, default=20, help="items per request (default 20; Reddit's own default is 100)")
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--host", choices=list(HOSTS), default="www")
    ap.add_argument("-f", "--format", choices=["rss", "json", "both"])
    ap.add_argument("-o", "--out", help="output basename (default: <user>.upvoted); '-' for stdout")
    ap.add_argument("--file", help="parse this saved listing JSON instead of fetching")
    ap.add_argument("--delay", type=float, default=2.0)
    args = ap.parse_args()
    stdout = args.out == "-"
    fmt = args.format or ("json" if stdout else "both")
    if stdout and fmt == "both":
        ap.error("-o - needs a single format: use -f json or -f rss")
    user = args.user.removeprefix("u/")
    if args.file:
        items, _ = parse_listing(json.load(open(args.file, encoding="utf-8")))
    else:
        items = scrape(user, args.limit, args.pages, args.delay, args.host)
    if stdout:
        if fmt == "json":
            json.dump(items, sys.stdout, indent=2, ensure_ascii=False)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(to_atom(items, user))
        return
    base = args.out or f"{user}.upvoted"
    if fmt in ("json", "both"):
        with open(f"{base}.json", "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2, ensure_ascii=False)
    if fmt in ("rss", "both"):
        with open(f"{base}.rss", "w", encoding="utf-8") as f:
            f.write(to_atom(items, user))


if __name__ == "__main__":
    main()
