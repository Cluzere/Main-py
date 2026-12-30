import unittest

from clouzer_channel_access import channel_id_is_allowed, normalize_channel_ids


class ChannelAllowlistTests(unittest.TestCase):
    def test_normalizes_json_string_snowflakes_and_deduplicates(self):
        self.assertEqual(normalize_channel_ids(["1450738430756524162", 1450738430756524162, "42"]), [1450738430756524162, 42])

    def test_rejects_invalid_and_non_positive_values(self):
        self.assertEqual(normalize_channel_ids([None, "", "abc", 0, -1, True, {}, []]), [])

    def test_non_list_root_is_not_treated_as_channel_ids(self):
        self.assertEqual(normalize_channel_ids("1450738430756524162"), [])
        self.assertEqual(normalize_channel_ids({"1450738430756524162": True}), [])

    def test_access_check_accepts_int_or_string_storage(self):
        self.assertTrue(channel_id_is_allowed(1450738430756524162, ["1450738430756524162"]))
        self.assertTrue(channel_id_is_allowed("1450738430756524162", [1450738430756524162]))
        self.assertFalse(channel_id_is_allowed(1450738430756524163, ["1450738430756524162"]))

    def test_thread_parent_id_uses_same_comparison_contract(self):
        parent_channel_id = 1450738430756524162
        self.assertTrue(channel_id_is_allowed(parent_channel_id, [str(parent_channel_id)]))


if __name__ == "__main__":
    unittest.main()
