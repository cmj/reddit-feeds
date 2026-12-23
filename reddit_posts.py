#!/usr/bin/env python3
"""
Grab a subreddit's recent posts (old-reddit listing HTML), and convert them to Atom/RSS and/or JSON.
Companion to reddit_comments.py (which scrapes the old-style comments page).

Usage:
    python reddit_posts.py redditdev                                  # writes redditdev.posts.rss + .json
    python reddit_posts.py redditdev --pages 4 --format json
    python reddit_posts.py redditdev --sort top --time week -o - -f json | jq '.[].title'
    python reddit_posts.py redditdev --file redditdev.html          # parse a saved page, no network
    python reddit_posts.py redditdev -o - -f rss > feed.rss

Requires: pip install curl_cffi beautifulsoup4
Requires a valid reddit_session cookie AND curl_cffi (Reddit blocks anything else), scraping old.reddit.com (or www with --host www):
put REDDIT_SESSION=<reddit_session cookie> in a .env-reddit file next to the script (or set $REDDIT_SESSION).
The cookie is only sent to *.reddit.com. Promoted posts are skipped.
Listing pages carry no post body text, so it is fetched with one extra /api/expando request per text post
and cached on disk (refetched only when the post is edited). Use --no-text to skip this.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import escape, unescape
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

BASE = "https://www.reddit.com"
HOSTS = {"old": "https://old.reddit.com", "www": "https://www.reddit.com"}
DEFAULT_HOST = os.environ.get("REDDIT_HOST", "old")   # old | www
IMG_RE = re.compile(r"\.(jpe?g|png|gif|webp|avif)$", re.I)
SORTS = ["hot", "new", "top", "rising", "best", "controversial"]
TEXT_CACHE_DIR = os.path.join(os.environ.get("REDDIT_CACHE_DIR") or
                              os.path.join(tempfile.gettempdir(), "reddit_cache"), "selftext")
TEXT_CACHE_DAYS = 7     # cached post texts older than this are deleted
TEXT_DELAY = 0.5        # seconds between expando requests


def _load_cookie():
    """Cookie header from $REDDIT_COOKIE / $REDDIT_SESSION, else a .env-reddit file
    (next to this script, then in the current dir). Accepted .env-reddit lines:
        REDDIT_SESSION=<value of the reddit_session cookie>
        REDDIT_COOKIE=reddit_session=...; token_v2=...   (full Cookie header)
    A bare line (no NAME=) or 'reddit_session=...' is also accepted."""
    import os
    vals = {k: os.environ[k] for k in ("REDDIT_COOKIE", "REDDIT_SESSION") if os.environ.get(k)}
    if not vals:
        here = os.path.dirname(os.path.realpath(__file__))
        for d in (here, os.getcwd()):
            try:
                lines = open(os.path.join(d, ".env-reddit"), encoding="utf-8").read().splitlines()
            except OSError:
                continue
            for ln in lines:
                ln = ln.strip()
                if not ln or ln.startswith("#"):
                    continue
                if ln.startswith("export "):
                    ln = ln[7:].strip()
                k, sep, v = ln.partition("=")
                v = v.strip().strip("\"'")
                if k.strip() in ("REDDIT_COOKIE", "REDDIT_SESSION"):
                    vals[k.strip()] = v
                elif k.strip() == "reddit_session":
                    vals["REDDIT_COOKIE"] = ln
                elif not sep:
                    vals["REDDIT_SESSION"] = ln
            if vals:
                break
    if vals.get("REDDIT_COOKIE"):
        return vals["REDDIT_COOKIE"].strip()
    if vals.get("REDDIT_SESSION"):
        v = vals["REDDIT_SESSION"].strip()
        return v if v.startswith("reddit_session=") else f"reddit_session={v}"
    return None


def fetch(url, session=None):
    """Reddit needs BOTH a valid reddit_session cookie and curl_cffi's browser TLS fingerprint,
    and we scrape old.reddit.com. Anything else is refused up front with a clear message."""
    try:
        from curl_cffi import requests as cr
    except ImportError:
        raise RuntimeError("curl_cffi is required: pip install curl_cffi")
    cookie = _load_cookie()
    if not cookie:
        raise RuntimeError("no reddit_session cookie: put REDDIT_SESSION=<value> in .env-reddit "
                           "(next to this script) or set $REDDIT_SESSION")
    host = urlparse(url).hostname or ""
    if not (host == "reddit.com" or host.endswith(".reddit.com")):
        raise RuntimeError(f"refusing to send the Reddit cookie to {host!r}")
    # Only the Cookie header: impersonate= supplies Chrome's own UA/Accept headers, and overriding
    # them with a different UA than the TLS fingerprint is what gets a 403.
    r = (session or cr).get(url, headers={"Cookie": cookie}, impersonate="chrome120", timeout=30)
    if r.status_code >= 400:
        body = " ".join((r.text or "")[:300].split())
        raise RuntimeError(f"HTTP {r.status_code} from {url} (cookie may be expired); "
                           f"response starts: {body!r}")
    return r.text


def _int(s, default=0):
    m = re.search(r"-?\d+", (s or "").replace(",", ""))
    return int(m.group()) if m else default


def parse_posts(html):
    """Return (posts, next_url) from an old-reddit listing page (/r/<sub>/new/ etc.)."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for t in soup.select("div.thing.link"):
        if t.get("data-promoted") == "true":
            continue
        fullname = t.get("data-fullname", "")                 # t3_xxxx
        permalink = t.get("data-permalink", "")
        tag = t.select_one("p.tagline")
        time_el = tag.select_one("time:not(.edited-timestamp)") if tag else None
        dt = None
        if time_el and time_el.get("datetime"):
            dt = datetime.fromisoformat(time_el["datetime"]).astimezone(timezone.utc)
        elif t.get("data-timestamp"):
            dt = datetime.fromtimestamp(_int(t["data-timestamp"]) / 1000, timezone.utc)

        # Like Reddit's own JSON: false if never edited, else the edit time as a unix timestamp.
        edited_el = tag.select_one("time.edited-timestamp") if tag else None
        edited = False
        if edited_el:
            edited = True
            try:
                edited = int(datetime.fromisoformat(edited_el["datetime"]).timestamp())
            except (KeyError, ValueError):
                pass

        title_el = t.select_one("p.title a.title")
        flair_el = t.select_one("p.title .linkflairlabel")
        author_flair = tag.select_one("span.flair") if tag else None
        is_self = "self" in t.get("class", [])
        # link/image posts can have body text too; old reddit marks their expand button "selftext"
        has_text = is_self or t.select_one(".expando-button.selftext") is not None
        href = t.get("data-url", "")
        if href.startswith("/"):
            href = BASE + href
        url = BASE + permalink if is_self or not href else href
        thumb_el = t.select_one("a.thumbnail img")
        thumb = thumb_el.get("src", "") if thumb_el else ""
        if thumb.startswith("//"):
            thumb = "https:" + thumb
        is_gallery = t.get("data-is-gallery") == "true"
        image = href if (not is_self and not is_gallery and
                         (urlparse(href).hostname == "i.redd.it" or IMG_RE.search(urlparse(href).path))) else ""
        score = _int(t.get("data-score"))
        crosspost = t.get("data-crosspost-root-subreddit") is not None
        out.append({
            "author": t.get("data-author", ""),
            "author_fullname": t.get("data-author-fullname", ""),
            "author_flair_text": author_flair.get("title") if author_flair else None,
            "title": title_el.get_text(strip=True) if title_el else "",
            "created_utc": int(dt.timestamp()) if dt else None,
            "created_iso": dt.isoformat() if dt else None,
            "edited": edited,
            "id": fullname.replace("t3_", ""),
            "name": fullname,
            "permalink": permalink,
            "url": url,
            "domain": t.get("data-domain", ""),
            "thumbnail": thumb or None,            # small preview (absent for self/default/nsfw)
            "image": image or None,                # full-size URL when the post links straight to an image
            "is_gallery": is_gallery,
            "is_self": is_self,
            "has_text": has_text,
            "selftext": "",                         # plain text, filled in by add_selftext()
            "selftext_html": None,
            "is_crosspost": crosspost,
            "crosspost_parent": t.get("data-target-root-fullname") if crosspost else None,
            "link_flair_text": flair_el.get("title") or flair_el.get_text(strip=True) if flair_el else None,
            "stickied": "stickied" in t.get("class", []),
            "over_18": t.get("data-nsfw") == "true",
            "spoiler": t.get("data-spoiler") == "true",
            "score": score,
            "ups": score,
            "num_comments": _int(t.get("data-comments-count")),
            "num_crossposts": _int(t.get("data-num-crossposts")),
            "subreddit": t.get("data-subreddit", ""),
            "subreddit_id": t.get("data-subreddit-fullname", ""),
            "subreddit_name_prefixed": t.get("data-subreddit-prefixed", ""),
            "subreddit_type": t.get("data-subreddit-type", ""),
        })

    nxt = soup.select_one("span.next-button a")
    return out, (nxt["href"] if nxt else None)


