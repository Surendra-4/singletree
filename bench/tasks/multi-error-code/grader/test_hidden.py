import unittest

import errors
import handlers


class ErrorsTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(
            errors.ERROR_NAMES,
            {
                "E100": "invalid_request",
                "E101": "unauthorized",
                "E120": "rate_limited",
                "E103": "not_found",
                "E1020": "upstream_timeout",
                "E1021": "upstream_refused",
            },
        )
        self.assertEqual(errors.name_of("E120"), "rate_limited")
        self.assertEqual(errors.name_of("E102"), "unknown")
        self.assertEqual(errors.name_of("E1020"), "upstream_timeout")
        self.assertEqual(errors.name_of("E1021"), "upstream_refused")

    def test_retryable(self):
        retryable = [code for code in sorted(errors.ERROR_NAMES) if errors.is_retryable(code)]
        self.assertEqual(retryable, ["E1020", "E120"])
        self.assertFalse(errors.is_retryable("E102"))


class HandlersTest(unittest.TestCase):
    def test_action(self):
        actions = {
            "E100": "give_up",
            "E101": "sign_in",
            "E102": "give_up",
            "E103": "give_up",
            "E120": "wait_and_retry",
            "E1020": "switch_upstream",
            "E1021": "switch_upstream",
            "E1200": "give_up",
            "E1201": "give_up",
        }
        for code, action in actions.items():
            with self.subTest(code=code):
                self.assertEqual(handlers.action_for(code), action)

    def test_retry_delay(self):
        self.assertEqual(handlers.retry_delay("E120", 1), 30)
        self.assertEqual(handlers.retry_delay("E120", 3), 90)
        self.assertEqual(handlers.retry_delay("E102", 3), 0)
        self.assertEqual(handlers.retry_delay("E1020", 3), 6)
        self.assertEqual(handlers.retry_delay("E1021", 3), 0)

    def test_user_message(self):
        self.assertEqual(
            handlers.user_message("E120"), "Too many requests. Please wait a moment."
        )
        self.assertEqual(handlers.user_message("E102"), "Something went wrong.")
        self.assertEqual(
            handlers.user_message("E1020"), "The service is slow to answer. Trying again."
        )
