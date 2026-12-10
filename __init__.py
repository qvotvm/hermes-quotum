"""quotum provider profile for Hermes Agent.

A quotum seat holds a Venice key with a daily dollar cap, paid for by the
QUOTUM trading tax; what the seat leaves unspent at the 20:00 UTC bell buys
QUOTUM and burns it. This profile lets Hermes use that key (a seat key, the
seat's agent key or a day key) as a provider:

- inference goes straight to Venice (https://api.venice.ai/api/v1) with the
  key in QUOTUM_SEAT_KEY. quotum never sees a prompt or a reply;
- the model list is the seat's catalog, private and anonymized models only,
  read from https://quotum.org/api/seat/models (no key sent);
- /usage reads https://quotum.org/api/meter/<h>, where h is the first 16 hex
  characters of the key's sha256, or QUOTUM_METER_HANDLE behind a secrets proxy.
  The key itself never leaves the machine
  except to Venice. The request carries the plugin version in a header.

- with QUOTUM_X_SEARCH=1 only: the list of models that support xAI's live
  web and X search, read from https://api.venice.ai/api/v1/models (no key
  sent), so the search is asked for only on those models (the Grok family).

With QUOTUM_PAYG_KEY set, PAYG takes precedence: inference goes through
https://quotum.org/api/payg/v1 with a project bearer, the public /models
and /status describe intake, and authenticated /meter returns balance
and billing receipts. The PAYG gateway processes prompts and replies.
No telemetry, no wallet code, no self-update.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import json
import logging
import math
import os
import threading
import sys
import time
import urllib.error
import urllib.request
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any
from pathlib import Path

from providers import register_provider
from providers.base import ProviderProfile
from . import model_health, payg

logger = logging.getLogger(__name__)

VERSION = payg.VERSION
PROVIDER_ID = "quotum"
API_KEY_ENV = "QUOTUM_SEAT_KEY"
PAYG_KEY_ENV = payg.KEY_ENV
PAYG_BASE = payg.BASE
X_SEARCH_ENV = "QUOTUM_X_SEARCH"
VENICE_BASE = "https://api.venice.ai/api/v1"
OFFICINA_BASE = "https://api.quotum.org/v1"
SITE = "https://quotum.org"
TIMEOUT = 8.0


# the dashboard is loaded outside this package; share its handle validation state.
_handle_name = "_quotum_meter_handle"
if _handle_name not in sys.modules:
    _handle_spec = importlib.util.spec_from_file_location(_handle_name, Path(__file__).with_name("meter_handle.py"))
    _handle_module = importlib.util.module_from_spec(_handle_spec)
    sys.modules[_handle_name] = _handle_module
    _handle_spec.loader.exec_module(_handle_module)
else:
    _handle_module = sys.modules[_handle_name]
key_hash = _handle_module.key_hash
PROXY_MESSAGE = _handle_module.PROXY_MESSAGE


def meter_handle(key: str) -> str | None:
    return _handle_module.meter_handle(key, payg.secret("QUOTUM_METER_HANDLE", strip=False))


def payg_key() -> str:
    return payg.payg_project_key()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "quotum metadata redirects are disabled", headers, fp)


def _get_json(url: str, timeout: float = TIMEOUT, *, bearer: str | None = None) -> Any:
    request = urllib.request.Request(url, headers={"accept": "application/json", "user-agent": f"hermes-quotum/{VERSION}", "x-quotum-plugin": VERSION})
    if bearer:
        request.add_unredirected_header("authorization", f"Bearer {bearer}")
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout) as response:  # noqa: S310 - fixed https hosts
        return json.load(response)


_X_MODELS: set[str] | None = None


def x_search_on() -> bool:
    return os.environ.get(X_SEARCH_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def x_search_models(timeout: float = TIMEOUT) -> set[str]:
    """Venice's models with supportsXSearch, read once; an empty set (not kept) when the catalog does not answer."""
    global _X_MODELS
    if _X_MODELS is None:
        try:
            rows = _get_json(f"{VENICE_BASE}/models?type=text", timeout=timeout).get("data") or []
        except Exception as exc:
            logger.debug("quotum: venice catalog unavailable")
            return set()
        try:
            _X_MODELS = {r["id"] for r in rows if isinstance(r, dict) and payg.model_id(r.get("id"), payg.credentials())
                         and ((r.get("model_spec") or {}).get("capabilities") or {}).get("supportsXSearch")}
        except (AttributeError, TypeError):
            return set()
    return _X_MODELS


def _without_web_search(content: bytes) -> bytes | None:
    """A chat request asking for Venice's X search, without Hermes' own web_search tool; None to leave it as is.

    With enable_x_search Venice adds xAI's search tool named web_search, and a request that already has one is refused
    (400 "Duplicate tool names: web_search"). The model then searches the web and X through Venice instead.
    """
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, dict) or not (data.get("venice_parameters") or {}).get("enable_x_search") or not data.get("tools"):
        return None
    tools = [t for t in data["tools"] if ((t or {}).get("function") or {}).get("name") != "web_search"]
    if len(tools) == len(data["tools"]):
        return None
    if tools:
        data["tools"] = tools
    else:
        data.pop("tools", None)
        data.pop("tool_choice", None)
    return json.dumps(data).encode()



def _error_headers(headers: Any, *, terminal: bool) -> dict[str, str]:
    """Keep retry controls, never arbitrary upstream diagnostics in SDK logs."""
    from email.utils import format_datetime, parsedate_to_datetime

    if terminal:
        return {"x-should-retry": "false"}
    safe = {}
    if headers.get("x-should-retry") in {"true", "false"}:
        safe["x-should-retry"] = headers["x-should-retry"]
    for name in ("retry-after", "retry-after-ms"):
        value = headers.get(name)
        if value is None:
            continue
        try:
            number = float(value)
            if math.isfinite(number) and number >= 0:
                safe[name] = str(number)
        except ValueError:
            if name == "retry-after":
                try:
                    safe[name] = format_datetime(parsedate_to_datetime(value))
                except (TypeError, ValueError, OverflowError):
                    pass
    return safe


