"""Lecture prudente des réponses JSON."""

import unittest

from quai.payload import as_dict, dict_list


class PayloadTest(unittest.TestCase):
    def test_as_dict(self):
        self.assertEqual(as_dict({"a": 1}), {"a": 1})
        for node in (None, [], "x", 3):
            self.assertEqual(as_dict(node), {})

    def test_dict_list(self):
        self.assertEqual(dict_list([{"a": 1}, "x", None, {"b": 2}]), [{"a": 1}, {"b": 2}])
        for node in (None, {"a": 1}, "x"):
            self.assertEqual(dict_list(node), [])


if __name__ == "__main__":
    unittest.main()
