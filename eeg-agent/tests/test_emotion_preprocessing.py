from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from eeg_memory.emotion_preprocessing import prepare_emotion
from eeg_memory.preprocessing import seal_recording


class EmotionPreparationTest(unittest.TestCase):
    def test_native_window_is_reordered_without_rescaling_and_blocks_uV(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            channels = tuple(f"C{i}" for i in range(30))
            profile = SimpleNamespace(channels=channels, sampling_hz=250, samples=2500,
                                      recipe="frozen8271-native10s-v1", manifest_sha256="fixed")
            values = np.arange(30 * 2500).reshape(30, 2500) / 19
            metadata = dict(project="p", recording_ref="r", provenance="synthetic", channels=channels[::-1],
                            sampling_hz=250, reference="dataset-native", source_fingerprint="fixture")
            snapshot = seal_recording(root, values[::-1], unit="source_native_unspecified", **metadata)
            prepared = prepare_emotion(root, snapshot.version, profile, root/"output")
            self.assertEqual(prepared.source_window, (0, 2500))
            np.testing.assert_array_equal(np.load(prepared.path, allow_pickle=False), values.astype(np.float32))
            uv = seal_recording(root, values[::-1], unit="uV", **metadata)
            with self.assertRaisesRegex(ValueError, "native scale"):
                prepare_emotion(root, uv.version, profile, root/"other")
