#!/usr/bin/env python3
"""Refresh the profile README from the blog feed.

Python 3.11+, standard library only. Fetch and validate everything before writing;
an upstream failure leaves the last good profile untouched.
"""

from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import html
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


class GuardedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise RuntimeError("Refusing a non-HTTPS feed redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


HTTP = urllib.request.build_opener(GuardedRedirects())


def request(url):
    headers = {"User-Agent": "DejavuMoe-profile/1.0", "Accept": "application/rss+xml, application/atom+xml, text/xml"}
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=headers)
            with HTTP.open(req, timeout=40) as response:
                content = response.read(8_000_001)
                if len(content) > 8_000_000:
                    raise ValueError("Response exceeds the 8 MB safety limit")
                return content
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status not in (429, 500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f"Upstream HTTP {status} from {urllib.parse.urlsplit(url).hostname}") from None
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise RuntimeError(f"Upstream unavailable: {urllib.parse.urlsplit(url).hostname}") from None
        time.sleep(2 ** attempt)
    raise RuntimeError("Unreachable retry state")


def parse_date(value):
    if not value:
        return ""
    try:
        date = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            date = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return ""
    return date.date().isoformat()


def safe_post_url(value, blog_url):
    url = urllib.parse.urlsplit(value.strip())
    blog = urllib.parse.urlsplit(blog_url)
    if url.scheme != "https" or url.netloc != blog.netloc or not url.path.startswith("/posts/"):
        return None
    if url.username or url.password:
        return None
    # Encode markdown delimiters while retaining a usable URL.
    path = urllib.parse.quote(url.path, safe="/%:@-._~!$&'*+,;=")
    query = urllib.parse.quote(url.query, safe="%=&-._~")
    return urllib.parse.urlunsplit((url.scheme, url.netloc, path, query, ""))


def plain_summary(value, limit=160):
    """Feed summaries are HTML in some generators: keep readable text only."""
    value = html.unescape(re.sub(r"<[^>]*>", " ", value or ""))
    value = " ".join(value.replace("\x00", "").split())
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def parse_feed(content, blog_url, limit=8):
    # The configured Hugo feed is UTF-8. Reject other encodings and NULs before
    # scanning declarations, so UTF-16 cannot bypass the entity-expansion guard.
    xml = content.decode("utf-8-sig")
    if "\x00" in xml or "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise ValueError("Feed document type declarations and non-UTF-8 XML are not supported")
    root = ET.fromstring(xml)
    atom = "{http://www.w3.org/2005/Atom}"
    entries = root.findall("./channel/item")
    is_atom = root.tag == f"{atom}feed"
    if is_atom:
        entries = root.findall(f"{atom}entry")
    posts, seen = [], set()
    for entry in entries:
        prefix = atom if is_atom else ""
        title = entry.findtext(f"{prefix}title", "")
        title = " ".join(html.unescape(title).split())
        if is_atom:
            links = entry.findall(f"{atom}link")
            raw_url = next((a.get("href", "") for a in links if a.get("rel", "alternate") == "alternate"), "")
            date = entry.findtext(f"{atom}published") or entry.findtext(f"{atom}updated", "")
            summary = entry.findtext(f"{atom}summary", "")
        else:
            raw_url = entry.findtext("link", "")
            date = entry.findtext("pubDate", "")
            summary = entry.findtext("description", "")
        url = safe_post_url(raw_url, blog_url)
        if not title or not url or url in seen:
            continue
        seen.add(url)
        posts.append({"title": title, "url": url, "date": parse_date(date), "summary": plain_summary(summary)})
    posts.sort(key=lambda p: p["date"], reverse=True)
    if not posts:
        raise ValueError("Feed contains no valid blog posts; previous list retained")
    return posts[:limit]


def markdown_text(value):
    value = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", value)


def replace_region(source, marker, replacement):
    start, end = f"<!-- {marker}:START -->", f"<!-- {marker}:END -->"
    if source.count(start) != 1 or source.count(end) != 1:
        raise ValueError(f"Expected exactly one marker pair: {marker}")
    a, b = source.index(start) + len(start), source.index(end)
    if a > b:
        raise ValueError(f"Reversed markers: {marker}")
    return source[:a] + "\n" + replacement.strip() + "\n" + source[b:]


def render(posts, readme):
    writing = []
    for p in posts:
        line = f'- `{p["date"].replace("-", ".")}` &nbsp; **[{markdown_text(p["title"])}](<{p["url"]}>)**'
        if p.get("summary"):
            line += f'<br><sub>{markdown_text(p["summary"])}</sub>'
        writing.append(line)
    return replace_region(readme, "BLOG-POST-LIST", "\n".join(writing))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    config = json.loads((ROOT / "profile.config.json").read_text(encoding="utf-8"))
    path = ROOT / "README.md"
    posts = parse_feed(request(config["feed_url"]), config["blog_url"], config["post_count"])
    original = path.read_bytes()
    updated = render(posts, original.decode("utf-8")).encode("utf-8")
    if updated == original:
        print("Writing is up to date.")
        return 0
    path.write_bytes(updated)
    print(f"Updated Writing with {len(posts)} posts.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, KeyError, OSError, ET.ParseError) as error:
        print(f"Profile update failed: {error}", file=sys.stderr)
        raise SystemExit(1)
