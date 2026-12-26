import importlib.util
import pathlib
import unittest

MODULE_PATH = pathlib.Path(__file__).resolve().parent.parent / "clouzer_clipboard.py"
SPEC = importlib.util.spec_from_file_location("clouzer_clipboard", MODULE_PATH)
clipboard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(clipboard)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class ClipboardStoreTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = clipboard.ClipboardStore(clock=self.clock)

    def test_payload_is_retrievable_until_consumed(self):
        token = self.store.put("all response blocks")
        self.assertEqual(self.store.get(token), "all response blocks")
        self.assertTrue(self.store.consume(token))
        self.assertIsNone(self.store.get(token))
        self.assertFalse(self.store.consume(token))
        self.assertEqual(self.store.stats, (0, 0))

    def test_payload_expires_after_five_minutes(self):
        token = self.store.put("temporary")
        self.clock.now += clipboard.CLIPBOARD_TTL_SECONDS + 1
        self.assertIsNone(self.store.get(token))
        self.assertEqual(self.store.stats, (0, 0))

    def test_entry_count_and_total_storage_are_bounded(self):
        self.store.put("a" * 100)
        self.store.put("b" * 100)
        self.assertLessEqual(self.store.stats[0], clipboard.CLIPBOARD_MAX_ENTRIES)
        self.assertLessEqual(self.store.stats[1], clipboard.CLIPBOARD_MAX_TOTAL_CHARS)

    def test_oversized_payload_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.put("x" * (clipboard.CLIPBOARD_MAX_TEXT_CHARS + 1))


if __name__ == "__main__":
    unittest.main()
