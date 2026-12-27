#!/usr/bin/env python3
"""Build the tables of additions_v2.1.0.zip other than token endpoints and coding subtypes.

    python build_v210_layers.py --dist <deposit dir> --out <dir>

Run after mc_token_endpoints.py with the same --out. Needs the working tree for the
follow-up probe files, which are keyed by URL.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "_enrich" / "scripts"))
from mc_deposit_shape import error_class  # noqa: E402

MC = ROOT / "_enrich" / "multichain"
BULK_MIN = 1000  # (agent, issuer) feedback rows of a bulk issuer, all networks together


def deposit_probes(dist: Path, label: str) -> dict:
    with zipfile.ZipFile(dist / f"panels_{label}.zip") as z:
        return json.loads(z.read("probes.json").decode("utf-8"))


def endpoint_ids(dist: Path) -> tuple[dict[str, int], dict]:
    """URL -> endpoint_group; both probe files list the endpoints in the same order."""
    internal = json.loads((MC / "mc_t2" / "probes.json").read_text(encoding="utf-8"))
    deposit = deposit_probes(dist, "mc_t2")
    ids = {}
    for (url, a), (gid, b) in zip(internal.items(), deposit.items()):
        if any(a.get(k) != b.get(k) for k in ("live", "agentish", "http_status")):
            sys.exit(f"mc_t2 probe order differs at endpoint_group {gid}")
        ids[url.strip()] = int(gid)
    return ids, deposit


def observation_of(rec: dict) -> tuple[str, int]:
    if rec.get("error") == "host_dead":
        return "breaker_skipped", 0
    if rec.get("rounds") == 1:
        return "observed_single_round", 1
    return "observed", int(rec.get("rounds") or 0)


def write_csv(path: Path, header: list[str], rows) -> int:
    n = 0
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow(r)
            n += 1
    print(f"wrote {path.name}: {n} rows")
    return n


def build_observation(dist: Path, out: Path) -> None:
    probes = deposit_probes(dist, "mc_t2")
    rows, c = [], Counter()
    for gid, rec in probes.items():
        obs, n = observation_of(rec)
        c[obs] += 1
        rows.append((int(gid), rec["host_group"], obs, n))
    write_csv(out / "probes_observation_mc_t2.csv",
              ["endpoint_group", "host_group", "observation", "rounds_requested"], rows)
    print("  ", dict(c))


def build_t3p(dist: Path, out: Path) -> None:
    url2gid, deposit_t2 = endpoint_ids(dist)
    t3 = json.loads((MC / "mc_t3p" / "probes.json").read_text(encoding="utf-8"))
    repair = json.loads((MC / "mc_t3p" / "probes_breaker_repair.json").read_text(encoding="utf-8"))
    if set(t3) - set(url2gid):
        sys.exit("mc_t3p endpoints outside the mc_t2 frame")
    rows, c = [], Counter()
    for url, rec in t3.items():
        phase = "parallel"
        if url in repair:
            rec, phase = repair[url], "sequential_repair"
        err = error_class(rec.get("error") or "")
        obs = "breaker_skipped" if err == "host_dead" else "observed"
        gid = url2gid[url.strip()]
        c[(phase, obs)] += 1
        rows.append((gid, deposit_t2[str(gid)]["host_group"], phase, obs, int(rec.get("live") or 0),
                     int(rec.get("agentish") or 0), rec.get("http_status"), err, rec.get("probed_utc") or ""))
    rows.sort()
    write_csv(out / "probes_mc_t3p.csv",
              ["endpoint_group", "host_group", "phase", "observation", "live", "agentish",
               "http_status", "error", "probed_utc"], rows)
    print("  ", {f"{k[0]}/{k[1]}": v for k, v in sorted(c.items())})


def reputation_rows(dist: Path, label: str):
    with zipfile.ZipFile(dist / f"reputation_{label}.zip") as z:
        for name in z.namelist():
            if "/clients_head" in name and name.endswith(".csv"):
                chain = name.split("/")[0]
                for r in csv.DictReader(io.StringIO(z.read(name).decode("utf-8"))):
                    yield chain, r["agent_id"], r["client_address"].lower(), r["in_denylist"] == "1"


def build_reputation(dist: Path, out: Path, label: str) -> None:
    rows = list(reputation_rows(dist, label))
    vol, chains, deny = Counter(), defaultdict(set), {}
    for chain, _aid, addr, d in rows:
        vol[addr] += 1
        chains[addr].add(chain)
        deny[addr] = deny.get(addr, False) or d
    bulk = {a for a, n in vol.items() if n >= BULK_MIN}
    ranked = sorted(vol.items(), key=lambda kv: (-kv[1], kv[0]))
    write_csv(out / f"reputation_issuers_{label}.csv",
              ["client_address", "feedback_rows", "chains", "bulk_issuer", "in_denylist_v2_0_0"],
              ((a, n, len(chains[a]), int(a in bulk), int(deny[a])) for a, n in ranked))
    per_agent = defaultdict(lambda: [0, 0])
    for chain, aid, addr, _d in rows:
        per_agent[(chain, aid)][0] += 1
        if addr not in bulk:
            per_agent[(chain, aid)][1] += 1
    write_csv(out / f"reputation_outside_bulk_{label}.csv",
              ["chain", "agent_id", "clients_raw", "clients_outside_bulk", "has_feedback_outside_bulk"],
              ((ch, aid, a, b, int(b > 0)) for (ch, aid), (a, b) in sorted(per_agent.items(), key=lambda kv: (kv[0][0], int(kv[0][1])))))


def build_endpoint_units(dist: Path, out: Path) -> None:
    probes = deposit_probes(dist, "mc_t2")
    with zipfile.ZipFile(dist / "panels_mc_t2.zip") as z:
        s9 = {(r["chain"], r["agent_id"]) for r in csv.DictReader(io.StringIO(z.read("panel_all.csv").decode("utf-8")))
              if r["S9mc"] == "1"}
    eps = defaultdict(set)
    with (out / "token_endpoints_mc_t2.csv").open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            eps[(r["chain"], r["agent_id"])].add(r["endpoint_group"])
    use = Counter()
    for k in s9:
        for g in eps.get(k, ()):
            if probes[g]["probeable_rspec"] == 1 and probes[g]["agentish"] == 1:
                use[g] += 1
    unit = {
        "label": "mc_t2",
        "S9mc_tokens": len(s9),
        "S11mc_distinct_live_protocol_signature_endpoints": len(use),
        "endpoints_with_one_S9mc_token": sum(1 for n in use.values() if n == 1),
        "unique_S9mc_tokens_on_shared_endpoints": sum(1 for k in s9 if any(use[g] >= 2 for g in eps.get(k, ()))),
        "token_endpoint_incidences_on_shared_endpoints": sum(n for n in use.values() if n >= 2),
        "S9mc_tokens_with_several_such_endpoints": sum(1 for k in s9 if sum(1 for g in eps.get(k, ()) if g in use) > 1),
        "note": "v2.0.0 MC_ENDPOINT_UNIT.json calls the incidence count tokens_on_shared_endpoint",
    }
    (out / "endpoint_units_mc_t2.json").write_text(json.dumps(unit, indent=2), encoding="utf-8")
    print("wrote endpoint_units_mc_t2.json")


def build_protocol_audit(dist: Path, out: Path) -> None:
    url2gid, deposit_t2 = endpoint_ids(dist)
    recs = json.loads((MC / "mc_t4a" / "protocol_audit.json").read_text(encoding="utf-8"))["records"]
    kinds = ("get", "mcp_post", "a2a_wellknown")
    header = ["endpoint_group", "host_group", "frame", "breaker_skipped", "probed_utc"]
    for k in kinds:
        header += [f"{k}_status", f"{k}_media_type", f"{k}_bytes", f"{k}_sha256", f"{k}_subtype", f"{k}_agentish_rule"]
    rows = []
    for r in recs:
        gid = url2gid[r["endpoint"].strip()]
        row = [gid, deposit_t2[str(gid)]["host_group"], r["frame"], int(r.get("breaker_skipped", 0)), r["probed_utc"]]
        for k in kinds:
            x = r.get(k) or {}
            row += [x.get("status"), x.get("media_type", ""), x.get("bytes", ""), x.get("sha256", ""),
                    x.get("subtype", "" if not x else "no_response" if x.get("status") is None else ""),
                    x.get("agentish_rule", "")]
        rows.append(row)
    rows.sort(key=lambda r: (r[2], r[0]))
    write_csv(out / "protocol_audit_mc_t4a.csv", header, rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    build_observation(args.dist, args.out)
    build_t3p(args.dist, args.out)
    for label in ("mc_t1", "mc_t2"):
        build_reputation(args.dist, args.out, label)
    build_endpoint_units(args.dist, args.out)
    build_protocol_audit(args.dist, args.out)


if __name__ == "__main__":
    main()
