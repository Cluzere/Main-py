"""Regression coverage for the upstream Pillow CVE-2026-137940 fix."""
import unittest
from packaging.version import Version
from PIL import Image, ImageMath, __version__


class PillowSecurityRegressionTests(unittest.TestCase):
    def test_installed_pillow_contains_upstream_fix_release_line(self):
        self.assertGreaterEqual(Version(__version__), Version("13.1.0.dev0"))

    def test_int32_min_division_does_not_crash_or_overflow(self):
        numerator = Image.new("I", (1, 1), -(2 ** 31))
        denominator = Image.new("I", (1, 1), -1)
        result = ImageMath.lambda_eval(
            lambda args: args["numerator"] / args["denominator"],
            numerator=numerator,
            denominator=denominator,
        )
        self.assertEqual(result.getpixel((0, 0)), -(2 ** 31))

    def test_int32_min_modulo_does_not_crash(self):
        numerator = Image.new("I", (1, 1), -(2 ** 31))
        denominator = Image.new("I", (1, 1), -1)
        result = ImageMath.lambda_eval(
            lambda args: args["numerator"] % args["denominator"],
            numerator=numerator,
            denominator=denominator,
        )
        self.assertEqual(result.getpixel((0, 0)), 0)


if __name__ == "__main__":
    unittest.main()