def parse_expando(body):
    """Return the post text (<div class="md">...</div>) from an /api/expando response, or "" if none."""
    body = body.strip()
    if body.startswith("&lt;"):          # the response is entity-escaped HTML
        body = unescape(body)
    md = BeautifulSoup(body, "html.parser").select_one("div.md")
    if not md:
        return ""
    for tag, attr in (("a", "href"), ("img", "src")):
        for el in md.find_all(tag):
            if el.get(attr, "").startswith("/"):
                el[attr] = urljoin(BASE, el[attr])
    return str(md).strip()


def _prune_text_cache():
    cutoff = time.time() - TEXT_CACHE_DAYS * 86400
    try:
        for entry in os.scandir(TEXT_CACHE_DIR):
            if entry.stat().st_mtime < cutoff:
                os.remove(entry.path)
    except OSError:
        pass


def add_selftext(posts, delay=TEXT_DELAY):
    """Fill in selftext / selftext_html. A failed request leaves that post without text
    (it is retried next run) and never fails the whole feed."""
    _prune_text_cache()
    session = None
    requested = failures = 0
    for p in posts:
        if not p["has_text"] or not re.fullmatch(r"t3_[a-z0-9]+", p["name"]):
            continue
        path = os.path.join(TEXT_CACHE_DIR, f'{p["name"]}.{int(p["edited"])}.html')
        try:
            with open(path, encoding="utf-8") as f:
                html = f.read()
        except OSError:
            if failures >= 3:            # keep using the cache, stop asking Reddit
                continue
            if requested:
                time.sleep(delay)
            requested += 1
            try:
                if session is None:      # reuse one connection for all the requests
                    from curl_cffi import requests as cr
                    session = cr.Session()
                body = fetch(f'{BASE}/api/expando?link_id={p["name"]}&renderstyle=html', session)
                html = parse_expando(body)
            except Exception as e:
                failures = 3 if "HTTP 429" in str(e) else failures + 1
                print(f'no text for {p["name"]}: {e}', file=sys.stderr)
                continue
            try:
                os.makedirs(TEXT_CACHE_DIR, mode=0o700, exist_ok=True)
                tmp = f"{path}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(html)
                os.replace(tmp, path)
            except OSError:
                pass
        if html:
            p["selftext_html"] = html
            p["selftext"] = BeautifulSoup(html, "html.parser").get_text().strip()


