"""Regression coverage for upstream Pillow CVE-2026-137940 fix. CI pins the merged upstream patch commit until a fixed PyPI release is published."""
import unittest
from PIL import Image, ImageMath, __version__


def version_tuple(value):
    parts = []
    for token in value.split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


class PillowSecurityRegressionTests(unittest.TestCase):
    def test_installed_pillow_is_upstream_fixed_version(self):
        self.assertGreaterEqual(version_tuple(__version__), (13, 1, 0))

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
