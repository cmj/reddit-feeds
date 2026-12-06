#!/usr/bin/env python3
"""
Grab a subreddit's recent comments, and convert them to Atom/RSS and/or JSON.
Reddit removed basic RSS/JSON features (2026-11-17) so we go back to circa 2005 webscraping.

Usage:
    python reddit_comments.py redditdev                                 # writes redditdev.rss + .json
    python reddit_comments.py redditdev --pages 4 --format json
    python reddit_comments.py redditdev --file redditdev.html           # parse a saved page, no network
    python reddit_comments.py redditdev -o - -f json | jq '.[].author'  # JSON to stdout
    python reddit_comments.py redditdev -o - -f rss > feed.rss          # RSS to stdout

Requires: pip install curl_cffi beautifulsoup4
Requires a valid reddit_session cookie AND curl_cffi (Reddit blocks anything else), scraping old.reddit.com (or www with --host www):
put REDDIT_SESSION=<reddit_session cookie> in a .env-reddit file next to the script (or set $REDDIT_SESSION).
The cookie is only sent to *.reddit.com.
"""
import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urlparse

from bs4 import BeautifulSoup

BASE = "https://www.reddit.com"
HOSTS = {"old": "https://old.reddit.com", "www": "https://www.reddit.com"}
DEFAULT_HOST = os.environ.get("REDDIT_HOST", "old")   # old | www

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


def fetch(url):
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
    r = cr.get(url, headers={"Cookie": cookie}, impersonate="chrome120", timeout=30)
    if r.status_code >= 400:
        body = " ".join((r.text or "")[:300].split())
        raise RuntimeError(f"HTTP {r.status_code} from {url} (cookie may be expired); "
                           f"response starts: {body!r}")
    return r.text


def _int(s, default=0):
    m = re.search(r"-?\d+", (s or "").replace(",", ""))
    return int(m.group()) if m else default

def parse_comments(html):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for t in soup.select("div.thing.comment"):
        fullname = t.get("data-fullname", "")          # t1_xxxx
        permalink = t.get("data-permalink", "")
        entry = t.select_one("div.entry")
        tag = entry.select_one("p.tagline") if entry else None
        parent_p = t.select_one("p.parent")

        score_el = tag.select_one("span.score.unvoted") if tag else None
        score = _int(score_el.get("title") if score_el else None,
                     _int(score_el.get_text() if score_el else None))

        time_el = tag.select_one("time:not(.edited-timestamp)") if tag else None
        dt = None
        if time_el and time_el.get("datetime"):
            dt = datetime.fromisoformat(time_el["datetime"]).astimezone(timezone.utc)

        body_el = entry.select_one("div.usertext-body div.md") if entry else None
        body_html = body_el.decode_contents().strip() if body_el else ""
        body = body_el.get_text("\n").strip() if body_el else ""

        link_title = link_url = link_author = ""
        post_id = ""
        if parent_p:
            a = parent_p.select_one("a.title")
            if a:
                link_title, link_url = a.get_text(strip=True), a.get("href", "")
            au = parent_p.select_one("a.author")
            link_author = au.get_text(strip=True) if au else ""
        m = re.search(r"/comments/([a-z0-9]+)/", permalink)
        if m:
            post_id = m.group(1)

        flair_el = tag.select_one("span.flair") if tag else None
        edited_el = tag.select_one("time.edited-timestamp") if tag else None
        # Like Reddit's own JSON: false if never edited, else the edit time as a unix timestamp.
        # (True only if the page flags an edit but gives no parseable time.)
        edited = False
        if edited_el:
            edited = True
            try:
                edited = int(datetime.fromisoformat(edited_el["datetime"]).timestamp())
            except (KeyError, ValueError):
                pass
        author = t.get("data-author", "")

        out.append({
            "author": author,
            "author_fullname": t.get("data-author-fullname", ""),
            "author_flair_text": flair_el.get("title") if flair_el else None,
            "body": body,
            "body_html": body_html,
            "created_utc": int(dt.timestamp()) if dt else None,
            "created_iso": dt.isoformat() if dt else None,
            "distinguished": "moderator" if tag and tag.select_one("a.moderator") else None,
            "edited": edited,
            "id": fullname.replace("t1_", ""),
            "name": fullname,
            "link_id": f"t3_{post_id}" if post_id else None,
            "link_title": link_title,
            "link_url": link_url,
            "link_author": link_author,
            "permalink": permalink,
            "score": score,
            "ups": score,
            "subreddit": t.get("data-subreddit", ""),
            "subreddit_id": t.get("data-subreddit-fullname", ""),
            "subreddit_name_prefixed": t.get("data-subreddit-prefixed", ""),
            "subreddit_type": t.get("data-subreddit-type", ""),
            "is_submitter": bool(author and author == link_author),
        })

    nxt = soup.select_one("span.next-button a")
    return out, (nxt["href"] if nxt else None)

ATOM = "http://www.w3.org/2005/Atom"
MEDIA = "http://search.yahoo.com/mrss/"