ATOM = "http://www.w3.org/2005/Atom"


def _media_html(c):
    """<img> for the post: full image if it links straight to one, else the thumbnail."""
    src = c.get("image") or c.get("thumbnail")
    if not src:
        return ""
    label = f'[gallery: {escape(c["title"])}]' if c.get("is_gallery") else ""
    return (f'<p><a href="{escape(c["url"])}"><img src="{escape(src)}" alt="{escape(c["title"])}"'
            f' style="max-width:100%"/></a></p>{label}')


def to_atom(posts, subreddit, sort="new", description=""):
    ET.register_namespace("", ATOM)
    q = lambda n: f"{{{ATOM}}}{n}"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    feed = ET.Element(q("feed"))
    ET.SubElement(feed, q("category"), term=subreddit, label=f"r/{subreddit}")
    ET.SubElement(feed, q("updated")).text = now
    ET.SubElement(feed, q("icon")).text = "https://www.redditstatic.com/icon.png/"
    ET.SubElement(feed, q("id")).text = f"/r/{subreddit}/{sort}.rss"
    ET.SubElement(feed, q("link"), rel="self", href=f"{BASE}/r/{subreddit}/{sort}.rss",
                  type="application/atom+xml")
    ET.SubElement(feed, q("link"), rel="alternate", href=f"{BASE}/r/{subreddit}/{sort}/", type="text/html")
    if description:
        ET.SubElement(feed, q("subtitle")).text = description
    ET.SubElement(feed, q("title")).text = f"r/{subreddit}"

    for c in posts:
        e = ET.SubElement(feed, q("entry"))
        a = ET.SubElement(e, q("author"))
        ET.SubElement(a, q("name")).text = f"/u/{c['author']}"
        ET.SubElement(a, q("uri")).text = f"{BASE}/user/{c['author']}"
        ET.SubElement(e, q("category"), term=subreddit, label=f"r/{subreddit}")
        full = BASE + c["permalink"]
        footer = (f' &#32; submitted by &#32; <a href="{BASE}/user/{c["author"]}"> /u/{c["author"]} </a>'
                  f' <br/> <span><a href="{c["url"]}">[link]</a></span> &#32;'
                  f' <span><a href="{full}">[{c["num_comments"]} comments]</a></span>'
                  f' &#32; <span>score: {c["score"]}</span>')
        ET.SubElement(e, q("content"), type="html").text = (
            f'{_media_html(c)}<!-- SC_OFF -->{c.get("selftext_html") or ""}<!-- SC_ON -->{footer}')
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


