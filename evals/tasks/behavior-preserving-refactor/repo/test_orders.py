import unittest
from orders import total_retail_cents, total_wholesale_cents


class TestOrders(unittest.TestCase):
    def test_retail_basic(self) -> None:
        self.assertEqual(total_retail_cents([{"qty": 2, "price_cents": 1000}], "SAVE10"), 1800)

    def test_wholesale_basic(self) -> None:
        self.assertEqual(total_wholesale_cents([{"qty": 2, "price_cents": 1000}], "SAVE10"), 1440)


if __name__ == "__main__":
    unittest.main()
