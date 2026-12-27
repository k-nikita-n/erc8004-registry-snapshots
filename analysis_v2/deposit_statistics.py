#!/usr/bin/env python3
"""Recompute endpoint outcomes, snapshot changes, coder agreement, and audit rates.

    python analysis_v2/deposit_statistics.py

Runs offline on the unpacked deposit (v2.1.0) and prints JSON.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ENRICH = Path(__file__).resolve().parents[1] / "_enrich"
MC, ADD, CODING = ENRICH / "multichain", ENRICH / "additions_v2.1.0", ENRICH / "coding"
SNAPSHOT = {"mc_t1": MC, "mc_t2": MC / "mc_t2"}
CARDS = {"a2a_card", "erc8004_card", "oasf_descriptor"}


def rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load(name: str) -> dict[str, dict]:
    return {s: json.loads((d / name).read_text(encoding="utf-8")) for s, d in SNAPSHOT.items()}


def key(r: dict) -> tuple[str, str]:
    return r["chain"], r["agent_id"]


def share(k: int, n: int) -> float:
    return round(k / n, 6)


def wilson(k: int, n: int, z: float = 1.96) -> list[float]:
    p, d = k / n, 1 + z * z / n
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    c = p + z * z / (2 * n)
    return [round((c - h) / d, 4), round((c + h) / d, 4)]


PROBES, SUMMARY = load("probes.json"), load("MC_SUMMARY.json")
PANEL = {s: {key(r): r for r in rows(d / "panel_all.csv")} for s, d in SNAPSHOT.items()}
P1, P2 = PROBES["mc_t1"], PROBES["mc_t2"]
OBS = {r["endpoint_group"]: r["observation"] for r in rows(ADD / "probes_observation_mc_t2.csv")}
T3 = {r["endpoint_group"]: r for r in rows(ADD / "probes_mc_t3p.csv")}
SKIPPED = {g for g, o in OBS.items() if o == "breaker_skipped"}
REQUESTED = P2.keys() - SKIPPED
ENDPOINTS = defaultdict(set)
for _r in rows(ADD / "token_endpoints_mc_t2.csv"):
    ENDPOINTS[key(_r)].add(_r["endpoint_group"])


def outcomes() -> dict:
    status = Counter("no_response" if P2[g]["http_status"] is None else f"{P2[g]['http_status'] // 100}xx" for g in REQUESTED)
    live = sum(r["live"] for r in P2.values())
    hosts = Counter(P2[g]["host_group"] for g in SKIPPED)

    def october(groups) -> dict:
        t = [T3[g] for g in groups]
        return {"total": len(t), "requested": sum(r["observation"] == "observed" for r in t),
                "live": sum(r["live"] == "1" for r in t), "signature": sum(r["agentish"] == "1" for r in t)}

    return {
        "mc_t2": {"total": len(P2), "requested": len(REQUESTED), "live": live,
                  "signature": sum(r["live"] and r["agentish"] for r in P2.values()),
                  "live_of_requested": share(live, len(REQUESTED)), "live_of_total": share(live, len(P2)),
                  "requested_status": dict(status)},
        "skipped_hosts": len(hosts), "skipped_largest_host": max(hosts.values()),
        "mc_t3p_skipped_at_mc_t2": october(SKIPPED),
        "mc_t3p_sequential_repair": october(g for g, r in T3.items() if r["phase"] == "sequential_repair"),
    }


def round_flips() -> dict:
    def flips(groups) -> dict:
        n = sum((P2[g]["live"], P2[g]["agentish"]) != (P2[g]["live_mv"], P2[g]["agentish_mv"]) for g in groups)
        return {"endpoints": len(groups), "flips": n, "share": share(n, len(groups))}

    three = [g for g in P2 if P2[g]["rounds"] == 3]
    seen = [g for g in three if g in REQUESTED]
    return {"three_rounds": flips(three), "requested": flips(seen),
            "answered_round_1": flips([g for g in seen if P2[g]["http_status"] is not None])}


def skipped_endpoint_bounds() -> dict:
    out = {}
    for flag, column in (("S8mc", "live"), ("S9mc", "agentish")):
        affected, chains, added = 0, Counter(), 0
        for k, r in PANEL["mc_t2"].items():
            if r["protocol_use_binary"] != "1" or r[flag] != "0":
                continue
            skipped = [g for g in ENDPOINTS[k] & SKIPPED if P2[g]["probeable_rspec"] == 1]
            if skipped:
                affected += 1
                chains[k[0]] += 1
                added += any(T3[g][column] == "1" for g in skipped)
        out[flag] = {"tokens_with_skipped_endpoint": affected, "largest_chain": chains.most_common(1)[0],
                     "added_by_mc_t3p_outcome": added}
    return out


def endpoint_survival() -> dict:
    out = {}
    for name, drop in (("exact", ("inferred", "reprobed")), ("exact_reprobed", ("inferred",)), ("all", ())):
        base = [g for g, r in P1.items() if r["live"] and g in P2 and P2[g]["probeable_rspec"] == 1
                and not str(r["recovered"]).startswith(drop)]
        asked = [g for g in base if g in REQUESTED]
        out[name] = {"live_at_mc_t1": len(base), "live_at_mc_t2": share(sum(P2[g]["live"] for g in base), len(base)),
                     "live_of_requested": share(sum(P2[g]["live"] for g in asked), len(asked))}
    return out


def snapshot_change() -> dict:
    units = {"tokens": lambda s: s["n_agents"], "S0mc": lambda s: s["S0mc"]["n"], "S8mc": lambda s: s["S8mc"]["n"],
             "S9mc": lambda s: s["S9mc"]["n"], "S9mc_pct": lambda s: s["S9mc"]["pct"],
             "S11mc": lambda s: s["S11mc"]["distinct_live_endpoints"], "S10mc": lambda s: s["S10mc"]["clusters"]}
    out = {}
    for name, value in units.items():
        a, b = value(SUMMARY["mc_t1"]), value(SUMMARY["mc_t2"])
        out[name] = {"mc_t1": a, "mc_t2": b, "change": round(b - a, 3), "relative": share(b - a, a)}
    return out


def card_change() -> dict:
    a, b = PANEL["mc_t1"], PANEL["mc_t2"]
    common = a.keys() & b.keys()
    changed = [k for k in common if a[k]["card_group"] != b[k]["card_group"]]
    both = [k for k in changed if a[k]["card_group"] and b[k]["card_group"]]
    failed = [k for k in common if b[k]["uri_status"] == "fetch_failed" != a[k]["uri_status"]]
    base = [b[k] for k in failed if k[0] == "base"]
    hosts = Counter(r["host_groups"].split("|")[0] for r in base)
    return {
        "uri_changed": sum(a[k]["uri_group"] != b[k]["uri_group"] for k in common),
        "card_changed": len(changed), "retrieved_both_times": len(both),
        "retrieved_both_times_same_uri": sum(a[k]["uri_group"] == b[k]["uri_group"] for k in both),
        "retrievability_changed": len(changed) - len(both), "lost": sum(not b[k]["card_group"] for k in changed),
        "fetch_failed": {s: sum(r["uri_status"] == "fetch_failed" for r in PANEL[s].values()) for s in SNAPSHOT},
        "newly_failed": len(failed), "newly_failed_base": len(base),
        "newly_failed_base_largest_host": share(hosts.most_common(1)[0][1], len(base)),
        "newly_failed_base_ipfs": sum(r["uri_scheme"] == "ipfs" for r in base),
    }


def coder_agreement() -> dict:
    c1, c2 = ({r["endpoint_group"]: r["label"] for r in rows(CODING / f"coder_{i}.csv")} for i in (1, 2))
    final = c1 | {r["endpoint_group"]: r["consensus"] for r in rows(CODING / "consensus.csv")}
    pairs = Counter((c1[g], c2[g]) for g in c2)
    n = sum(pairs.values())
    m1, m2 = Counter(c1[g] for g in c2), Counter(c2.values())
    observed = sum(v for (x, y), v in pairs.items() if x == y) / n
    chance = sum(m1[x] * m2[x] for x in m2) / n ** 2
    mean = [(m1[x] + m2[x]) / (2 * n) for x in m2]
    chance_ac1 = sum(p * (1 - p) for p in mean) / (len(mean) - 1)
    out = {"coder_1/coder_2": {f"{x}/{y}": v for (x, y), v in sorted(pairs.items())}, "raw": observed,
           "kappa_3_categories": round((observed - chance) / (1 - chance), 4),
           "ac1_3_categories": round((observed - chance_ac1) / (1 - chance_ac1), 4)}
    sample = rows(CODING / "sample.csv")
    for stratum, flag in (("A", 1), ("B", 0)):
        items = [(r["host_group"], final[r["endpoint_group"]] == str(flag)) for r in sample if r["stratum"] == stratum]
        ranked = [h for h, _ in Counter(h for h, _ in items).most_common()]
        frame = [str(r["host_group"]) for r in P2.values() if r["live"] and r["probeable_rspec"] == 1 and r["agentish"] == flag]
        for drop in (0, 1, 2):
            rest = [(h, ok) for h, ok in items if h not in ranked[:drop]]
            out[f"stratum_{stratum}_without_{drop}_largest_hosts"] = {
                "items": len(rest), "hosts": len({h for h, _ in rest}), "agree": sum(ok for _, ok in rest),
                "dropped_hosts_share_of_frame": share(sum(h in ranked[:drop] for h in frame), len(frame))}
    return out


def protocol_audit() -> dict:
    frames = defaultdict(list)
    for r in rows(ADD / "protocol_audit_mc_t4a.csv"):
        if r["breaker_skipped"] != "1":
            frames[r["frame"]].append(r)
    check = frames.pop("breaker_check")
    out = {"breaker_hosts": len({r["host_group"] for r in check}),
           "breaker_hosts_answering": len({r["host_group"] for r in check if r["get_status"]})}
    for name, rs in frames.items():
        shake = [r["mcp_post_subtype"] == "mcp_handshake" for r in rs]
        missed = sum(r["get_agentish_rule"] != "1" and (s or r["a2a_wellknown_subtype"] in CARDS) for r, s in zip(rs, shake))
        out[name] = {"endpoints": len(rs), "handshakes": sum(shake), "handshake_ci95": wilson(sum(shake), len(rs)),
                     "missed_by_get": missed, "missed_by_get_ci95": wilson(missed, len(rs)),
                     "signature_on_get": sum(r["get_agentish_rule"] == "1" for r in rs),
                     "cards_on_get": dict(Counter(r["get_subtype"] for r in rs if r["get_subtype"] in CARDS))}
    return out


if __name__ == "__main__":
    print(json.dumps({f.__name__: f() for f in (outcomes, round_flips, skipped_endpoint_bounds, endpoint_survival,
                                                snapshot_change, card_change, coder_agreement, protocol_audit)}, indent=1))
