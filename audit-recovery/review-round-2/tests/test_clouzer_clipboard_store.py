import os
import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clouzer_clipboard import ClipboardStore, CLIPBOARD_TTL_SECONDS


class ClipboardStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "clipboard.sqlite3")
        self.now = [1000.0]
        self.store = ClipboardStore(clock=lambda: self.now[0], db_path=self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_payload_survives_store_recreation(self):
        token = self.store.put("hasil Resume lengkap")
        restarted_store = ClipboardStore(clock=lambda: self.now[0], db_path=self.db_path)
        self.assertEqual(restarted_store.get(token), "hasil Resume lengkap")

    def test_payload_is_single_use(self):
        token = self.store.put("jawaban")
        self.assertTrue(self.store.consume(token))
        self.assertIsNone(self.store.get(token))
        self.assertFalse(self.store.consume(token))

    def test_payload_expires(self):
        token = self.store.put("jawaban")
        self.now[0] += CLIPBOARD_TTL_SECONDS + 1
        self.assertIsNone(self.store.get(token))
        self.assertEqual(self.store.stats, (0, 0))

    def test_payload_is_bounded(self):
        token = self.store.put("a" * 200_000)
        self.assertEqual(len(self.store.get(token)), 200_000)
        with self.assertRaises(ValueError):
            self.store.put("a" * 200_001)


if __name__ == "__main__":
    unittest.main()
