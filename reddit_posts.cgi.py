#!/usr/bin/env python3
"""CGI wrapper for reddit_posts.py (Apache mod_cgi / nginx + fcgiwrap).
URL: /cgi-bin/reddit_posts.cgi.py?sub=redditdev&format=rss   (or .../reddit_posts.cgi.py/redditdev.rss, /r/redditdev/new.rss)
Always fetches the /new listing; any sort= parameter is ignored.
Must be executable (chmod 755) and sit next to reddit_web.py, reddit_comments.py, reddit_posts.py."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import reddit_web

status, headers, body = reddit_web.handle("posts", os.environ.get("QUERY_STRING", ""),
                                          os.environ.get("PATH_INFO", ""), force_sort="new")  # always /new
out = sys.stdout.buffer
out.write(f"Status: {status}\r\n".encode())
for k, v in headers:
    out.write(f"{k}: {v}\r\n".encode())
out.write(b"\r\n" + body)
