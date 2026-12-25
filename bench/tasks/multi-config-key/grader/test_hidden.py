import json
import os
import tempfile
import unittest

import client
import settings
import worker

EXPECTED_CONFIG = {
    "host": "api.example.com",
    "port": 8443,
    "timeout_s": 30,
    "connect_timeout": 5,
    "retries": 3,
}
OTHER = {"host": "db.internal", "port": 7001, "timeout_s": 45, "connect_timeout": 4, "retries": 2}
QUICK = {"host": "db.internal", "port": 7001, "timeout_s": 5, "connect_timeout": 1, "retries": 0}


class ConfigFileTest(unittest.TestCase):
    def test_config_json_has_the_new_key_and_the_old_values(self):
        with open("config.json", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), EXPECTED_CONFIG)


class SettingsTest(unittest.TestCase):
    def load(self, content):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "other.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(content, handle)
            return settings.load_settings(path)

    def test_default_path_is_the_workspace_config(self):
        self.assertEqual(settings.load_settings(), EXPECTED_CONFIG)

    def test_a_file_with_the_new_key_loads(self):
        self.assertEqual(self.load(OTHER), OTHER)

    def test_the_new_key_is_required(self):
        old_style = dict(OTHER)
        old_style["timeout"] = old_style.pop("timeout_s")
        with self.assertRaises(KeyError):
            self.load(old_style)

    def test_connect_timeout_is_still_required(self):
        without = dict(OTHER)
        del without["connect_timeout"]
        with self.assertRaises(KeyError):
            self.load(without)


class ClientTest(unittest.TestCase):
    def test_with_the_workspace_config(self):
        self.assertEqual(client.base_url(), "https://api.example.com:8443/v1")
        self.assertEqual(client.deadline(100), 130)
        self.assertEqual(client.summary(), "api.example.com: connect 5s, total 30s")

    def test_with_settings_passed_in(self):
        self.assertEqual(client.base_url(OTHER), "https://db.internal:7001/v1")
        self.assertEqual(client.deadline(1000, OTHER), 1045)
        self.assertEqual(client.summary(OTHER), "db.internal: connect 4s, total 45s")


class WorkerTest(unittest.TestCase):
    def test_with_the_workspace_config(self):
        self.assertEqual(worker.poll_interval(), 3)
        self.assertEqual(worker.job_budget(), 140)

    def test_with_settings_passed_in(self):
        self.assertEqual(worker.poll_interval(OTHER), 4)
        self.assertEqual(worker.job_budget(OTHER), 147)
        self.assertEqual(worker.poll_interval(QUICK), 1)
        self.assertEqual(worker.job_budget(QUICK), 6)