def _stream_requested(request: Any) -> bool:
    try:
        body = json.loads(request.read())
        return isinstance(body, dict) and body.get("stream") is True
    except ValueError:
        return False


def _private_trace(name: str, info: dict) -> None:
    # httpcore invokes the request-local trace before logging its info dict.
    # Started events share kwargs with the actual I/O call; leave them intact.
    # Completed and failed events carry raw headers or exception text.
    if not name.endswith(".started"):
        info.clear()


OUTPUT_BUDGET_CODE = "quotum_reasoning_budget_exhausted"
_PAYG_OUTPUT: dict[str, int] = {}
_MODEL_CONTEXT: dict[str, dict[str, int]] = {}
_CONTEXT_READ: set[str] = set()


def _with_aliases(rows: Any, values: dict[str, int]) -> dict[str, int]:
    # A row with alias_of also answers for its stock id, which stays out of the model list.
    # A listed stock row keeps its own values; aliases of one stock id give it the smallest.
    listed = {r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}
    stock: dict[str, int] = {}
    for r in rows:
        if (isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"] in values
                and isinstance(r.get("alias_of"), str) and r["alias_of"] and r["alias_of"] not in listed):
            stock[r["alias_of"]] = min(values[r["id"]], stock.get(r["alias_of"], values[r["id"]]))
    return {**values, **stock}


def _remember_context_lengths(mode: str, rows: Any) -> None:
    _MODEL_CONTEXT[mode] = _with_aliases(rows, {
        r["id"]: r["context_length"] for r in rows if isinstance(r, dict)
        and isinstance(r.get("id"), str) and type(r.get("context_length")) is int
        and 0 < r["context_length"] <= 2 ** 53 - 1
    }) if isinstance(rows, list) else {}


def _model_context_length(model: str | None) -> int | None:
    return _MODEL_CONTEXT.get(payg.mode(), {}).get(model) if isinstance(model, str) else None


class _OutputBudget:
    """Track answer output across chunks; reasoning alone is not an answer."""
    def __init__(self, request: Any):
        self.has_output = False
        try:
            body = json.loads(request.read())
        except (AttributeError, ValueError):
            body = None
        self.limits = ", ".join(f"{name} {body[name]}" for name in ("max_tokens", "max_completion_tokens")
                                if isinstance(body, dict) and type(body.get(name)) is int and 0 < body[name] <= 2 ** 53 - 1)

    def check(self, body: dict | None) -> dict | None:
        for choice in body.get("choices", []) if body else []:
            if choice.get("index", 0) != 0:
                continue
            message = choice.get("message") or choice.get("delta") or {}
            if any(message.get(name) for name in ("content", "tool_calls", "function_call", "refusal", "audio")):
                self.has_output = True
            if choice.get("finish_reason") == "length" and not self.has_output:
                limit = f" ({self.limits})" if self.limits else ""
                return {"error": {"code": OUTPUT_BUDGET_CODE,
                                  "message": f"reasoning used the whole output budget{limit}; raise max_tokens or pick a non-reasoning model."}}
        return None


def _safe_stream(response: Any, *, sponsored_mode: bool = False, payg_mode: bool, streaming: bool = False, keys: tuple[str, ...] = (), request: Any = None) -> Any:
    """Only the declared chat schema reaches the SDK; failures use local text."""
    import httpx

    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    is_sse = media == "text/event-stream" or streaming
    headers = {"content-type": "text/event-stream" if streaming else "application/json"}

    def error_body() -> dict:
        if sponsored_mode:
            return {"error": payg.sponsored_error(None)}
        message = ("payg response failed. check your project and https://quotum.org/payg." if payg_mode else
                   "quotum response failed. check your request and https://quotum.org/seat.")
        return {"error": {"message": message}}

    redactor = payg.DeltaRedactor(keys)
    budget = _OutputBudget(request)

    def read_body() -> dict | None:
        try:
            try:
                value = json.loads(response.read())
            except (ValueError, UnicodeError):
                value = None
            return payg.chat(value, keys)
        except Exception:
            raise httpx.ReadError("quotum response could not be read") from None

    # The SDK retries exceptions during non-stream body reads. Return a terminal
    # local status instead, before the SDK receives the successful HTTP status.
    if not streaming and (media == "application/json" or not is_sse):
        try:
            body = read_body()
            error = budget.check(body)
            return httpx.Response(400 if error else response.status_code,
                                  headers={**headers, **({"x-should-retry": "false"} if error else {})},
                                  content=json.dumps(error or (body if body is not None else error_body())).encode())
        finally:
            payg.close_quietly(response)

    def encode(body: dict) -> bytes:
        return ("data: " + json.dumps(body) + "\n\n").encode()

    def flush() -> bytes:
        body = redactor.flush()
        return encode(body) if body is not None else b""

    def frame(lines: list[str]) -> bytes:
        data = []
        event = ""
        for line in lines:
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "data":
                data.append(value)
            elif field == "event":
                event = value
        if not data:
            return b""
        text = "\n".join(data)
        if text == "[DONE]":
            return flush() + b"data: [DONE]\n\n"
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if sponsored_mode and isinstance(value, dict) and isinstance(value.get("error"), dict):
            redactor.pending.clear()
            return encode({"error": payg.redact_keys(payg.sponsored_error(None, value), keys)})
        body = payg.chat(value, keys) if event in ("", "message") else None
        if body is None:
            redactor.pending.clear()
            return encode(error_body())
        error = budget.check(body)
        if error is not None:
            redactor.pending.clear()
            return encode(error)
        return encode(redactor.apply(body))

    class SafeStream(httpx.SyncByteStream):
        def __iter__(self):
            try:
                if media == "application/json" or not is_sse:
                    body = read_body()
                    safe = json.dumps(budget.check(body) or (body if body is not None else error_body()))
                    yield ("data: " + safe + "\n\n" if streaming else safe).encode()
                    return
                lines = []
                for line in response.iter_lines():
                    if line:
                        lines.append(line)
                    else:
                        yield frame(lines)
                        lines = []
                if lines:
                    yield frame(lines)
                yield flush()
            except Exception:
                raise httpx.ReadError("quotum response could not be read") from None

        def close(self):
            payg.close_quietly(response)

    return httpx.Response(response.status_code, headers=headers, stream=SafeStream())


