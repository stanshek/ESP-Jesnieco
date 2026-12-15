"""Route diagnostics use only synthetic service state and mocked subprocesses."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import public_check
import smoke


class RouteTests(TestCase):
    def test_local_only_by_default(self):
        status = {"Self": {"TailscaleIPs": ["192.0.2.3"]}}
        with patch.object(public_check.subprocess, "check_output", return_value=json.dumps(status)) as call, \
                patch.object(public_check.subprocess, "run") as dns:
            self.assertEqual(list(public_check.addresses("fixture.ts.net")), [("tailnet", "192.0.2.3")])
            call.assert_called_once_with(["tailscale", "status", "--json"])
            dns.assert_not_called()

    def test_capture_preserves_baseline_and_catches_route_changes(self):
        with TemporaryDirectory() as directory, patch.object(smoke, "PRIVATE", Path(directory)), \
                patch.object(smoke.subprocess, "check_output") as get:
            get.return_value = json.dumps({"Web": {"old": {"setting": "initial"}}})
            smoke.capture()
            with self.assertRaises(FileExistsError):
                smoke.capture()
            smoke.verify()
            get.return_value = json.dumps({"Web": {"old": {"setting": "changed"}}})
            with self.assertRaises(AssertionError):
                smoke.verify()

    def test_existing_public_exposure_stops_capture(self):
        with patch.object(smoke.subprocess, "check_output", return_value='{"AllowFunnel":{"old":true}}'):
            with self.assertRaises(ValueError):
                smoke.capture()
