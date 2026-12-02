import unittest
from intervals import merge_intervals


class TestIntervals(unittest.TestCase):
    def test_empty(self) -> None:
        self.assertEqual(merge_intervals([]), [])

    def test_overlapping_sorted(self) -> None:
        self.assertEqual(merge_intervals([(1, 4), (2, 5), (7, 9)]), [(1, 5), (7, 9)])


if __name__ == "__main__":
    unittest.main()
