"""quotum_usage: the seat's free Officina quota, read with the profile's seat key, never shown to the model."""
import importlib
import json
import urllib.error
import urllib.request

METER = "https://api.quotum.org/v1/meter"
KEY_ENV = "QUOTUM_SEAT_KEY"

SCHEMA = {
    "name": "quotum_usage",
    "description": ("quotum usage, limits and remaining quota: free daily Officina tokens left on the quotum seat, per model "
                    "(officina-* models are open models on quotum GPUs, run on the seat key), and when they reset. "
                    "Use this for any question about quotum usage or quota; never read key files or env for it. "
                    "The seat's dollar meter is in /usage."),
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}


def _seat_key() -> str:
    try:
        value = importlib.import_module("agent.secret_scope").get_secret(KEY_ENV)
    except (ModuleNotFoundError, AttributeError):
        return ""
    return (value or "").strip()


def _scrub(text: str, key: str) -> str:
    return text.replace(key, "[key]") if key else text


def usage() -> dict:
    key = _seat_key()
    if not key:
        return {"error": f"{KEY_ENV} is not set in the active Hermes profile; get the seat key at https://quotum.org/seat and add it in Hermes settings. do not search files for it."}
    request = urllib.request.Request(METER, headers={"authorization": "Bearer " + key, "accept": "application/json", "user-agent": "hermes-quotum-usage/0.1.0"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            code = (json.loads(exc.read()).get("error") or {}).get("code")
        except Exception:
            code = None
        hint = {401: "the seat key expired or rotated at the 20:00 UTC bell; get it again at https://quotum.org/seat"}.get(exc.code, "")
        return {"error": _scrub(f"quotum meter http {exc.code}" + (f" {code}" if code else "") + (f": {hint}" if hint else ""), key)}
    except Exception as exc:
        return {"error": _scrub(f"quotum meter unavailable: {type(exc).__name__}", key)}
    quotas = data.get("quotas") if isinstance(data, dict) else None
    if not isinstance(quotas, dict):
        return {"error": "quotum meter returned no quotas"}
    return {"seat": data.get("seat"), "reset_at": data.get("reset_at") or data.get("reset"),
            "unit": "tokens (output + input; cached input counts a tenth)",
            "models": {m: {k: round(q[k]) if isinstance(q.get(k), (int, float)) else None for k in ("limit", "used", "left")}
                       for m, q in quotas.items() if isinstance(q, dict)},
            "seat_dollars": "the seat's dollar meter is in /usage"}


def handler(args, **kwargs):
    return json.dumps(usage())


def register(ctx):
    ctx.register_tool(name="quotum_usage", toolset="quotum", schema=SCHEMA, handler=handler,
                      description="quotum seat usage: free Officina quota left per model and reset time")
