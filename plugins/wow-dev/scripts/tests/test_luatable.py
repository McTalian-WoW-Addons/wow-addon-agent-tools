"""Tests for luatable.py: the SavedVariables table reader and writer."""

from __future__ import annotations

import unittest

import _helpers  # noqa: F401  (puts scripts/ on sys.path)
import luatable as L


class TestLoads(unittest.TestCase):
    def test_nested_tables_and_scalars(self):
        out = L.loads(
            'DB = { ["global"] = { ["rowHeight"] = 31.5, ["maxRows"] = 8, ["on"] = true, '
            '["off"] = false, ["name"] = "x" } }'
        )
        g = out["DB"]["global"]
        self.assertEqual(g["rowHeight"], 31.5)
        self.assertEqual(g["maxRows"], 8)
        self.assertIsInstance(g["maxRows"], int)
        self.assertIs(g["on"], True)
        self.assertIs(g["off"], False)
        self.assertEqual(g["name"], "x")

    def test_array_items_get_integer_keys(self):
        out = L.loads('DB = { "a", "b", "c" }')
        self.assertEqual(out["DB"], {1: "a", 2: "b", 3: "c"})
        self.assertEqual(L.as_list(out["DB"]), ["a", "b", "c"])

    def test_mixed_array_and_named_keys(self):
        out = L.loads('DB = { 10, 20, name = "n", [5] = "five" }')
        self.assertEqual(out["DB"], {1: 10, 2: 20, "name": "n", 5: "five"})

    def test_negative_and_exponent_numbers(self):
        out = L.loads("DB = { -5, -2.5, 1e3, 0x10 }")
        self.assertEqual(L.as_list(out["DB"]), [-5, -2.5, 1000.0, 16])

    def test_string_escapes(self):
        out = L.loads(r'DB = { "a\"b", "line\nbreak", "back\\slash", "\065" }')
        self.assertEqual(L.as_list(out["DB"]), ['a"b', "line\nbreak", "back\\slash", "A"])

    def test_comments_are_ignored(self):
        out = L.loads("-- header\nDB = { -- inline\n [1] = 2, --[[ block ]] [2] = 3 }\n")
        self.assertEqual(out["DB"], {1: 2, 2: 3})

    def test_nil_values_are_dropped(self):
        self.assertEqual(L.loads("DB = { a = nil, b = 1 }")["DB"], {"b": 1})

    def test_several_assignments(self):
        out = L.loads("A = { x = 1 }\nB = { y = 2 }\n")
        self.assertEqual(out, {"A": {"x": 1}, "B": {"y": 2}})

    def test_semicolon_separators(self):
        self.assertEqual(L.loads("DB = { x = 1; y = 2 }")["DB"], {"x": 1, "y": 2})

    def test_bad_input_raises_with_a_position(self):
        with self.assertRaises(L.LuaSyntaxError):
            L.loads("DB = { @ }")
        with self.assertRaises(L.LuaSyntaxError):
            L.loads("DB = { x = ")
        with self.assertRaises(L.LuaSyntaxError):
            L.loads("DB = { x = 1")


class TestDumps(unittest.TestCase):
    def test_round_trip_keeps_structure_and_types(self):
        data = {
            "DB": {
                "global": {"rowHeight": 31.962297439575, "maxRows": 8, "on": True, "name": 'q"\n\\'},
                "list": {1: "a", 2: "b"},
                "mixed": {1: 1, "k": {5: 6.5}},
            }
        }
        self.assertEqual(L.loads(L.dumps(data)), data)

    def test_float_that_is_whole_is_written_as_an_integer(self):
        self.assertIn("[\"n\"] = 25,", L.dumps({"DB": {"n": 25.0}}))

    def test_keys_are_sorted_numbers_first(self):
        text = L.dumps({"DB": {"b": 1, "a": 2, 10: 3, 2: 4}})
        order = [line.strip().split("]")[0] for line in text.splitlines() if "=" in line and "[" in line]
        self.assertEqual(order, ["[2", "[10", '["a"', '["b"'])

    def test_empty_table(self):
        self.assertEqual(L.loads(L.dumps({"DB": {}})), {"DB": {}})

    def test_unwritable_type_raises(self):
        with self.assertRaises(TypeError):
            L.dumps({"DB": {"x": object()}})


class TestAsList(unittest.TestCase):
    def test_non_array_raises(self):
        with self.assertRaises(ValueError):
            L.as_list({1: "a", 3: "c"})


if __name__ == "__main__":
    unittest.main()