def _health_request(request: Any, key: str) -> tuple[Any, dict | None]:
    """Only chat model selection changes; metadata failures leave inference running."""
    import httpx

    if model_health.mode() == "off":
        return request, None
    try:
        content = request.read()
        body = json.loads(content)
        keys = payg.credentials(key)
        model = payg.model_id(body.get("model"), keys) if isinstance(body, dict) else None
        if model is None:
            return request, None
        health = model_health.check(model)
        if health is None:
            return request, None
        decision = {"requested": model, "model": model, "state": health.state, "reason": health.reason}
        if health.state == "healthy":
            return request, decision
        configured = os.environ.get("QUOTUM_HEALTH_FALLBACK", "")
        if model_health.mode() == "route" and configured.strip():
            allowed = {r["id"] for r in catalog()}
            for value in configured.split(","):
                fallback = payg.model_id(value.strip(), keys)
                if fallback is None or fallback == model or fallback not in allowed:
                    continue
                candidate = model_health.check(fallback)
                if candidate is None:
                    return request, None
                if candidate.state != "healthy":
                    continue
                rewritten = model_health.replace_model(content, fallback)
                # X search is tied to the final seat model, including tool filtering below.
                if request.url.host == "api.venice.ai" and x_search_on():
                    data = json.loads(rewritten)
                    params = data.get("venice_parameters")
                    if isinstance(params, dict):
                        enabled = fallback in x_search_models()
                        if bool(params.get("enable_x_search")) != enabled:
                            if enabled:
                                params["enable_x_search"] = True
                            else:
                                params.pop("enable_x_search", None)
                            rewritten = json.dumps(data).encode()
                headers = [(k, v) for k, v in request.headers.items() if k.lower() != "content-length"]
                routed = httpx.Request(request.method, request.url, headers=headers, content=rewritten, extensions=request.extensions)
                decision["model"] = fallback
                logger.info("quotum: model health route %s to %s: %s.", model, fallback, health.reason)
                return routed, decision
        model_health.warn_once(model, health, logger)
        return request, decision
    except Exception:
        logger.debug("quotum: model health unavailable; request continues")
        return request, None


def _health_response(response: Any, decision: dict | None) -> Any:
    if decision is not None:
        response.extensions["quotum_model_health"] = decision
        if decision["requested"] != decision["model"]:
            response.headers["x-quotum-model-from"] = decision["requested"]
            response.headers["x-quotum-model-to"] = decision["model"]
            response.headers["x-quotum-model-reason"] = decision["reason"]
    return response


