import unittest

from chains.classify import parse_synonym_groups


class SynonymParseTest(unittest.TestCase):
    def test_filters_invented_and_bad_groups(self):
        raw = '```json\n{"groups": [["Python", "파이썬", "python"], ["Rust", "러스트"], ["혼자"], "x", ["FastAPI", "패스트API"]]}\n```'
        text = "파이썬과 FastAPI로 만드는 웹 서비스"
        self.assertEqual(parse_synonym_groups(raw, text), [["Python", "파이썬"], ["FastAPI", "패스트API"]])

    def test_garbage(self):
        self.assertEqual(parse_synonym_groups("모르겠어요", "아무 글"), [])


if __name__ == "__main__":
    unittest.main()
