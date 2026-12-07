"""Юнит-тесты безопасного BB-парсера (без запуска сервера)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.utils import bbcode  # noqa: E402


class BBCodeTests(unittest.TestCase):
    def test_html_is_escaped(self):
        result = bbcode("<script>alert('xss')</script>")
        self.assertIn("&lt;script&gt;", result)
        self.assertNotIn("<script>", result)

    def test_simple_tags(self):
        self.assertEqual(bbcode("[b]bold[/b]"), "<strong>bold</strong>")
        self.assertEqual(bbcode("[i]italic[/i]"), "<em>italic</em>")
        self.assertIn('class="bb-underline"', bbcode("[u]under[/u]"))
        self.assertEqual(bbcode("[s]strike[/s]"), "<s>strike</s>")

    def test_quote_and_spoiler(self):
        quote = bbcode("[quote]цитата[/quote]")
        self.assertIn('<blockquote class="bb-quote">', quote)
        self.assertIn("цитата", quote)
        spoiler = bbcode("[spoiler]секрет[/spoiler]")
        self.assertIn('class="bb-spoiler"', spoiler)
        self.assertIn("<summary>", spoiler)

    def test_color_whitelist(self):
        self.assertIn('style="color:#ff0000"', bbcode("[color=#ff0000]red[/color]"))
        self.assertIn('style="color:red"', bbcode("[color=red]red[/color]"))
        bad = bbcode("[color=javascript:alert(1)]x[/color]")
        self.assertNotIn("style=", bad)
        self.assertIn("[color=javascript:alert(1)]", bad)

    def test_post_reference(self):
        result = bbcode(">>15")
        self.assertIn('href="#post-15"', result)
        self.assertIn('data-post-ref="15"', result)

    def test_autolink(self):
        result = bbcode("смотри https://example.com/page?a=1&b=2 тут")
        self.assertIn('class="bb-link"', result)
        self.assertIn('href="https://example.com/page?a=1&amp;b=2"', result)
        self.assertIn("nofollow", result)

    def test_autolink_cannot_break_attribute(self):
        result = bbcode('https://example.com/"><script>alert(1)</script>')
        self.assertNotIn("<script>", result)
        self.assertIn("&lt;script&gt;", result)
        self.assertIn("&quot;", result)

    def test_newlines(self):
        self.assertIn("<br>", bbcode("первая\nвторая"))

    def test_empty(self):
        self.assertEqual(bbcode(""), "")
        self.assertEqual(bbcode(None), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
