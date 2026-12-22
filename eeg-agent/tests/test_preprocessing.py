from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from eeg_memory.preprocessing import channel_order, read_recording, seal_recording


class PreprocessingTests(unittest.TestCase):
    def test_immutable_seal_and_tamper_detection(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            signal = np.arange(24).reshape(2, 12)
            fields = dict(project="p", recording_ref="r", provenance="synthetic", channels=("C3", "C4"),
                          sampling_hz=4, unit="uV", reference="mock", source_fingerprint="seed")
            snap = seal_recording(root, signal, **fields)
            self.assertEqual(seal_recording(root, signal, **fields).version, snap.version)
            restored, data = read_recording(root, snap.version)
            self.assertEqual(restored, snap)
            np.testing.assert_array_equal(data, signal)
            path, = root.glob("*.npy")
            path.write_bytes(b"broken")
            with self.assertRaisesRegex(ValueError, "checksum changed"):
                read_recording(root, snap.version)

    def test_only_explicit_unique_channel_maps(self):
        self.assertEqual(channel_order(("Fz", "T7"), ("T3", "Fz"), {"t7": "t3"}), [1, 0])
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            channel_order(("T3", "T7"), ("T3",), {"t7": "t3"})
        with self.assertRaisesRegex(ValueError, "missing"):
            channel_order(("Fz",), ("T3",))

    def test_same_flat_values_with_different_shapes_seal_independently(self):
        with TemporaryDirectory() as directory:
            fields = dict(project="p", recording_ref="r", provenance="synthetic", sampling_hz=4,
                          unit="uV", reference="mock", source_fingerprint="seed")
            values = np.arange(12)
            a = seal_recording(directory, values.reshape(2, 6), channels=("C3", "C4"), **fields)
            b = seal_recording(directory, values.reshape(3, 4), channels=("C3", "C4", "Cz"), **fields)
            self.assertNotEqual(a.version, b.version)
            self.assertEqual(read_recording(directory, a.version)[1].shape, (2, 6))
            self.assertEqual(read_recording(directory, b.version)[1].shape, (3, 4))