def scrape(sub, pages=1, delay=2.0, sort="new", t=None, host=None, text=True):
    """Fetch up to `pages` pages of /r/<sub>/<sort>/ and return the parsed posts
    (with their body text unless text=False)."""
    url = f"{HOSTS[host or DEFAULT_HOST]}/r/{sub}/{sort}/"
    if t and sort in ("top", "controversial"):
        url += f"?t={t}"
    posts = []
    for i in range(pages):
        page, nxt = parse_posts(fetch(url))
        posts += page
        if not nxt:
            break
        url = nxt
        if i + 1 < pages:
            time.sleep(delay)
    if text:
        add_selftext(posts)
    return posts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("subreddit")
    ap.add_argument("--sort", choices=SORTS, default="new", help="default: new")
    ap.add_argument("--time", choices=["hour", "day", "week", "month", "year", "all"],
                    help="time window for --sort top/controversial")
    ap.add_argument("--pages", type=int, default=1, help="pages to fetch (default 1)")
    ap.add_argument("-f", "--format", choices=["rss", "json", "both"],
                    help="default: both for files, json for stdout ('both' not allowed with -o -)")
    ap.add_argument("-o", "--out", help="output basename (default: <subreddit>.posts); use '-' for stdout")
    ap.add_argument("--file", help="parse this saved HTML file instead of fetching")
    ap.add_argument("--host", choices=list(HOSTS), default=DEFAULT_HOST,
                    help="fetch from old.reddit.com or www.reddit.com (default: old; env REDDIT_HOST)")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between page requests")
    ap.add_argument("--no-text", action="store_true", help="don't fetch post body text (fewer requests)")
    args = ap.parse_args()

    stdout = args.out == "-"
    fmt = args.format or ("json" if stdout else "both")
    if stdout and fmt == "both":
        ap.error("-o - needs a single format: use -f json or -f rss")

    sub = args.subreddit.removeprefix("r/")
    if args.file:
        posts, _ = parse_posts(open(args.file, encoding="utf-8").read())
    else:
        posts = scrape(sub, args.pages, args.delay, args.sort, args.time, args.host, text=not args.no_text)

    if stdout:
        if fmt == "json":
            json.dump(posts, sys.stdout, indent=2, ensure_ascii=False)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(to_atom(posts, sub, args.sort))
        return

    base = args.out or f"{sub}.posts"
    if fmt in ("json", "both"):
        with open(f"{base}.json", "w", encoding="utf-8") as f:
            json.dump(posts, f, indent=2, ensure_ascii=False)
    if fmt in ("rss", "both"):
        with open(f"{base}.rss", "w", encoding="utf-8") as f:
            f.write(to_atom(posts, sub, args.sort))


if __name__ == "__main__":
    main()
