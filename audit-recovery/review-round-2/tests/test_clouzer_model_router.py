import unittest

from clouzer_model_router import build_model_candidates, is_model_unavailable_error


class ModelRouterTests(unittest.TestCase):
    def test_primary_then_fallback(self):
        self.assertEqual(
            build_model_candidates(" gpt-6.1-sol ", "gpt-6.3-astra"),
            ("gpt-6.1-sol", "gpt-6.3-astra"),
        )

    def test_empty_fallback_and_duplicate(self):
        self.assertEqual(build_model_candidates("gpt-6.1-sol", ""), ("gpt-6.1-sol",))
        self.assertEqual(
            build_model_candidates("gpt-6.1-sol", "gpt-6.1-sol"),
            ("gpt-6.1-sol",),
        )

    def test_model_not_found_404_is_failover_eligible(self):
        error = RuntimeError(
            'Responses HTTP 404: {"error":{"message":"Model \\"gpt-6.3-astra\\" is not supported by any configured account in this group","type":"model_not_found"}}'
        )
        self.assertTrue(is_model_unavailable_error(error))

    def test_model_access_403_is_failover_eligible(self):
        self.assertTrue(is_model_unavailable_error(
            RuntimeError('Responses HTTP 403: {"error":{"message":"model access denied"}}')
        ))

    def test_generic_403_does_not_trigger_failover(self):
        self.assertFalse(is_model_unavailable_error(
            RuntimeError("Responses HTTP 403: account billing is suspended")
        ))

    def test_transient_503_does_not_trigger_model_failover(self):
        self.assertFalse(is_model_unavailable_error(
            RuntimeError("Responses HTTP 503: upstream unavailable")
        ))


if __name__ == "__main__":
    unittest.main()
