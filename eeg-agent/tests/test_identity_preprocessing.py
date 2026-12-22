import unittest

from eeg_memory.identity_preprocessing import window_starts


class IdentityPreparationTest(unittest.TestCase):
    def test_selects_original_marker_boundaries(self):
        self.assertEqual(window_starts("mi_left_right_hand", ((0, 900000), (250, 2), (2600, 3)), 5000),
                         (250, 2600))
        self.assertEqual(window_starts("passive_audio", ((0, 0), (500, 0), (4500, 0), (4600, 0)), 5000),
                         (500, 2500))
        with self.assertRaisesRegex(ValueError, "markers"):
            window_starts("passive_audio", (), 8000)
        with self.assertRaisesRegex(ValueError, "distinct"):
            window_starts("mi_left_right_hand", ((0, 1), (1000, 2)), 5000)