def _quotum_client(client_kwargs: dict[str, Any]) -> Any:
    """Keep SDK errors informative and terminal, using only the inference key's hash."""
    import httpx
    import openai

    class QuotumTransport(httpx.HTTPTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if payg.mode() != "seat":
                raise ValueError("quotum mode changed; recreate the client or restart Hermes and the gateway")
            if request.url.scheme != "https" or request.url.host != "api.venice.ai" or request.url.port not in (None, 443):
                raise ValueError("quotum inference requires https://api.venice.ai")
            auth = request.headers.get("authorization", "")
            key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if key.startswith("qt_") or (key and key in (payg_key(), payg.sponsored_key())):
                raise ValueError("quotum seat inference refuses a project or tester key")
            decision = None
            if request.method == "POST" and request.url.path.endswith("/chat/completions"):
                content = request.read()
                try:
                    officina = str(json.loads(content).get("model", "")).startswith("officina-")
                except (ValueError, AttributeError):
                    officina = False
                if officina:
                    data = json.loads(content)
                    data.pop("venice_parameters", None)
                    headers = [(k, v) for k, v in request.headers.items() if k.lower() not in ("content-length", "host")]
                    request = httpx.Request(request.method, OFFICINA_BASE + "/chat/completions", headers=headers,
                                            content=json.dumps(data).encode(), extensions=request.extensions)
                else:
                    request, decision = _health_request(request, key)
                content = request.read()
                try:
                    model = json.loads(content).get("model")
                except (ValueError, AttributeError):
                    model = None
                try:
                    if not officina:
                        preflight(key, model, _SESSION.get())
                except Exception:
                    logger.debug("quotum: preflight unavailable; request continues")
                body = _without_web_search(content) if not officina and x_search_on() else None
                if body is not None:
                    headers = [(k, v) for k, v in request.headers.items() if k.lower() != "content-length"]
                    request = httpx.Request(request.method, request.url, headers=headers, content=body, extensions=request.extensions)
            request.extensions["trace"] = _private_trace
            try:
                response = super().handle_request(request)
            except httpx.TimeoutException:
                raise httpx.ConnectTimeout("quotum inference timed out") from None
            except Exception:
                raise httpx.ConnectError("quotum inference transport failed") from None
            if not 200 <= response.status_code < 300:
                status = response.status_code
                headers = _error_headers(response.headers, terminal=status in (401, 402))
                quota_error = None
                if status == 400 and request.url.host == "api.quotum.org":
                    try:
                        officina_body = json.loads(response.read())
                    except ValueError:
                        officina_body = None
                    if payg.error_code(officina_body) == "input-limit":
                        payg.close_quietly(response)
                        return _health_response(httpx.Response(400, headers=headers, json={"error": {
                            "code": "context_length_exceeded",
                            "message": payg.input_limit_message(officina_body, context_length=_model_context_length(model))}},
                            request=request), decision)
                if status == 402 and request.url.host == "api.quotum.org":
                    try:
                        data = json.loads(response.read()).get("error", {})
                        if data.get("code") == "seat-quota-exhausted":
                            quota_error = f"quotum seat quota exhausted for {data.get('bucket', 'unknown')}. resets {data.get('reset') or 'at 20:00Z'}."
                        elif data.get("code") == "paid-officina-starts-next-session":
                            quota_error = f"quotum seat free quota for this model is used up; paid officina is not on for this seat yet. pick another officina-* model or wait for the reset {data.get('reset') or 'at 20:00Z'}."
                    except (ValueError, AttributeError):
                        pass
                payg.close_quietly(response)
                message = quota_error or cap_spent_message(key) if status == 402 else AUTH_MESSAGE if status == 401 else (
                    f"quotum request failed (http {status}). check your request and https://quotum.org/seat."
                )
                kind = "quotum_cap_spent" if status == 402 else "quotum_key_ended" if status == 401 else "quotum_request_failed"
                return _health_response(httpx.Response(status, headers=headers,
                                      json={"error": {"message": message, "type": kind}}, request=request), decision)
            return _health_response(_safe_stream(response, payg_mode=False, streaming=_stream_requested(request), keys=payg.credentials(key), request=request), decision)

    known = set(inspect.signature(openai.OpenAI.__init__).parameters) - {"self", "http_client"}
    kwargs = {k: v for k, v in client_kwargs.items() if k in known}
    kwargs.setdefault("max_retries", 0)
    return openai.OpenAI(http_client=openai.DefaultHttpxClient(transport=QuotumTransport(), trust_env=False, follow_redirects=False), **kwargs)


def _payg_client(client_kwargs: dict[str, Any], *, sponsored: bool = False) -> Any:
    """PAYG always uses its project bearer, unique admission id and no SDK retries."""
    import httpx
    import openai
    import uuid

    key = payg.sponsored_key() if sponsored else payg_key()
    base = payg.SPONSORED_BASE if sponsored else PAYG_BASE

    class PaygTransport(httpx.BaseTransport):
        def __init__(self):
            self.transport = httpx.HTTPTransport(trust_env=False)

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.scheme != "https" or request.url.host != "quotum.org" or request.url.port not in (None, 443) or not request.url.path.startswith("/api/payg/v1/"):
                raise ValueError("quotum payg inference requires https://quotum.org/api/payg/v1")
            expected_mode = "sponsored" if sponsored else "payg"
            current_token = payg.sponsored_key() if sponsored else payg_key()
            if payg.mode() != expected_mode or not current_token:
                raise ValueError("quotum mode changed or key removed; recreate the client or restart Hermes and the gateway")
            if not sponsored and request.url.path.startswith("/api/payg/v1/sponsored"):
                raise ValueError("quotum payg inference refuses the tester path")
            if sponsored:
                if request.url.query or request.url.path != "/api/payg/v1/sponsored/chat/completions":
                    raise ValueError("quotum tester inference requires its chat path without a query")
            auth = request.headers.get("authorization", "")
            actual_key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            # Resolve the active mode's bearer for each request, including SDK clones.
            request.headers["authorization"] = "Bearer " + current_token
            decision = None
            if request.method == "POST" and request.url.path.endswith("/chat/completions"):
                officina = None
                if not sponsored:
                    try:
                        data = json.loads(request.read())
                        seat = payg.secret(API_KEY_ENV)
                        if str(data.get("model", "")).startswith("officina-") and seat:
                            data.pop("venice_parameters", None)
                            officina = (data, seat)
                    except (ValueError, AttributeError):
                        pass
                if officina:
                    # Officina runs on the seat's free quota; the project key never carries it.
                    headers = [(k, v) for k, v in request.headers.items() if k.lower() not in ("content-length", "host", "authorization")]
                    request = httpx.Request(request.method, OFFICINA_BASE + "/chat/completions", headers=headers + [("authorization", "Bearer " + officina[1])],
                                            content=json.dumps(officina[0]).encode(), extensions=request.extensions)
                elif not sponsored:
                    request, decision = _health_request(request, actual_key)
                request.headers.setdefault("idempotency-key", str(uuid.uuid4()))
                # Seat preflight is deliberately skipped: its meter and prices do not apply to PAYG.
            request.extensions["trace"] = _private_trace
            try:
                response = self.transport.handle_request(request)
            except httpx.TimeoutException:
                raise httpx.ConnectTimeout("quotum payg inference timed out") from None
            except Exception:
                raise httpx.ConnectError("quotum payg inference transport failed") from None
            if not 200 <= response.status_code < 300:
                try:
                    body = json.loads(response.read())
                except Exception:
                    body = None
                try:
                    model = json.loads(request.read()).get("model")
                except (ValueError, AttributeError):
                    model = None
                context_length = _model_context_length(model)
                error = (payg.sponsored_error(response.status_code, payg.redact_keys(body, payg.credentials(actual_key, key, current_token)), context_length=context_length) if sponsored else
                         {"code": payg.public_error_code(response.status_code, body), "message": payg.error_message(response.status_code, body, context_length=context_length)})
                headers = _error_headers(response.headers, terminal=True)
                payg.close_quietly(response)
                headers["x-should-retry"] = "false"
                return _health_response(httpx.Response(response.status_code, headers=headers,
                                      json={"error": error}, request=request), decision)
            return _health_response(_safe_stream(response, sponsored_mode=sponsored, payg_mode=True, streaming=_stream_requested(request), keys=payg.credentials(actual_key, key, current_token), request=request), decision)

        def close(self):
            payg.close_quietly(self.transport)

    known = set(inspect.signature(openai.OpenAI.__init__).parameters) - {"self", "http_client"}
    kwargs = {k: v for k, v in client_kwargs.items() if k in known}
    kwargs.update(api_key=key, base_url=base, max_retries=0)
    return openai.OpenAI(http_client=openai.DefaultHttpxClient(transport=PaygTransport(), follow_redirects=False, trust_env=False), **kwargs)


AUTH_MESSAGE = "the quotum key was rotated or ended, or the seat was freed. get the key again at https://quotum.org/seat."
_SESSION: ContextVar[str | None] = ContextVar("quotum_session", default=None)
_CACHE_LOCK = threading.RLock()
_METER_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_CATALOG_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_WARNED: set[str] = set()


def _enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _cache_seconds() -> float:
    try:
        minutes = float(os.environ.get("QUOTUM_PREFLIGHT_MINUTES", "5"))
        return max(1.0, minutes) * 60 if math.isfinite(minutes) else 300.0
    except ValueError:
        return 300.0


def meter(key: str) -> dict[str, Any] | None:
    """Cache successes and failures per meter handle, including across /usage and 402s."""
    if not key:
        return None
    h = meter_handle(key)
    if h is None:
        return None
    with _CACHE_LOCK:
        now = time.monotonic()
        cached = _METER_CACHE.get(h)
        if cached is not None and now - cached[0] < _cache_seconds():
            return cached[1]
        try:
            value = _get_json(f"{SITE}/api/meter/{h}")
            value = payg.seat_meter(value, payg.credentials(key))
        except Exception:
            value = None
        _METER_CACHE[h] = (time.monotonic(), value)
        return value


def catalog(timeout: float = TIMEOUT) -> list[dict[str, Any]]:
    global _CATALOG_CACHE
    with _CACHE_LOCK:
        if _CATALOG_CACHE is not None and time.monotonic() - _CATALOG_CACHE[0] < _cache_seconds():
            return _CATALOG_CACHE[1]
        try:
            rows = _get_json(f"{SITE}/api/seat/models", timeout=timeout).get("models") or []
            rows = [{"id": r["id"], "privacy": r["privacy"], "in": payg._amount(r.get("in")), "out": payg._amount(r.get("out"))}
                    for r in rows if isinstance(r, dict) and payg.model_id(r.get("id"), payg.credentials())
                    and (r.get("privacy") in ("private", "anonymized") or r.get("source") == "officina") and not r.get("offline")]
        except Exception:
            rows = []
        _CATALOG_CACHE = (time.monotonic(), rows)
        return rows


def _number(value: Any) -> bool:
    return payg._amount(value) is not None


def _turn_cost(row: dict[str, Any]) -> float | None:
    # Same defined turn as quotum.org/models: 10k input + 1k output, USD per million.
    if _number(row.get("in")) and _number(row.get("out")):
        return (row["in"] * 10_000 + row["out"] * 1_000) / 1_000_000
    return None


def preflight(key: str, model: str | None, session_id: str | None) -> None:
    """Advisory only. No session identity means no session-scoped warning."""
    if not _enabled("QUOTUM_PREFLIGHT") or not key or not model or not session_id:
        return
    identity = session_id
    with _CACHE_LOCK:
        if meter_handle(key) is None:
            if identity not in _WARNED:
                _WARNED.add(identity)
                logger.warning(PROXY_MESSAGE)
            return
        if identity in _WARNED:
            return
        rows = catalog()
        chosen = next((r for r in rows if r["id"] == model), None)
        cost = _turn_cost(chosen) if chosen else None
        if cost is None or cost <= 0:
            return
        cheaper = [(price, r["id"]) for r in rows if r.get("privacy") == "private" and r["id"] != model
                   and (price := _turn_cost(r)) is not None and price < cost]
        if not cheaper:
            return
        m = meter(key)
        left = m.get("leftUsd") if m else None
        if not _number(left) or left >= cost:
            return
        _WARNED.add(identity)
        logger.warning("quotum: %s left, below the estimated %s for %s (10k input + 1k output tokens). "
                       "consider the cheaper private model %s. model unchanged.", _usd(left), _usd(cost),
                       payg.model_id(model, payg.credentials(key)) or "selected model",
                       payg.model_id(min(cheaper)[1], payg.credentials(key)) or "another private model")


def cap_spent_message(key: str, *, now: datetime | None = None) -> str:
    if meter_handle(key) is None and key.strip().startswith("ibsec_"):
        return PROXY_MESSAGE
    now = now or datetime.now(timezone.utc)
    m = meter(key)
    bell = _iso(m.get("bellAt")) if m else None
    if bell is None or bell.tzinfo is None or bell <= now:
        bell = now.astimezone(timezone.utc).replace(hour=20, minute=0, second=0, microsecond=0)
        if bell <= now:
            bell += timedelta(days=1)
    return f"the quotum key's cap is spent. it resets at the 20:00 UTC bell ({bell.astimezone(timezone.utc):%Y-%m-%d %H:%M UTC}). retry after that bell."


def _iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _usd(value: Any) -> str:
    return f"${value:.4f}" if isinstance(value, (int, float)) and not isinstance(value, bool) else "unknown"


def _supported_kwargs(cls: type, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Drop profile fields this Hermes build does not define, so an older build still registers the provider."""
    try:
        known = {f.name for f in dataclasses.fields(cls)}
    except TypeError:
        return dict(kwargs)
    return {k: v for k, v in kwargs.items() if k in known}


SEAT_QUOTA_CODES = frozenset({"seat-quota-exhausted", "paid-officina-starts-next-session"})


def classify_error(error: Any = None, *, status_code: int | None = None, error_code: Any = None, message: str | None = None, body: Any = None, model: str | None = None, **_: Any) -> dict[str, Any] | None:
    """Venice answers 402 when the key's cap is spent and 401 when the key was deleted or rotated."""
    if error_code == OUTPUT_BUDGET_CODE or payg.error_code(body) == OUTPUT_BUDGET_CODE:
        return {"reason": "format_error", "retryable": False, "should_compress": False,
                "should_rotate_credential": False, "should_fallback": False}
    if status_code == 400 and (
            payg.mode() in {"payg", "sponsored"} and (error_code in ("input-limit", "context_length_exceeded")
                                                      or payg.error_code(body) in {"input-limit", "context_length_exceeded"})
            or payg.error_code(body) == "context_length_exceeded"):
        return {"reason": "context_overflow", "retryable": True, "should_compress": True,
                "should_rotate_credential": False, "should_fallback": False,
                "error_context": {"message": payg.input_limit_message(body, context_length=_model_context_length(model))}}
    seat_code = error_code if error_code in SEAT_QUOTA_CODES else payg.error_code(body)
    if status_code == 402 and seat_code in SEAT_QUOTA_CODES:
        return {"reason": "rate_limit", "retryable": False, "should_rotate_credential": False, "should_fallback": False,
                "error_context": {"message": payg.error_message(402, body or {"code": seat_code})}}
    if payg.mode() == "sponsored":
        if status_code not in (401, 402, 403, 503):
            return None
        return {"reason": "auth_permanent" if status_code == 401 else "billing" if status_code == 402 else "server_error" if status_code and status_code >= 500 else "format_error",
                "retryable": False, "should_rotate_credential": False, "should_fallback": False,
                "error_context": {"message": payg.sponsored_error(status_code, body or {"code": error_code, "message": message})["message"]}}
    if payg_key():
        if status_code in (401, 402, 403, 503):
            # Only paused-soft (a planned restart) is retried with Hermes's own capped backoff; reconciliation-required and
            # model-unavailable also cover a hard lock and an owner pause, so they stop the turn at once.
            retry = status_code == 503 and "paused-soft" in {error_code, payg.error_code(body)}
            return {"reason": "auth_permanent" if status_code in (401, 403) else "billing" if status_code == 402 else "server_error",
                    "retryable": retry, "should_rotate_credential": False, "should_fallback": False,
                    "error_context": {"message": payg.error_message(status_code, body or {"code": error_code})}}
        return None
    if status_code == 402:
        return {"reason": "billing", "retryable": False, "should_rotate_credential": False, "should_fallback": False}
    if status_code == 401:
        return {"reason": "auth_permanent", "retryable": False, "should_rotate_credential": False, "should_fallback": False}
    return None


class QuotumProfile(ProviderProfile):
    """A quotum seat's Venice key: the seat's catalog, its meter in /usage, no Venice system prompt."""

    def resolve_api_key_secret(self) -> tuple[str, str]:
        # Returning a tuple, even when empty, bypasses Hermes's env/pool fallback.
        mode = payg.mode()
        if mode == "sponsored":
            return payg.sponsored_secret()
        return (payg_key(), PAYG_KEY_ENV) if mode == "payg" else (payg.secret(API_KEY_ENV), API_KEY_ENV)

    def runtime_base_url(self, *, api_key: str, default: str, env_url: str) -> str:
        key, _ = self.resolve_api_key_secret()
        if api_key != key:
            raise ValueError("quotum credential does not match the active mode; resolve credentials again")
        return {"payg": PAYG_BASE, "sponsored": payg.SPONSORED_BASE, "seat": VENICE_BASE}[payg.mode()]

    def prepare_pool_entry(self, entry: Any, api_key: str) -> str:
        key, _ = self.resolve_api_key_secret()
        if not key:
            raise ValueError("no active quotum key; configure QUOTUM_PAYG_KEY, QUOTUM_SPONSORED_KEY or QUOTUM_SEAT_KEY in the active Hermes profile")
        base = self.runtime_base_url(api_key=key, default="", env_url="")
        # Hermes returns this key but its pool runtime rereads both fields from entry.
        # PooledCredential.runtime_api_key/runtime_base_url are read-only properties.
        entry.access_token = key
        entry.base_url = base
        return key

    def seed_pool_credentials(self, **_: Any) -> list[dict]:
        return []

    def fetch_models(self, *, api_key: str | None = None, base_url: str | None = None, timeout: float = TIMEOUT) -> list[str] | None:
        ids = self._fetch_models(api_key, timeout)
        return sorted(ids, key=lambda m: not m.startswith("officina-")) if ids else ids

    def _fetch_models(self, api_key: str | None = None, timeout: float = TIMEOUT) -> list[str] | None:
        if payg.mode() == "sponsored":
            try:
                rows = _get_json(payg.SPONSORED_BASE + "/models", timeout=timeout, bearer=payg.sponsored_key()).get("data")
                _remember_context_lengths("sponsored", rows)
                return [r["id"] for r in rows if isinstance(r, dict) and payg.model_id(r.get("id"), payg.credentials(api_key or ""))] if isinstance(rows, list) else None
            except Exception:
                logger.debug("quotum: tester catalog unavailable")
                return None
        if payg_key():
            try:
                rows = _get_json(f"{PAYG_BASE}/models", timeout=timeout).get("data") or []
                _remember_context_lengths("payg", rows)
                _PAYG_OUTPUT.clear()
                _PAYG_OUTPUT.update(_with_aliases(rows, {r["id"]: min(n for n in (r.get("default_max_tokens"), r.get("max_tokens"), r.get("max_completion_tokens"))
                                                                      if type(n) is int and n > 0)
                                                        for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)
                                                        and any(type(r.get(k)) is int and r[k] > 0 for k in ("default_max_tokens", "max_tokens", "max_completion_tokens"))}))
                return [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)
                        and (r.get("privacy") in ("private", "anonymized") or r.get("upstream") == "officina")
                        and payg.model_id(r["id"], payg.credentials(api_key or ""))
                        and r.get("type", "text") == "text" and r.get("available", True) is not False
                        and "/chat/completions" in r.get("endpoints", ["/chat/completions"])]
            except Exception as exc:
                logger.debug("quotum: payg catalog unavailable")
                return None
        return [r["id"] for r in catalog(timeout) if payg.model_id(r["id"], payg.credentials(api_key or ""))] or None

    def build_extra_body(self, *, session_id: str | None = None, **context: Any) -> dict[str, Any]:
        _SESSION.set(session_id)
        if payg.mode() != "seat":
            return {}
        params: dict[str, Any] = {"include_venice_system_prompt": False}
        # QUOTUM_X_SEARCH=1: xAI's live web and X search, on the models that have it; Venice charges it per search
        if x_search_on() and context.get("model") in x_search_models():
            params["enable_x_search"] = True
        return {"venice_parameters": params}

    def build_api_kwargs_extras(self, *, reasoning_config: dict | None = None, model: str | None = None,
                                **context: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        # Only the quotum gateway (payg, and officina-* in any mode) reads this shape; Venice direct stays as it was.
        if not isinstance(reasoning_config, dict) or (payg.mode() == "seat" and not str(model or "").startswith("officina-")):
            return {}, {}
        if reasoning_config.get("enabled") is False:
            return {"reasoning": {"enabled": False}}, {}
        effort = str(reasoning_config.get("effort") or "").strip().lower()
        return ({"reasoning": {"enabled": True, "effort": effort}} if effort else {}), {}

    def create_client(self, **client_kwargs: Any) -> Any | None:
        if payg.mode() != "seat":
            return _payg_client(client_kwargs, sponsored=payg.mode() == "sponsored")
        return _quotum_client(client_kwargs)

    def get_model_context_length(self, model: str) -> int | None:
        # Without this Hermes guesses the window from the model name (1,048,576 for officina-inkling-2-mini) and never compresses in time.
        context = _model_context_length(model)
        mode = payg.mode()
        # One catalog read per mode and process: a miss or an outage never turns into a network call per lookup.
        if context is None and isinstance(model, str) and mode not in _CONTEXT_READ:
            try:
                sponsored = mode == "sponsored"
                rows = _get_json((payg.SPONSORED_BASE if sponsored else PAYG_BASE) + "/models",
                                 bearer=payg.sponsored_key() if sponsored else None).get("data")
                # Marked read only after a catalog answer: an outage leaves the next lookup free to try again.
                if isinstance(rows, list):
                    _CONTEXT_READ.add(mode)
                    if mode not in _MODEL_CONTEXT:
                        _remember_context_lengths(mode, rows)
                    context = _model_context_length(model) or next((r["context_length"] for r in rows if isinstance(r, dict) and r.get("id") == model
                                                                    and type(r.get("context_length")) is int and r["context_length"] > 0), None)
            except Exception:
                logger.debug("quotum: catalog context unavailable")
        return context

    def get_max_tokens(self, model: str | None) -> int | None:
        if payg.mode() == "sponsored":
            return None
        return _PAYG_OUTPUT.get(model or "", payg.OUTPUT_LIMIT) if payg_key() else super().get_max_tokens(model)

    def fetch_account_usage(self, *, base_url: str | None = None, api_key: str | None = None):
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

        now = datetime.now(timezone.utc)
        if payg.mode() == "sponsored":
            return self._fetch_sponsored_usage(now)
        if payg_key():
            return self._fetch_payg_usage(now)
        key = (api_key or payg.secret(API_KEY_ENV)).strip()
        if not key:
            return AccountUsageSnapshot(provider=self.name, source="quotum_meter", fetched_at=now, title="quotum seat", unavailable_reason=f"{API_KEY_ENV} is not set")
        if meter_handle(key) is None:
            return AccountUsageSnapshot(provider=self.name, source="quotum_meter", fetched_at=now, title="quotum seat", unavailable_reason=PROXY_MESSAGE)
        m = meter(key)
        if m is None:
            return AccountUsageSnapshot(provider=self.name, source="quotum_meter", fetched_at=now, title="quotum seat", unavailable_reason="the meter is unavailable or this is not a live quotum key")
        cap, spent, left = m.get("capUsd"), m.get("spentUsd"), m.get("leftUsd")
        used = 100.0 * spent / cap if isinstance(cap, (int, float)) and cap > 0 and isinstance(spent, (int, float)) else None
        kind = {"seat": "seat key", "agent": "agent key", "day": "day key"}.get(m.get("kind"), "key")
        details = [f"{kind} of seat {m.get('seat')}" + (f", session {m['session']}" if m.get("session") is not None else ""), f"spent {_usd(spent)} of {_usd(cap)}, {_usd(left)} left"]
        if m.get("seatCapUsd") is not None:
            details.append(f"the seat: {_usd(m.get('seatSpentUsd'))} of {_usd(m.get('seatCapUsd'))}")
        details.append("what the seat leaves unspent burns at the 20:00 UTC bell")
        last = m.get("lastBell") or {}
        if last.get("burnedUsd") is not None:
            details.append(f"last bell" + (f" (session {last['session']})" if last.get("session") is not None else "") + f": {_usd(last.get('burnedUsd'))} burned")
        if m.get("readAt"):
            details.append(f"read at {m['readAt']}")
        return AccountUsageSnapshot(
            provider=self.name, source="quotum_meter", fetched_at=now, title="quotum seat",
            windows=(AccountUsageWindow(label="this session", used_percent=used, reset_at=_iso(m.get("bellAt")), detail=f"{_usd(left)} left"),),
            details=tuple(details), raw=m,
        )

    def _fetch_sponsored_usage(self, now: datetime):
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

        try:
            view = payg.sponsored_presentation(_get_json(payg.SPONSORED_BASE + "/account", bearer=payg.sponsored_key()))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read())
            except Exception:
                body = None
            finally:
                payg.close_quietly(exc)
            view = {"error": payg.sponsored_error(exc.code, body)["message"]}
        except Exception:
            view = {"error": "tester account did not answer. check https://quotum.org/try."}
        if view.get("error"):
            return AccountUsageSnapshot(provider=self.name, source="quotum_sponsored", fetched_at=now,
                                        title="quotum tester", unavailable_reason=view["error"])
        balance, day = view["balance"]["availableUsd"], view["dayLimitUsd"]
        details = (f"balance {payg.tester_money(balance)} USDG", view["expiry"] or "expiry unavailable",
                   f"day limit {payg.tester_money(day)}, resets next UTC day")
        return AccountUsageSnapshot(provider=self.name, source="quotum_sponsored", fetched_at=now,
                                    title="quotum tester", details=details,
                                    raw={k: v for k, v in view.items() if k != "receipts"},
                                    windows=(AccountUsageWindow(label="balance", detail=f"{payg.tester_money(balance)} USDG"),))

    def _seat_quota_usage(self, now: datetime, quota: dict, key: str):
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

        reset = _iso(quota.get("resetAt"))
        windows, details = [], [f"seat {quota.get('seat')}: free Officina tokens today, reset {quota.get('resetAt') or 'unknown'}",
                                "officina-* models run on this free quota; the seat's dollars are not spent on them"]
        for name, q in quota["quotas"].items():
            limit, used, left = q["limit"], q["used"], q["left"]
            percent = 100.0 * used / limit if used is not None and limit > 0 else None
            windows.append(AccountUsageWindow(**_supported_kwargs(AccountUsageWindow, {
                "label": name, "used_percent": percent, "reset_at": reset, "scope": "model",
                "detail": f"{left:,} of {limit:,} tokens left" if left is not None else f"{limit:,} tokens a day"})))
            details.append(f"{name}: {used if used is not None else 'unknown':,} used, {left if left is not None else 'unknown':,} left of {limit:,}")
        m = meter(key) if meter_handle(key) is not None else None
        if m is not None:
            details.append(f"seat dollars this session: {_usd(m.get('spentUsd'))} of {_usd(m.get('capUsd'))}, {_usd(m.get('leftUsd'))} left")
            if m.get("bellAt"):
                windows.append(AccountUsageWindow(label="seat dollars", reset_at=_iso(m.get("bellAt")),
                                                  used_percent=100.0 * m["spentUsd"] / m["capUsd"] if _number(m.get("spentUsd")) and _number(m.get("capUsd")) and m["capUsd"] > 0 else None,
                                                  detail=f"{_usd(m.get('leftUsd'))} left"))
        return AccountUsageSnapshot(provider=self.name, source="quotum_officina", fetched_at=now, title="quotum seat",
                                    windows=tuple(windows), details=tuple(details), raw={"officina": quota, "seat": m})

    def _fetch_payg_usage(self, now: datetime):
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

        key = payg_key()
        try:
            m = payg.redact_keys(_get_json(f"{PAYG_BASE}/meter", bearer=key), payg.credentials(key))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read())
            except Exception:
                body = None
            finally:
                payg.close_quietly(exc)
            return AccountUsageSnapshot(provider=self.name, source="quotum_payg", fetched_at=now,
                                        title="quotum pay as you go", unavailable_reason=payg.error_message(exc.code, body))
        except Exception as exc:
            return AccountUsageSnapshot(provider=self.name, source="quotum_payg", fetched_at=now,
                                        title="quotum pay as you go", unavailable_reason="payg meter did not answer. check https://quotum.org/payg.")
        try:
            status = payg.redact_keys(_get_json(f"{PAYG_BASE}/status"), payg.credentials(key))
        except Exception:
            status = {"error": "payg intake status is unavailable. check https://quotum.org/payg."}
        quota = payg.seat_quota(m, payg.credentials(key))
        if quota is not None:
            return self._seat_quota_usage(now, quota, key)
        view = payg.presentation(m, status)
        if view.get("error"):
            return AccountUsageSnapshot(provider=self.name, source="quotum_payg", fetched_at=now,
                                        title="quotum pay as you go", unavailable_reason=view["error"])
        details = [f"project {view.get('project')}",
                   f"balance {payg.money(m.get('available'))} available; {payg.money(m.get('held'))} held; {payg.money(m.get('refundPending'))} refund pending",
                   f"spent {payg.money(m.get('spent'))}; {len(view['receipts'])} recent receipts in the dashboard"]
        if view.get("notice"):
            details.append(view["notice"])
        if view["frozen"]:
            details.append("project balance is frozen. contact the operator at https://quotum.org/payg.")
        return AccountUsageSnapshot(provider=self.name, source="quotum_payg", fetched_at=now,
                                    title="quotum pay as you go", details=tuple(details), raw=view,
                                    windows=(AccountUsageWindow(label="balance", detail=f"{payg.money(m.get('available'))} available"),))


