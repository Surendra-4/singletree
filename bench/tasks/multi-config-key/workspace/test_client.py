import unittest

import client

SETTINGS = {
    "host": "test.local",
    "port": 9000,
    "timeout": 12,
    "connect_timeout": 2,
    "retries": 0,
}


class ClientTest(unittest.TestCase):
    def test_base_url(self):
        self.assertEqual(client.base_url(SETTINGS), "https://test.local:9000/v1")

    def test_deadline(self):
        self.assertEqual(client.deadline(100, SETTINGS), 112)

    def test_summary_from_config_file(self):
        self.assertEqual(client.summary(), "api.example.com: connect 5s, total 30s")


if __name__ == "__main__":
    unittest.main()
