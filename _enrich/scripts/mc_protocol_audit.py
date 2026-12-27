#!/usr/bin/env python3
"""Protocol-aware audit of a random sample of mc_t2 endpoints.

    python mc_protocol_audit.py --dry-run     # draw the sample, send nothing
    python mc_protocol_audit.py               # write mc_t4a/protocol_audit.json

Each endpoint receives a GET, an MCP `initialize` POST, and a GET of
`/.well-known/agent-card.json` on its origin. Bodies are not stored. Frames:

  unflagged_host, flagged_host   one live endpoint per host
  unflagged_srs, flagged_srs     simple random sample of live endpoints
  get_4xx                        every endpoint whose GET returned 400/402/405/406/415
  get_other_fail                 simple random sample of the other non-2xx answers
  breaker_check                  endpoints on hosts skipped by the circuit breaker (GET only)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mc_fetch_score import agentish as agentish_rule, host_of  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MC = ROOT / "_enrich" / "multichain"
OUT = MC / "mc_t4a"
SEED = 20261219
N_SRS = {"unflagged_srs": 200, "get_other_fail": 150, "flagged_srs": 150}
BREAKER_PER_HOST = 5
GET_4XX = {400, 402, 405, 406, 415}
TIMEOUT = 12
GAP_S = 1.2
HOSTS_PARALLEL = 8
BREAKER_FAILS = 8
UA = "ERC8004-protocol-audit/1.0 (research measurement; one request per kind)"
CTX = ssl.create_default_context()
MCP_INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "erc8004-protocol-audit", "version": "1.0"}},
}


def draw(probes: dict) -> list[tuple[str, str]]:
    rng = random.Random(SEED)
    live = lambda r: r.get("live") == 1 and r.get("probeable_rspec") == 1
    unflag = sorted(u for u, r in probes.items() if live(r) and r.get("agentish") == 0)
    flag = sorted(u for u, r in probes.items() if live(r) and r.get("agentish") == 1)
    g4 = sorted(u for u, r in probes.items() if r.get("http_status") in GET_4XX)
    other = sorted(u for u, r in probes.items() if isinstance(r.get("http_status"), int)
                   and not 200 <= r["http_status"] < 300 and r["http_status"] not in GET_4XX)
    dead = defaultdict(list)
    for u, r in sorted(probes.items()):
        if str(r.get("error", "")).startswith("host_dead"):
            dead[host_of(u)].append(u)

    def per_host(frame):
        by = defaultdict(list)
        for u in frame:
            by[host_of(u)].append(u)
        return [rng.choice(by[h]) for h in sorted(by)]

    picks = []
    picks += [("unflagged_host", u) for u in per_host(unflag)]
    picks += [("unflagged_srs", u) for u in rng.sample(unflag, N_SRS["unflagged_srs"])]
    picks += [("get_4xx", u) for u in g4]
    picks += [("get_other_fail", u) for u in rng.sample(other, min(N_SRS["get_other_fail"], len(other)))]
    picks += [("flagged_host", u) for u in per_host(flag)]
    picks += [("flagged_srs", u) for u in rng.sample(flag, N_SRS["flagged_srs"])]
    for h in sorted(dead):
        picks += [("breaker_check", u) for u in rng.sample(dead[h], min(BREAKER_PER_HOST, len(dead[h])))]
    return picks


def _request(url: str, data: bytes | None = None, headers: dict | None = None) -> dict:
    h = {"User-Agent": UA, "Accept": "application/json, */*"}
    h.update(headers or {})
    try:
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET", headers=h)
    except (ValueError, TypeError):
        return {"status": None, "error": "bad_url"}
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX) as resp:
            status, body, ct = resp.status, resp.read(200_000), resp.headers.get("Content-Type") or ""
    except urllib.error.HTTPError as e:
        try:
            body = e.read(200_000)
        except Exception:
            body = b""
        status, ct = e.code, (e.headers.get("Content-Type") if e.headers else "") or ""
    except Exception as e:
        return {"status": None, "error": type(e).__name__}
    return {"status": status, "media_type": ct.split(";")[0].strip().lower(), "bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest() if body else "",
            "subtype": subtype(body, ct), "agentish_rule": int(agentish_rule(body, ct))}


def _json_objects(text: str) -> list:
    """The body as JSON, or the JSON payloads of an event stream."""
    try:
        return [json.loads(text)]
    except Exception:
        pass
    out = []
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                out.append(json.loads(line[5:].strip()))
            except Exception:
                continue
    return out


def subtype(body: bytes, ct: str) -> str:
    if not body:
        return "empty"
    text = body.decode("utf-8", "replace")
    head = text.lstrip()[:200].lower()
    for obj in _json_objects(text):
        if not isinstance(obj, dict):
            continue
        if obj.get("jsonrpc") == "2.0":
            res = obj.get("result")
            if isinstance(res, dict) and ({"protocolVersion", "serverInfo"} & set(res) or isinstance(res.get("tools"), list)):
                return "mcp_handshake"
            if "error" in obj:
                return "jsonrpc_error"
            return "jsonrpc_other"
        typ = str(obj.get("type", "")).lower()
        if "eip-8004" in typ or "registration-v1" in typ:
            return "erc8004_card"
        if obj.get("name") and ({"skills", "capabilities"} & set(obj)) and ({"url", "protocolVersion", "defaultInputModes", "version"} & set(obj)):
            return "a2a_card"
        if "oasf" in json.dumps(obj)[:5000].lower():
            return "oasf_descriptor"
        return "json_other"
    if "text/event-stream" in (ct or "").lower():
        return "event_stream_other"
    if head.startswith("<!doctype html") or head.startswith("<html") or "text/html" in (ct or "").lower():
        return "html"
    return "other"


OPERATIONAL = {"mcp_handshake"}
STATIC = {"erc8004_card", "a2a_card", "oasf_descriptor"}

_host_lock = threading.Lock()
_fails: Counter = Counter()


def probe(frame: str, url: str) -> dict:
    host = host_of(url)
    rec = {"frame": frame, "endpoint": url, "probed_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with _host_lock:
        if _fails[host] >= BREAKER_FAILS:
            rec["breaker_skipped"] = 1
            return rec
    kinds = [("get", lambda: _request(url))]
    if frame != "breaker_check":
        origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
        kinds += [
            ("mcp_post", lambda: _request(url, json.dumps(MCP_INIT).encode(), {
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18"})),
            ("a2a_wellknown", lambda: _request(origin + "/.well-known/agent-card.json")),
        ]
    for name, fn in kinds:
        r = fn()
        rec[name] = r
        with _host_lock:
            _fails[host] = _fails[host] + 1 if r.get("status") is None else 0
        time.sleep(GAP_S)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    probes = json.loads((MC / "mc_t2" / "probes.json").read_text(encoding="utf-8"))
    picks = draw(probes)
    comp = Counter(f for f, _ in picks)
    print(f"{len(picks)} rows, {len({u for _, u in picks})} distinct endpoints: {dict(comp)}")
    if args.dry_run:
        return

    by_host = defaultdict(list)
    for f, u in picks:
        by_host[host_of(u)].append((f, u))
    results = []

    def run_host(items):
        return [probe(f, u) for f, u in items]

    with ThreadPoolExecutor(HOSTS_PARALLEL) as ex:
        for batch in ex.map(run_host, [by_host[h] for h in sorted(by_host, key=lambda h: -len(by_host[h]))]):
            results.extend(batch)
            print(f"  done {len(results)}/{len(picks)}", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    meta = {"seed": SEED, "user_agent": UA, "gap_s": GAP_S, "timeout_s": TIMEOUT, "mcp_init": MCP_INIT,
            "frames": dict(comp), "started_from": "mc_t2/probes.json"}
    (OUT / "protocol_audit.json").write_text(json.dumps({"meta": meta, "records": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", OUT / "protocol_audit.json")


if __name__ == "__main__":
    main()