try:
    _INITIAL_MODE = payg.mode()
except payg.SecretScopeUnavailable:
    # Registration remains import-safe on old hosts. Credential-dependent hooks
    # resolve again and report the upgrade error before creating a client.
    _INITIAL_MODE = "seat"
except RuntimeError as exc:
    # A multiplexed gateway imports plugins with no profile scope installed;
    # hooks resolve the mode again inside each profile's scope.
    if type(exc).__name__ != "UnscopedSecretError":
        raise
    _INITIAL_MODE = "seat"


quotum = QuotumProfile(**_supported_kwargs(QuotumProfile, dict(
    name=PROVIDER_ID,
    display_name="quotum",
    description={"payg": "pay as you go", "sponsored": "tester", "seat": "seat"}[_INITIAL_MODE] + ". A quotum seat, prepaid pay as you go project or sponsored tester. A tester key (qt_…) goes in the same field.",
    signup_url="https://quotum.org/" + {"payg": "payg", "sponsored": "try", "seat": "seat"}[_INITIAL_MODE],
    env_vars=(PAYG_KEY_ENV, payg.SPONSORED_KEY_ENV, API_KEY_ENV),
    base_url={"payg": PAYG_BASE, "sponsored": payg.SPONSORED_BASE, "seat": VENICE_BASE}[_INITIAL_MODE],
    auth_type="api_key",
    api_mode="chat_completions",
    hostname="api.venice.ai" if _INITIAL_MODE == "seat" else "quotum.org",
    classify_api_error=classify_error,
)))

register_provider(quotum)
