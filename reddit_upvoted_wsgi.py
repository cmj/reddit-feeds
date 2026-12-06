#!/usr/bin/env python3
"""Standalone WSGI app for reddit_upvoted.py.
    python3 reddit_upvoted_wsgi.py [port]            # built-in wsgiref server, http://127.0.0.1:8000/?user=NAME&token=SECRET
    gunicorn reddit_upvoted_wsgi:application         # or uwsgi/mod_wsgi
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import reddit_web


def application(environ, start_response):
    if environ.get("REQUEST_METHOD", "GET") not in ("GET", "HEAD"):
        start_response("405 Method Not Allowed", [("Allow", "GET, HEAD")])
        return [b""]
    status, headers, body = reddit_web.handle("upvoted", environ.get("QUERY_STRING", ""),
                                              environ.get("PATH_INFO", ""))
    headers.append(("Content-Length", str(len(body))))
    start_response(status, headers)
    return [b"" if environ.get("REQUEST_METHOD") == "HEAD" else body]


if __name__ == "__main__":
    from wsgiref.simple_server import make_server
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"serving on http://127.0.0.1:{port}/?user=NAME&token=SECRET", file=sys.stderr)
    make_server("127.0.0.1", port, application).serve_forever()
