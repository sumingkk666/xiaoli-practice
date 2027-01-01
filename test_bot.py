"""Offline unit tests for bot.http_json retry policy (no network).

Run: python3 test_bot.py
"""
import http.client, io, json, os, sys, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BOT_LOG", os.devnull)
import bot

bot.time.sleep = lambda s: None  # no real backoff in tests

class FakeResp:
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return json.dumps({"ok": True}).encode()

def run_case(name, side_effects, payload=None):
    calls = {"n": 0}
    def fake_urlopen(req, timeout=30):
        calls["n"] += 1
        eff = side_effects[min(calls["n"] - 1, len(side_effects) - 1)]
        if isinstance(eff, Exception):
            raise eff
        return FakeResp()
    bot.urllib.request.urlopen = fake_urlopen
    try:
        status, data = bot.http_json("https://predicted.gg/v1/account", payload=payload)
        result = f"ok status={status} data={data}"
    except Exception as exc:
        result = f"raised {type(exc).__name__}"
    print(f"{name}: calls={calls['n']} -> {result}")
    return calls["n"]

disc = http.client.RemoteDisconnected("Remote end closed connection without response")
assert run_case("GET disconnect x2 then ok", [disc, disc, FakeResp()]) == 3
assert run_case("GET disconnect always", [disc]) == 3
assert run_case("POST disconnect never retried", [disc], payload={"side": "buy"}) == 1
assert run_case("GET 503 then ok", [urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b"")), FakeResp()]) == 2
assert run_case("GET 401 not retried", [urllib.error.HTTPError("u", 401, "x", {}, io.BytesIO(b""))]) == 1
print("ALL TESTS PASS")
