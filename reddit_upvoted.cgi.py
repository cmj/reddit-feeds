#!/usr/bin/env python3
"""CGI wrapper for reddit_upvoted.py (Apache mod_cgi / nginx + fcgiwrap).
URL: /cgi-bin/reddit_upvoted.cgi.py?user=NAME&token=SECRET&format=rss&limit=20
PRIVATE feed: needs TOKEN=<secret> and REDDIT_UPVOTED_SESSION=<cookie> in .env-reddit-upvoted next to this
script; without a TOKEN the endpoint refuses to serve. Also needs reddit_web.py and reddit_upvoted.py."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import reddit_web

status, headers, body = reddit_web.handle("upvoted", os.environ.get("QUERY_STRING", ""),
                                          os.environ.get("PATH_INFO", ""))
out = sys.stdout.buffer
out.write(f"Status: {status}\r\n".encode())
for k, v in headers:
    out.write(f"{k}: {v}\r\n".encode())
out.write(b"\r\n" + body)
