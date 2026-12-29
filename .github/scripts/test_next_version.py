import unittest

from next_version import next_version, parse

LAST = (1, 22, 4)


class NextVersionTests(unittest.TestCase):
    def test_the_biggest_change_decides_the_bump(self):
        cases = [
            (["fix: a", "ci: b"], (1, 22, 5)),
            (["fix: a", "feat(api): b"], (1, 23, 0)),
            (["feat: a", "fix(api)!: b"], (2, 0, 0)),
            (["fix: a\n\nBREAKING CHANGE: ids only"], (2, 0, 0)),
        ]
        for messages, expected in cases:
            with self.subTest(messages=messages):
                self.assertEqual(next_version(LAST, messages, {LAST}), expected)

    def test_mentions_in_the_body_do_not_count(self):
        self.assertEqual(next_version(LAST, ["fix: a\n\n* feat: b\nno BREAKING CHANGE here"], {LAST}), (1, 22, 5))

    def test_feature_after_a_merged_back_hotfix_is_the_next_minor(self):
        self.assertEqual(next_version(LAST, ["fix: hotfix", "feat: a"], {LAST, (1, 22, 5)}), (1, 23, 0))

    def test_patches_taken_by_hotfixes_are_skipped(self):
        self.assertEqual(next_version(LAST, ["fix: a"], {LAST, (1, 22, 5), (1, 22, 6)}), (1, 22, 7))

    def test_nothing_to_release(self):
        with self.assertRaises(ValueError):
            next_version(LAST, [], {LAST})

    def test_override_must_be_new_and_newer(self):
        self.assertEqual(next_version(LAST, ["feat!: a"], {LAST}, (1, 23, 0)), (1, 23, 0))
        for override in [LAST, (1, 21, 9), (1, 23, 0)]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                next_version(LAST, ["fix: a"], {LAST, (1, 23, 0)}, override)

    def test_parse_ignores_candidates_and_other_tags(self):
        self.assertEqual(parse("v1.22.4"), LAST)
        for text in ["v1.23.0-rc.1", "1.19.2a5", "v1.22", "main"]:
            with self.subTest(text=text):
                self.assertIsNone(parse(text))


if __name__ == "__main__":
    unittest.main()