def to_atom(comments, subreddit, description=""):
    ET.register_namespace("", ATOM)
    ET.register_namespace("media", MEDIA)
    q = lambda n: f"{{{ATOM}}}{n}"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    feed = ET.Element(q("feed"))
    ET.SubElement(feed, q("category"), term=subreddit, label=f"r/{subreddit}")
    ET.SubElement(feed, q("updated")).text = now
    ET.SubElement(feed, q("icon")).text = "https://www.redditstatic.com/icon.png/"
    ET.SubElement(feed, q("id")).text = f"/r/{subreddit}/comments/.rss"
    ET.SubElement(feed, q("link"), rel="self", href=f"https://www.reddit.com/r/{subreddit}/comments/.rss",
                  type="application/atom+xml")
    ET.SubElement(feed, q("link"), rel="alternate", href=f"https://www.reddit.com/r/{subreddit}/comments/",
                  type="text/html")
    if description:
        ET.SubElement(feed, q("subtitle")).text = description
    ET.SubElement(feed, q("title")).text = f"newest comments : {subreddit}"

    for c in comments:
        e = ET.SubElement(feed, q("entry"))
        a = ET.SubElement(e, q("author"))
        ET.SubElement(a, q("name")).text = f"/u/{c['author']}"
        ET.SubElement(a, q("uri")).text = f"https://www.reddit.com/user/{c['author']}"
        ET.SubElement(e, q("category"), term=subreddit, label=f"r/{subreddit}")
        full = "https://www.reddit.com" + c["permalink"]
        footer = (f' &#32; submitted by &#32; <a href="https://www.reddit.com/user/{c["author"]}"> '
                  f'/u/{c["author"]} </a> <br/> <span><a href="{full}">[link]</a></span> '
                  f'&#32; <span>score: {c["score"]}</span>')
        ET.SubElement(e, q("content"), type="html").text = (
            f'<!-- SC_OFF --><div class="md">{c["body_html"]}</div><!-- SC_ON -->{footer}')
        ET.SubElement(e, q("id")).text = c["name"]
        ET.SubElement(e, q("link"), href=full)
        if c["created_iso"]:
            upd = c["created_iso"]
            if isinstance(c["edited"], int) and not isinstance(c["edited"], bool):
                upd = datetime.fromtimestamp(c["edited"], timezone.utc).isoformat()
            ET.SubElement(e, q("updated")).text = upd
            ET.SubElement(e, q("published")).text = c["created_iso"]
        ET.SubElement(e, q("title")).text = f"/u/{c['author']} on {c['link_title']}"

    ET.indent(feed)
    return ET.tostring(feed, encoding="unicode", xml_declaration=False).join(
        ['<?xml version="1.0" encoding="UTF-8"?>\n', "\n"])

def scrape(sub, pages=1, delay=2.0, host=None):
    """Fetch up to `pages` pages of /r/<sub>/comments/ and return the parsed comments."""
    comments, url = [], f"{HOSTS[host or DEFAULT_HOST]}/r/{sub}/comments/"
    for i in range(pages):
        page, nxt = parse_comments(fetch(url))
        comments += page
        if not nxt:
            break
        url = nxt
        if i + 1 < pages:
            time.sleep(delay)
    return comments

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("subreddit")
    ap.add_argument("--pages", type=int, default=1, help="pages of 25 comments to fetch (default 1)")
    ap.add_argument("-f", "--format", choices=["rss", "json", "both"],
                    help="default: both for files, json for stdout ('both' not allowed with -o -)")
    ap.add_argument("-o", "--out", help="output basename (default: subreddit name); use '-' for stdout")
    ap.add_argument("--file", help="parse this saved HTML file instead of fetching")
    ap.add_argument("--host", choices=list(HOSTS), default=DEFAULT_HOST,
                    help="fetch from old.reddit.com or www.reddit.com (default: old; env REDDIT_HOST)")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between page requests")
    args = ap.parse_args()

    stdout = args.out == "-"
    fmt = args.format or ("json" if stdout else "both")
    if stdout and fmt == "both":
        ap.error("-o - needs a single format: use -f json or -f rss")

    sub = args.subreddit.removeprefix("r/")
    comments = []
    if args.file:
        comments, _ = parse_comments(open(args.file, encoding="utf-8").read())
    else:
        url = f"{HOSTS[args.host]}/r/{sub}/comments/"
        for i in range(args.pages):
            page, nxt = parse_comments(fetch(url))
            comments += page
            #print(f"page {i + 1}: {len(page)} comments", file=sys.stderr)
            if not nxt:
                break
            url = nxt
            time.sleep(args.delay)

    if stdout:
        if fmt == "json":
            json.dump(comments, sys.stdout, indent=2, ensure_ascii=False)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(to_atom(comments, sub))
        #print(f"wrote {len(comments)} comments -> stdout", file=sys.stderr)
        return

    base = args.out or sub
    if fmt in ("json", "both"):
        with open(f"{base}.json", "w", encoding="utf-8") as f:
            json.dump(comments, f, indent=2, ensure_ascii=False)
    if fmt in ("rss", "both"):
        with open(f"{base}.rss", "w", encoding="utf-8") as f:
            f.write(to_atom(comments, sub))
    #print(f"wrote {len(comments)} comments -> {base}", file=sys.stderr)

if __name__ == "__main__":
    main()
