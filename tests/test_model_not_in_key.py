"""Offline regressions for keeper 403s through HTTP, SDK and Hermes."""
import io
import json
import os
import sys
from unittest.mock import patch
import unittest
import urllib.error

import httpx
import openai

import test_modes
from test_modes import PAYG_KEY, SEAT_KEY
from test_plugin import error_classifier


LINE = ("this key does not include this model. officina-* models run on your seat key "
        "(QUOTUM_SEAT_KEY from https://quotum.org/seat); other models need a project key "
        "created with them at https://quotum.org/payg.")
# apiError(error, false), the keeper's public project-key lane.
BODY = {"error": {"code": "model-not-in-key", "message": "model not in key"}}


class ModelNotInKeyTests(unittest.TestCase):
    setUp = test_modes.ModesTest.setUp
    start = test_modes.ModesTest.start
    payg = test_modes.ModesTest.payg
    sdk_client = test_modes.ModesTest.sdk_client
    json_routes = test_modes.ModesTest.json_routes

    def test_keeper_and_sdk_body_shapes_keep_the_local_message(self):
        self.payg()
        for body in (BODY, BODY["error"], {"error": "model-not-in-key"}):
            with self.subTest(body=body):
                self.assertEqual(self.plugin.payg.error_code(body), "model-not-in-key")
                self.assertEqual(self.plugin.payg.public_error_code(403, body), "model-not-in-key")
                self.assertEqual(self.plugin.payg.error_message(403, body), LINE)

    def test_project_403_survives_streaming_nonstreaming_and_sdk_exception(self):
        self.payg()
        os.environ.pop("QUOTUM_SEAT_KEY")
        for streaming in (False, True):
            for body in (BODY, {"error": {**BODY["error"], "message": PAYG_KEY + SEAT_KEY}}):
                with self.subTest(streaming=streaming, body=body):
                    seen = []
                    closed = []

                    class ErrorStream(httpx.SyncByteStream):
                        def __iter__(self):
                            wire = json.dumps(body).encode()
                            yield wire[:20]
                            yield wire[20:]

                        def close(self):
                            closed.append(True)

                    def handle(request):
                        seen.append(request)
                        return httpx.Response(403, headers={"content-type": "application/json", "x-should-retry": "true"},
                                              stream=ErrorStream())

                    with self.assertRaises(openai.PermissionDeniedError) as caught:
                        self.sdk_client(handle).chat.completions.create(
                            model="officina-qwen4-35b", messages=[], stream=streaming)
                    error = caught.exception
                    self.assertEqual(len(seen), 1)
                    self.assertEqual(len(closed), 1)
                    self.assertEqual(str(seen[0].url), self.plugin.PAYG_BASE + "/chat/completions")
                    self.assertEqual(seen[0].headers["authorization"], "Bearer " + PAYG_KEY)
                    self.assertEqual(json.loads(seen[0].content)["stream"], streaming)
                    self.assertEqual(error.body, {"code": "model-not-in-key", "message": LINE})
                    self.assertEqual(error.response.headers["x-should-retry"], "false")
                    for secret in (PAYG_KEY, SEAT_KEY):
                        self.assertNotIn(secret, str(error))
                    # Hermes passes the SDK's unwrapped body to the profile hook.
                    verdict = self.plugin.classify_error(error, status_code=error.status_code, body=error.body)
                    self.assertEqual(verdict, {
                        "reason": "auth_permanent", "retryable": False,
                        "should_rotate_credential": False, "should_fallback": False,
                        "error_context": {"message": LINE}})
                    with patch.object(sys.modules["providers"], "get_provider_profile",
                                      return_value=self.plugin.quotum, create=True):
                        classified = error_classifier.classify_api_error(
                            error, provider="quotum", model="officina-qwen4-35b")
                    self.assertEqual(classified.error_context["message"], LINE)
                    self.assertFalse(classified.retryable)
                    self.assertFalse(classified.should_rotate_credential)
                    self.assertFalse(classified.should_fallback)

    def test_classifier_accepts_keeper_body_and_code_only(self):
        self.payg()
        for kwargs in ({"body": BODY}, {"error_code": "model-not-in-key"}):
            with self.subTest(kwargs=kwargs):
                verdict = self.plugin.classify_error(status_code=403, **kwargs)
                self.assertEqual(verdict["error_context"]["message"], LINE)
                self.assertFalse(verdict["retryable"])
                self.assertFalse(verdict["should_rotate_credential"])
                self.assertFalse(verdict["should_fallback"])

    def test_usage_and_dashboard_http_errors_keep_the_local_message(self):
        self.payg()
        url = self.plugin.PAYG_BASE + "/meter"
        for fetch in (lambda: self.plugin.quotum.fetch_account_usage().unavailable_reason,
                      lambda: self.api.account()["error"]):
            self.json_routes({url: urllib.error.HTTPError(
                url, 403, "fixture", {}, io.BytesIO(json.dumps(BODY).encode()))})
            self.assertEqual(fetch(), LINE)

    def test_other_403s_stay_generic_and_do_not_echo_untrusted_text(self):
        for body in (None, {}, {"error": {"code": PAYG_KEY, "message": SEAT_KEY}},
                     {"error": {"code": "invite-required", "message": "model-not-in-key"}}):
            with self.subTest(body=body):
                self.assertEqual(self.plugin.payg.public_error_code(403, body), "access-denied")
                self.assertEqual(self.plugin.payg.error_message(403, body),
                                 "payg access denied. check project access or redeem an invite at https://quotum.org/payg.")


if __name__ == "__main__":
    unittest.main()
