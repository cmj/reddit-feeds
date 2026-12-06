"""Shared web layer for the CGI and WSGI wrappers (comments + posts).

Query string (or PATH_INFO like /redditdev.json or /redditdev.rss):
    sub=<name>            required, [A-Za-z0-9_]{2,21} (multis like a+b allowed)
    format=json|rss       default json
    pages=1..MAX_PAGES    default 1
    host=old|www          default old (env REDDIT_HOST)
    sort=, t=             posts only
Upvoted (private) feed: kind 'upvoted', ?user=NAME&token=SECRET[&limit=20&pages=1&host=www], token from
.env-reddit-upvoted (TOKEN=) or $REDDIT_UPVOTED_TOKEN; refused if no token is configured.
Environment overrides: REDDIT_CACHE_TTL (sec, default 60), REDDIT_MAX_PAGES (default 3),
REDDIT_CACHE_DIR (default <tmp>/reddit_cache), REDDIT_ALLOWED_SUBS (comma list; empty = any)
"""
import hashlib
import json
import os
import re
import tempfile
import time
from urllib.parse import parse_qs

import hmac

import reddit_comments
import reddit_posts
import reddit_upvoted

TTL = int(os.environ.get("REDDIT_CACHE_TTL", "60"))
MAX_PAGES = int(os.environ.get("REDDIT_MAX_PAGES", "3"))
CACHE_DIR = os.environ.get("REDDIT_CACHE_DIR") or os.path.join(tempfile.gettempdir(), "reddit_cache")
ALLOWED = {s.strip().lower() for s in os.environ.get("REDDIT_ALLOWED_SUBS", "").split(",") if s.strip()}
SUB_RE = re.compile(r"^[A-Za-z0-9_]{2,21}(\+[A-Za-z0-9_]{2,21})*$")
TYPES = {"json": "application/json; charset=utf-8", "rss": "application/atom+xml; charset=utf-8"}


class HttpError(Exception):
    def __init__(self, status, msg):
        self.status, self.msg = status, msg


def _build(kind, sub, fmt, pages, sort, t, host):
    if kind == "comments":
        data = reddit_comments.scrape(sub, pages, host=host)
        return json.dumps(data, indent=2, ensure_ascii=False) if fmt == "json" \
            else reddit_comments.to_atom(data, sub)
    data = reddit_posts.scrape(sub, pages, sort=sort, t=t, host=host)
    return json.dumps(data, indent=2, ensure_ascii=False) if fmt == "json" \
        else reddit_posts.to_atom(data, sub, sort)


def _cached(key, build):
    path = os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest())
    try:
        if TTL > 0 and time.time() - os.path.getmtime(path) < TTL:
            with open(path, encoding="utf-8") as f:
                return f.read()
    except OSError:
        pass
    body = build()
    try:
        os.makedirs(CACHE_DIR, mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except OSError:
        pass
    return body


def _upvoted(q, path_info):
    """Private feed: needs TOKEN (or $REDDIT_UPVOTED_TOKEN) configured and passed as ?token=."""
    want = os.environ.get("REDDIT_UPVOTED_TOKEN") or reddit_upvoted.read_env_file().get("TOKEN", "")
    if not want:
        raise HttpError(403, "upvoted feed disabled: set TOKEN=<secret> in .env-reddit-upvoted "
                             "(it exposes a private list, so a token is mandatory)")
    if not hmac.compare_digest(q.get("token", "").encode(), want.encode()):
        raise HttpError(403, "bad or missing token")
    fmt = q.get("format", "json").lower()
    user = q.get("user", "")
    m = re.match(r"^/?(?:u(?:ser)?/)?([^/.]+)(?:\.(json|rss|xml|atom))?/?$", path_info or "")
    if m:
        user = user or m.group(1)
        if m.group(2) and "format" not in q:
            fmt = "rss" if m.group(2) in ("rss", "xml", "atom") else "json"
    if fmt not in TYPES:
        raise HttpError(400, "format must be json or rss")
    if not reddit_upvoted.USER_RE.match(user):
        raise HttpError(400, "missing or invalid 'user'")
    host = q.get("host", "www")
    if host not in reddit_upvoted.HOSTS:
        raise HttpError(400, "host must be old or www")
    try:
        limit = max(1, min(100, int(q.get("limit", "20"))))
        pages = max(1, min(MAX_PAGES, int(q.get("pages", "1"))))
    except ValueError:
        raise HttpError(400, "limit/pages must be integers")

    def build():
        items = reddit_upvoted.scrape(user, limit, pages, host=host)
        return json.dumps(items, indent=2, ensure_ascii=False) if fmt == "json" else reddit_upvoted.to_atom(items, user)
    try:
        body = _cached(f"upvoted|{user.lower()}|{fmt}|{limit}|{pages}|{host}", build)
    except Exception as e:
        raise HttpError(502, f"upstream error: {type(e).__name__}: {e}")
    return fmt, body


def handle(kind, query_string="", path_info="", force_sort=None):
    """Return (status_line, headers, body_bytes). kind: 'comments' | 'posts' | 'upvoted'."""
    try:
        q = {k: v[0] for k, v in parse_qs(query_string).items()}
        if kind == "upvoted":
            fmt, body = _upvoted(q, path_info)
            return "200 OK", [("Content-Type", TYPES[fmt]), ("Cache-Control", f"private, max-age={TTL}")], body.encode("utf-8")
        fmt = q.get("format", "json").lower()
        sub = q.get("sub", "")
        m = re.match(r"^/?(?:r/)?([^/.]+(?:\+[^/.]+)*)(?:/new)?(?:\.(json|rss|xml|atom))?/?$", path_info or "")
        if m:
            sub = sub or m.group(1)
            if m.group(2) and "format" not in q:
                fmt = "rss" if m.group(2) in ("rss", "xml", "atom") else "json"
        if fmt not in TYPES:
            raise HttpError(400, "format must be json or rss")
        if not SUB_RE.match(sub):
            raise HttpError(400, "missing or invalid 'sub'")
        if ALLOWED and any(s.lower() not in ALLOWED for s in sub.split("+")):
            raise HttpError(403, "subreddit not allowed")
        try:
            pages = max(1, min(MAX_PAGES, int(q.get("pages", "1"))))
        except ValueError:
            raise HttpError(400, "pages must be an integer")
        host = q.get("host", reddit_posts.DEFAULT_HOST)
        if host not in reddit_posts.HOSTS:
            raise HttpError(400, "host must be old or www")
        sort, t = force_sort or q.get("sort", "new"), q.get("t") or None
        if kind == "posts":
            if sort not in reddit_posts.SORTS:
                raise HttpError(400, "sort must be one of " + ",".join(reddit_posts.SORTS))
            if t not in (None, "hour", "day", "week", "month", "year", "all"):
                raise HttpError(400, "invalid t")
        key = f"{kind}|{sub.lower()}|{fmt}|{pages}|{sort}|{t}|{host}"
        try:
            body = _cached(key, lambda: _build(kind, sub, fmt, pages, sort, t, host))
        except Exception as e:  # network / upstream failure
            raise HttpError(502, f"upstream error: {type(e).__name__}: {e}")
        headers = [("Content-Type", TYPES[fmt]), ("Cache-Control", f"public, max-age={TTL}"),
                   ("Access-Control-Allow-Origin", "*")]
        return "200 OK", headers, body.encode("utf-8")
    except HttpError as e:
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}.get(e.status, "Error")
        return (f"{e.status} {reason}", [("Content-Type", "application/json; charset=utf-8")],
                json.dumps({"error": e.msg}).encode())
