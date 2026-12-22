from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eeg_memory.model_assets import checked_file, sha256_file


class ModelAssetTests(unittest.TestCase):
    def test_frozen_file_detects_changes_and_rejects_external_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            pack = root/"pack"
            pack.mkdir()
            path = pack/"weights"
            path.write_bytes(b"frozen")
            expected = sha256_file(path)
            self.assertEqual(checked_file(pack, "weights", expected), path)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "checksum changed"):
                checked_file(pack, "weights", expected)
            with self.assertRaisesRegex(ValueError, "Invalid path"):
                checked_file(pack, "../outside", expected)
