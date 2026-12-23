# reddit-feeds

Small Python scripts that turn Reddit pages into **RSS feeds** (for apps like Feedly or Tiny Tiny RSS) or **JSON**.

| Script | What it makes |
|---|---|
| `reddit_posts.py` | newest posts of a subreddit |
| `reddit_comments.py` | newest comments of a subreddit |
| `reddit_upvoted.py` | the posts you upvoted (private) |

## 1. Install

You need Python 3.9 or newer.

```
pip install -r requirements.txt
```

## 2. Add your Reddit login cookie

Reddit blocks scripts that are not logged in, so the scripts need your `reddit_session` cookie.

1. Log in to reddit.com in your browser.
2. Open the developer tools (F12), then **Application** (Chrome) or **Storage** (Firefox), then **Cookies**, then reddit.com.
3. Copy the value of `reddit_session`.
4. Copy `.env-reddit.example` to `.env-reddit` and paste the value in.

For the upvoted feed, do the same with `.env-reddit-upvoted.example`. This one is a separate file so you can use a different account for each. It must be the cookie of the account whose upvotes you want to see.

**Keep these files secret.** Anyone with your cookie can use your account. They are already in `.gitignore`, so git will not upload them.

## 3. Run

```
python3 reddit_posts.py redditdev          # saves redditdev.posts.rss and redditdev.posts.json
python3 reddit_comments.py redditdev       # saves redditdev.rss and redditdev.json
python3 reddit_upvoted.py YOUR_USERNAME    # saves YOUR_USERNAME.upvoted.rss and .json
```

Handy options (add `--help` to see them all):

- `-f rss` or `-f json` picks one format. `-o -` prints to the screen instead of saving.
- `--pages 3` gets more pages.
- `--limit 50` (upvoted only) sets how many items to get. Default is 20.
- `--host www` uses www.reddit.com instead of old.reddit.com (posts and comments only).

## 4. Put it on a website (optional)

Each script has a web version, so your RSS app can load a link.

- **CGI** (Apache or nginx): `reddit_posts.cgi.py`, `reddit_comments.cgi.py`, `reddit_upvoted.cgi.py`. Put them with all the other `.py` files and your `.env` files in your CGI folder, and make them executable (`chmod 755`). Apache: turn on `mod_cgi`. nginx: use `fcgiwrap`.
- **WSGI**: run `python3 reddit_posts_wsgi.py` (or `_comments_`, `_upvoted_`) to start a small server on port 8000, or point gunicorn at `reddit_posts_wsgi:application`.

Links look like this:

```
/cgi-bin/reddit_posts.cgi.py?sub=redditdev&format=rss
/cgi-bin/reddit_comments.cgi.py?sub=redditdev&format=rss
/cgi-bin/reddit_upvoted.cgi.py?user=YOUR_USERNAME&token=YOUR_TOKEN&format=rss
```

For the upvoted link, set `TOKEN=` (any long random text) in `.env-reddit-upvoted`. Without it the page refuses to work, because your upvotes are private. The web server must be able to read your `.env` files, and nobody should be able to download them. Do not put them in a public folder.

Results are saved for 60 seconds so Reddit is not hit too often.

## Notes

- The scripts read Reddit's web pages, so they can break when Reddit changes its site.
- Be kind to Reddit: do not refresh more than every few minutes.
- The posts feed includes post text. Reddit's list page does not have it, so it takes one extra request per text post. The text is saved and only fetched again if the post is edited, so the first run is the slow one. Use `--no-text` to turn it off on the command line.
