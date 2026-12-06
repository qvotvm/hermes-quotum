"""quotum_usage reads /v1/meter with the profile's seat key and never returns it."""
import importlib.util
import io
import json
import sys
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

KEY = "seat-key-not-for-the-model"


def load():
    spec = importlib.util.spec_from_file_location("quotum_usage_test", Path(__file__).parents[1] / "usage/__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UsageToolTest(unittest.TestCase):
    def setUp(self):
        self.secrets = {"QUOTUM_SEAT_KEY": KEY}
        scope = types.ModuleType("agent.secret_scope")
        scope.get_secret = self.secrets.get
        patcher = patch.dict(sys.modules, {"agent": types.ModuleType("agent"), "agent.secret_scope": scope})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tool = load()

    def test_quotas_per_model_without_the_key(self):
        seen = []
        def urlopen(request, timeout):
            seen.append(request)
            return io.BytesIO(json.dumps({"seat": 1, "reset": "2026-12-07T00:00:00.000Z", "quotas": {"officina-qwen4-35b": {"limit": 400000, "left": 1}}}).encode())
        with patch("urllib.request.urlopen", urlopen):
            out = self.tool.handler({})
        self.assertEqual(seen[0].full_url, "https://api.quotum.org/v1/meter")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer " + KEY)
        self.assertNotIn(KEY, out)
        self.assertEqual(json.loads(out)["models"]["officina-qwen4-35b"], {"limit": 400000, "used": None, "left": 1})

    def test_used_and_reset_at_are_passed_through_rounded(self):
        body = {"seat": 20, "reset": "2026-12-07T00:00:00.000Z", "reset_at": "2026-12-07T00:00:00.000Z",
                "quotas": {"officina-qwen4-35b": {"limit": 8000000, "used": 390192, "left": 7609808.25}}}
        with patch("urllib.request.urlopen", lambda request, timeout: io.BytesIO(json.dumps(body).encode())):
            out = json.loads(self.tool.handler({}))
        self.assertEqual(out["reset_at"], "2026-12-07T00:00:00.000Z")
        self.assertEqual(out["models"]["officina-qwen4-35b"], {"limit": 8000000, "used": 390192, "left": 7609808})

    def test_errors_never_carry_the_key(self):
        error = urllib.error.HTTPError("u", 401, KEY, {}, io.BytesIO(json.dumps({"error": {"code": "invalid-key"}}).encode()))
        with patch("urllib.request.urlopen", side_effect=error):
            out = self.tool.handler({})
        self.assertNotIn(KEY, out)
        self.assertIn("invalid-key", out)

    def test_missing_key_says_not_to_search_files(self):
        self.secrets.clear()
        self.assertIn("do not search files", self.tool.handler({}))
