"""Scanner #325-shaped delivery, using offline responses only."""
import contextlib
import io
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
import bot


class ScoutDeliveryTests(unittest.TestCase):
    rows = [{"source_url": f"https://example.invalid/{i}", "status": "новое"}
            for i in range(12)]

    def send(self, response=None, exception=None):
        stream = io.StringIO()
        with patch.object(bot, "WEBHOOK_URL", "https://example.invalid/private-url"), \
                patch.object(bot, "WEBHOOK_KEY", "private-test-key"), \
                patch.object(bot.requests, "post", return_value=response,
                             side_effect=exception) as post, contextlib.redirect_stdout(stream):
            ok = bot.send_to_sheet(self.rows)
        post.assert_called_once()
        self.assertNotIn("private-", stream.getvalue())
        return ok, stream.getvalue()

    def test_application_refusals_return_only_an_enumerated_code(self):
        for value, expected in [("retry", "retry"), ("unauthorized", "unauthorized"),
                                ("invalid_item", "invalid_item"), (None, "unknown_response"),
                                ("private-test-key", "unknown_response"), ([], "unknown_response")]:
            with self.subTest(expected=expected):
                reply = {"status": "error", "error": value, "extra": "private-server-message"}
                ok, out = self.send(NS(status_code=200, json=lambda: reply))
                self.assertFalse(ok)
                self.assertIn(f"sbor_ai: {expected}.", out)

    def test_http_and_non_json_responses_never_echo_body_or_url(self):
        def malformed():
            raise ValueError("private-body")
        for r in [NS(status_code=503, text="private-response"),
                  NS(status_code=200, text="private-response", json=malformed)]:
            self.assertFalse(self.send(r)[0])
        self.assertFalse(self.send(exception=ConnectionError("private-url"))[0])

    def test_only_exact_receipt_accepts_all_twelve_including_replay(self):
        for added, skipped, expected in [(12, 0, True), (0, 12, True), (4, 8, True),
                                         (11, 0, False), (True, 11, False), (12, 1, False)]:
            with self.subTest(added=added, skipped=skipped):
                reply = {"status": "success", "dobavleno": added, "propuscheno": skipped}
                ok, _ = self.send(NS(status_code=200, json=lambda: reply))
                self.assertIs(ok, expected)


if __name__ == "__main__":
    unittest.main()
