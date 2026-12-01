import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import ema


class IndicatorTests(unittest.TestCase):
    def test_ema_preserves_input_alignment(self):
        values = [float("nan")] * 5 + [10.0, 11.0, 12.0, 13.0, 14.0]
        result = ema(values, 3)
        self.assertEqual(len(result), len(values))
        self.assertTrue(all(math.isnan(x) for x in result[:7]))
        self.assertAlmostEqual(result[7], 11.0)
        self.assertAlmostEqual(result[8], 11.5)
        self.assertAlmostEqual(result[9], 12.25)

    def test_ema_returns_aligned_nans_when_history_is_short(self):
        result = ema([1.0, 2.0], 3)
        self.assertEqual(len(result), 2)
        self.assertTrue(all(math.isnan(x) for x in result))


if __name__ == "__main__":
    unittest.main()
