"""Network-free regression tests for the Writing updater."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update_profile as profile

CONFIG = {
    "blog_url": "https://blog.dejavu.moe",
    "feed_url": "https://blog.dejavu.moe/index.xml", "post_count": 8,
}
README = """Handwritten introduction and PGP key stay intact.
<!-- BLOG-POST-LIST:START -->
old posts
<!-- BLOG-POST-LIST:END -->
Handwritten footer.
"""


def rss(items):
    return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()


def item(title="Hello", link="https://blog.dejavu.moe/posts/hello/", date="Thu, 08 Oct 2026 22:25:35 +0800"):
    return f'<item><title>{title}</title><link>{link}</link><pubDate>{date}</pubDate></item>'


class FeedTests(unittest.TestCase):
    def test_rss_dates_titles_and_links(self):
        posts = profile.parse_feed(rss(item("寒露与幻梦 &amp; life")), CONFIG["blog_url"])
        self.assertEqual(posts[0]["date"], "2026-10-08")
        self.assertEqual(posts[0]["title"], "寒露与幻梦 & life")

    def test_atom(self):
        xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom</title>
        <link rel="self" href="https://wrong.example"/><link href="https://blog.dejavu.moe/posts/a/"/>
        <updated>2026-10-08T01:00:00Z</updated></entry></feed>'''
        self.assertEqual(profile.parse_feed(xml, CONFIG["blog_url"])[0]["date"], "2026-10-08")

    def test_deduplicates_and_filters_non_posts(self):
        xml = rss(item() + item() + item(link="https://blog.dejavu.moe/about/") + item(link="https://evil.example/posts/a/"))
        self.assertEqual(len(profile.parse_feed(xml, CONFIG["blog_url"])), 1)

    def test_newest_first_and_limit(self):
        xml = rss(item("old", date="Wed, 07 Oct 2026 22:25:35 +0800") + item("new", link="https://blog.dejavu.moe/posts/new/"))
        self.assertEqual(profile.parse_feed(xml, CONFIG["blog_url"], 1)[0]["title"], "new")

    def test_rejects_empty_feed_and_entities(self):
        for xml in (rss(""), b'<!DOCTYPE rss [<!ENTITY x "oops">]><rss/>'):
            with self.subTest(xml=xml), self.assertRaises(ValueError):
                profile.parse_feed(xml, CONFIG["blog_url"])

    def test_utf16_cannot_bypass_entity_guard(self):
        xml = '<!DOCTYPE rss [<!ENTITY x "injected">]><rss><channel><item><title>&x;</title><link>https://blog.dejavu.moe/posts/a/</link></item></channel></rss>'
        for encoding in ("utf-16", "utf-16-le", "utf-16-be"):
            with self.subTest(encoding=encoding), self.assertRaises(ValueError):
                profile.parse_feed(xml.encode(encoding), CONFIG["blog_url"])

    def test_rejects_unsafe_urls(self):
        for url in ("javascript:alert(1)", "http://blog.dejavu.moe/posts/a/", "https://blog.dejavu.moe.evil/posts/a/", "https://u:p@blog.dejavu.moe/posts/a/"):
            with self.subTest(url=url):
                self.assertIsNone(profile.safe_post_url(url, CONFIG["blog_url"]))

    def test_encodes_link_delimiters(self):
        url = profile.safe_post_url("https://blog.dejavu.moe/posts/a(b)/#x", CONFIG["blog_url"])
        self.assertEqual(url, "https://blog.dejavu.moe/posts/a%28b%29/")

    def test_invalid_date_is_not_invented(self):
        self.assertEqual(profile.parse_date("not a date"), "")

    def test_summary_is_plain_text(self):
        xml = rss('<item><title>T</title><link>https://blog.dejavu.moe/posts/t/</link>'
                  '<description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt; &amp;amp; more</description></item>')
        self.assertEqual(profile.parse_feed(xml, CONFIG["blog_url"])[0]["summary"], "Hello world & more")

    def test_summary_is_capped(self):
        self.assertEqual(len(profile.plain_summary("字" * 500)), 160)
        self.assertTrue(profile.plain_summary("字" * 500).endswith("…"))


class HttpTests(unittest.TestCase):
    def test_insecure_feed_redirect_is_rejected(self):
        req = profile.urllib.request.Request(CONFIG["feed_url"])
        with self.assertRaises(RuntimeError):
            profile.GuardedRedirects().redirect_request(req, None, 302, "redirect", {}, "http://blog.dejavu.moe/index.xml")

    def test_transient_failure_is_retried(self):
        error = urllib.error.HTTPError(CONFIG["feed_url"], 503, "unavailable", {}, None)
        with patch.object(profile.HTTP, "open", side_effect=error) as fetch, patch.object(profile.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                profile.request(CONFIG["feed_url"])
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_permanent_http_failure_is_not_retried(self):
        error = urllib.error.HTTPError(CONFIG["feed_url"], 401, "unauthorized", {}, None)
        with patch.object(profile.HTTP, "open", side_effect=error) as fetch:
            with self.assertRaises(RuntimeError):
                profile.request(CONFIG["feed_url"])
        self.assertEqual(fetch.call_count, 1)


class RenderingTests(unittest.TestCase):
    def test_preserves_handwritten_content_and_is_idempotent(self):
        posts = profile.parse_feed(rss(item()), CONFIG["blog_url"])
        rendered = profile.render(posts, README)
        self.assertEqual(rendered.split("<!-- BLOG-POST-LIST:START -->")[0],
                         README.split("<!-- BLOG-POST-LIST:START -->")[0])
        self.assertEqual(rendered.split("<!-- BLOG-POST-LIST:END -->")[1],
                         README.split("<!-- BLOG-POST-LIST:END -->")[1])
        self.assertEqual(profile.render(posts, rendered), rendered)

    def test_post_summary_is_escaped(self):
        posts = profile.parse_feed(rss(item()), CONFIG["blog_url"])
        posts[0]["summary"] = "[x](javascript:bad) a < b"
        rendered = profile.render(posts, README)
        self.assertIn(r"\[x\]", rendered)
        self.assertIn("a &lt; b", rendered)

    def test_invalid_markers_fail(self):
        for source in ("missing", "<!-- X:END --><!-- X:START -->", "<!-- X:START --><!-- X:START --><!-- X:END -->"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                profile.replace_region(source, "X", "new")

class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(profile, "ROOT", self.root))
        (self.root / "README.md").write_text(README, encoding="utf-8")
        (self.root / "profile.config.json").write_text(json.dumps(CONFIG), encoding="utf-8")

    def test_refresh_only_updates_writing_and_skips_unchanged_output(self):
        with patch.object(profile, "request", return_value=rss(item())) as fetch:
            profile.main([])
        fetch.assert_called_once_with(CONFIG["feed_url"])
        file = self.root / "README.md"
        updated = file.read_text(encoding="utf-8")
        self.assertEqual(updated, README.replace("old posts", '- `2026.10.08` &nbsp; **[Hello](<https://blog.dejavu.moe/posts/hello/>)**'))
        with patch.object(profile, "request", return_value=rss(item())), patch.object(Path, "write_bytes") as write:
            profile.main([])
        write.assert_not_called()

    def test_fetch_or_render_failure_leaves_readme_untouched(self):
        file = self.root / "README.md"
        for source, feed, error in (
            (README, RuntimeError("offline"), RuntimeError),
            (README, rss(""), ValueError),
            ("Missing markers\n", rss(item()), ValueError),
        ):
            with self.subTest(source=source, feed=feed):
                original = source.encode("utf-8")
                file.write_bytes(original)
                with patch.object(profile, "request", side_effect=[feed]), self.assertRaises(error):
                    profile.main([])
                self.assertEqual(file.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
