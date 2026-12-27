import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aliyun_control.oracle import OracleControl


class CapacityError(Exception):
    status = 500
    message = "Out of host capacity."


class FakeClient:
    def __init__(self):
        self.status = "STOPPED"
        self.actions = []
        self.error = None

    def get_instance(self, instance):
        return SimpleNamespace(data=SimpleNamespace(lifecycle_state=self.status, display_name="example"))

    def instance_action(self, instance, action):
        self.actions.append((instance, action))
        if self.error:
            raise self.error


class OracleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"instance_id": "ocid1.instance.test", "region": "ap-singapore-1"}))
        self.env = patch.dict(os.environ, {"ORACLE_CONTROL_CONFIG": str(self.config)})
        self.env.start()
        self.client = FakeClient()
        self.now = 10000
        self.control = OracleControl(self.root, client_factory=lambda _: self.client, clock=lambda: self.now)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_disabled_never_starts(self):
        self.control.run()
        self.assertEqual([], self.client.actions)

    def test_capacity_retries_after_interval(self):
        self.client.error = CapacityError()
        self.control.enable(True)
        result = self.control.run()
        self.assertTrue(result["enabled"])
        self.assertEqual(1, len(self.client.actions))
        self.control.run()
        self.assertEqual(1, len(self.client.actions))
        self.now += 600
        self.control.run()
        self.assertEqual(2, len(self.client.actions))

    def test_running_stops_and_starting_waits(self):
        self.control.enable(True)
        self.client.status = "STARTING"
        self.assertTrue(self.control.run()["enabled"])
        self.assertEqual([], self.client.actions)
        self.client.status = "RUNNING"
        self.assertFalse(self.control.run()["enabled"])
        self.assertEqual([], self.client.actions)

    def test_unexpected_error_disables(self):
        self.client.error = RuntimeError("private detail")
        self.control.enable(True)
        state = self.control.run()
        self.assertFalse(state["enabled"])
        self.assertNotIn("private detail", state["last_result"])

    def test_manual_start_does_not_enable_retry(self):
        state = self.control.run(manual=True)
        self.assertFalse(state["enabled"])
        self.assertEqual(1, len(self.client.actions))


if __name__ == "__main__":
    unittest.main()
