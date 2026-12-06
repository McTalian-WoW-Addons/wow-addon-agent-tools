"""Tests for _markers.py."""

from __future__ import annotations

import unittest

import _helpers  # noqa: F401 - puts scripts/ on sys.path
import _markers


class LineMarkerTests(unittest.TestCase):
    def test_round_trip(self):
        text = _markers.render("reviewed", sha="a" * 40, mode="full", since="-")
        self.assertEqual(text, f"<!-- wow-dev:reviewed sha={'a' * 40} mode=full since=- -->")
        self.assertEqual(
            _markers.parse(f"intro\n{text}\nmore", "reviewed"),
            {"sha": "a" * 40, "mode": "full", "since": "-"},
        )

    def test_no_fields(self):
        text = _markers.render("review-pr")
        self.assertEqual(text, "<!-- wow-dev:review-pr -->")
        self.assertEqual(_markers.parse(text, "review-pr"), {})

    def test_first_match_and_absent(self):
        text = _markers.render("verify", n=1) + _markers.render("verify", n=2)
        self.assertEqual(_markers.parse(text, "verify"), {"n": "1"})
        self.assertIsNone(_markers.parse(text, "verify-result"))

    def test_name_is_not_a_prefix_match(self):
        text = _markers.render("review-pr:superseded")
        self.assertIsNone(_markers.parse(text, "review-pr"))

    def test_first_line_is(self):
        self.assertTrue(_markers.first_line_is("<!-- wow-dev:review-pr -->\r\nx", "review-pr"))
        self.assertTrue(
            _markers.first_line_is(
                "<!-- wow-dev:review-pr:in-progress sha=abc -->", "review-pr:in-progress"
            )
        )
        for body in (
            "",
            "x\n<!-- wow-dev:review-pr -->",
            "see <!-- wow-dev:review-pr -->",
            "<!-- wow-dev:review-pr:superseded -->",
        ):
            self.assertFalse(_markers.first_line_is(body, "review-pr"), body)

    def test_unparsable_values_refused(self):
        for value in ("", "a b", "a-->b"):
            with self.assertRaises(ValueError):
                _markers.render("verify", k=value)


class JsonMarkerTests(unittest.TestCase):
    def test_round_trip(self):
        obj = {"schema": 1, "title": "Items: arrow — shown", "list": [1, {"a": None}]}
        text = "head\n" + _markers.render_json("verify-plan", obj) + "\ntail -->"
        self.assertEqual(_markers.parse_json(text, "verify-plan"), obj)
        self.assertEqual(_markers.parse_json(text.replace("\n", "\r\n"), "verify-plan"), obj)

    def test_absent_or_invalid(self):
        self.assertIsNone(_markers.parse_json("nothing", "verify-plan"))
        self.assertIsNone(_markers.parse_json("<!-- wow-dev:verify-plan\n{\n-->", "verify-plan"))
        block = _markers.render_json("verify-plan", {})
        self.assertIsNone(_markers.parse_json(block, "verify"))

    def test_terminator_in_payload_refused(self):
        with self.assertRaises(ValueError):
            _markers.render_json("verify-plan", {"title": "a --> b"})


class JsonLineBreakTests(unittest.TestCase):
    def test_unicode_line_breaks_are_escaped(self):
        obj = {"a\u2028": "b\u2029c\x85d"}
        text = _markers.render_json("verify-plan", obj)
        self.assertEqual(text.splitlines(), text.split("\n"))
        self.assertEqual(_markers.parse_json(text, "verify-plan"), obj)


if __name__ == "__main__":
    unittest.main()
