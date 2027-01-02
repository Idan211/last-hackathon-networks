"""Unit and integration tests for the resilient Overseer HTTP client."""

import threading
import unittest
from depot.overseer import (
    OverseerClient,
    OverseerError,
    parse_retry_after,
    replace_petition_labels,
)
from tests.mock_overseer import MockOverseerServer


class TestOverseerClient(unittest.TestCase):
    """Verify Overseer health checks, label replacement, retries, and timeouts."""

    def setUp(self) -> None:
        # Port 0 lets the OS assign a free ephemeral port for isolated testing.
        self.server = MockOverseerServer(host="127.0.0.1", port=0, delay_sec=0.0, quiet=True)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.client = OverseerClient(
            base_url=self.server.base_url,
            request_timeout_sec=1.0,
            max_retries=2,
            base_backoff_sec=0.02,
        )

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2.0)

    def test_health_check_online_and_offline(self) -> None:
        self.assertTrue(self.client.check_health())
        self.server.state.healthy = False
        self.assertFalse(self.client.check_health())

    def test_adjudicate_success_and_replaces_names(self) -> None:
        result = self.client.adjudicate(
            "Ada",
            "I repaired the core router in Sector 7 during the storm.",
            "Boris",
            "Give me food.",
        )
        self.assertEqual(result.winner, 0)
        self.assertEqual(result.errors_survived, 0)
        self.assertIn("Ada", result.rationale)
        self.assertIn("Boris", result.rationale)
        self.assertNotIn("petition 0", result.rationale.lower())
        self.assertNotIn("petition 1", result.rationale.lower())

    def test_replace_petition_labels_handles_adversarial_names(self) -> None:
        # Citizen 0 deliberately named "Petition 1" must not be overwritten with Citizen 1's name.
        text = "Petition 0 beat petition 1 decisively."
        replaced = replace_petition_labels(text, "Petition 1", "RealBoris")
        self.assertEqual(replaced, "Petition 1 beat RealBoris decisively.")

    def test_recovers_from_429_rate_limit_and_503(self) -> None:
        self.server.state.enqueue_response(
            429,
            {"error": "Rate limit exceeded"},
            headers={"Retry-After": "0.02"},
        )
        self.server.state.enqueue_response(
            503,
            {"error": "Overseer restarting"},
        )
        result = self.client.adjudicate("Ada", "Fixed relays.", "Boris", "Hungry.")
        self.assertEqual(result.winner, 0)
        self.assertEqual(result.errors_survived, 2)
        self.assertEqual(self.server.state.request_count, 3)

    def test_non_retryable_400_fails_immediately(self) -> None:
        self.server.state.enqueue_response(400, {"error": "Malformed petition"})
        with self.assertRaises(OverseerError):
            self.client.adjudicate("Ada", "Valid text.", "Boris", "Valid text.")
        # Should not retry a 400 client error.
        self.assertEqual(self.server.state.request_count, 1)

    def test_persistent_500_raises_after_retries_exhausted(self) -> None:
        for _ in range(3):
            self.server.state.enqueue_response(500, {"error": "Internal failure"})
        with self.assertRaises(OverseerError):
            self.client.adjudicate("Ada", "Valid text.", "Boris", "Valid text.")
        self.assertEqual(self.server.state.request_count, 3)

    def test_timeout_triggers_retry_and_error(self) -> None:
        self.server.state.delay_sec = 0.25
        fast_timeout_client = OverseerClient(
            base_url=self.server.base_url,
            request_timeout_sec=0.05,
            max_retries=1,
            base_backoff_sec=0.01,
        )
        with self.assertRaises(OverseerError):
            fast_timeout_client.adjudicate("Ada", "Text 0", "Boris", "Text 1")
        self.assertEqual(self.server.state.request_count, 2)

    def test_parse_retry_after_numeric_and_invalid(self) -> None:
        self.assertEqual(parse_retry_after("3"), 3.0)
        self.assertEqual(parse_retry_after("0.5"), 0.5)
        self.assertIsNone(parse_retry_after("not-a-date"))
        self.assertIsNone(parse_retry_after(None))


if __name__ == "__main__":
    unittest.main()