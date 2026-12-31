import unittest


def calculate_average(numbers):
    if not numbers:
        return None
    return sum(numbers) / len(numbers)


class TestCalculateAverage(unittest.TestCase):
    def test_positive_numbers(self):
        self.assertEqual(calculate_average([2, 4, 6]), 4.0)

    def test_empty_list(self):
        self.assertIsNone(calculate_average([]))

    def test_negative_numbers(self):
        self.assertEqual(calculate_average([-2, -4, -6]), -4.0)

    def test_decimal_numbers(self):
        self.assertAlmostEqual(calculate_average([0.1, 0.2]), 0.15)

    def test_single_number(self):
        self.assertEqual(calculate_average([7]), 7.0)

    def test_mixed_numbers(self):
        self.assertEqual(calculate_average([-5, 0, 5]), 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
