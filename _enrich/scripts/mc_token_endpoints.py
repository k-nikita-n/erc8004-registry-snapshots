#!/usr/bin/env python3
"""Token-to-endpoint table for one snapshot, keyed by the deposit's integer surrogates.

    python mc_token_endpoints.py --label mc_t2 --dist <deposit dir> --out <dir>

Reads each card from the fetch cache or an inline `data:` URI and lists its probe-eligible
endpoints in card order. A token whose cached card does not match the panel's `card_hash`
is listed as unlinked. Stops if D, E, D_prime, or E_prime recomputed from the probe file
differs from the panel.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import zipfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mc_fetch_score as fs  # noqa: E402

csv.field_size_limit(1 << 30)
ROOT = Path(__file__).resolve().parents[2]
MC = ROOT / "_enrich" / "multichain"
INTERNAL = {"mc_t1": MC, "mc_t2": MC / "mc_t2"}
FLAG_COLS = ("D", "E", "D_prime", "E_prime")


def bijection(label: str, dist: Path) -> tuple[dict[str, int], dict[int, dict]]:
    internal = json.loads((INTERNAL[label] / "probes.json").read_text(encoding="utf-8"))
    with zipfile.ZipFile(dist / f"panels_{label}.zip") as z:
        deposit = json.loads(z.read("probes.json").decode("utf-8"))
    if len(internal) != len(deposit):
        sys.exit(f"{label}: {len(internal)} internal vs {len(deposit)} deposit probe records")
    url2gid: dict[str, int] = {}
    for (url, a), (gid, b) in zip(internal.items(), deposit.items()):
        for k in ("live", "agentish", "http_status", "rounds", "probeable_rspec"):
            if a.get(k) != b.get(k):
                sys.exit(f"{label}: probe order differs at endpoint_group {gid} ({k})")
        url2gid[url.strip()] = int(gid)
    by_gid = {int(g): r for g, r in deposit.items()}
    return url2gid, by_gid


def card_for(uri: str) -> dict | None:
    if not uri:
        return None
    rec = fs.load_cache(fs.uri_hash(uri))
    if rec is None and "data:" in uri:
        rec = fs.resolve_uri(uri)  # decoded locally, no request
    card = rec.get("card") if rec else None
    return card if isinstance(card, dict) else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", choices=sorted(INTERNAL), required=True)
    ap.add_argument("--dist", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    label = args.label

    url2gid, by_gid = bijection(label, args.dist)
    print(f"{label}: probe bijection {len(url2gid)} endpoints, fields identical")

    fs.RUN_LABEL = label
    full_uri = {(c["chain"], str(c["agent_id"])): c["token_uri"] for c in fs.load_censuses()}

    rows, unlinked = [], []
    basis_n, mism = Counter(), Counter()
    with (INTERNAL[label] / "panel_all.csv").open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["B"] != "1":
                continue
            key = (r["chain"], r["agent_id"])
            uri = full_uri[key]
            if uri[:300] != r["token_uri"]:
                sys.exit(f"{label}: census URI differs from panel for {key}")
            card = card_for(uri)
            if uri.lstrip().startswith("data:") or "data:" in uri[:64]:
                basis = "data_uri"
            elif card is not None and fs.card_hash(card) == r["card_hash"]:
                basis = "card_cache" if label == "mc_t2" else "card_unchanged"
            else:
                unlinked.append(key)
                continue
            if card is None or fs.card_hash(card) != r["card_hash"]:
                sys.exit(f"{label}: card for {key} does not hash to the panel's card_hash")
            eps = fs.probe_endpoints(fs.services_of(card))
            eps_p = fs.filter_probeable(eps) if eps else []
            for k, lst in (("D", eps), ("D_prime", eps_p)):
                ek = "E" if k == "D" else "E_prime"
                if lst:
                    missing = [e for e in lst if e not in url2gid]
                    if missing:
                        sys.exit(f"{label}: {key} declares an endpoint absent from probes.json")
                    d = str(int(any(by_gid[url2gid[e]]["live"] for e in lst)))
                    e_ = str(int(any(by_gid[url2gid[e]]["agentish"] for e in lst)))
                else:
                    d = e_ = ""
                if r[k] != d:
                    mism[k] += 1
                if r[ek] != e_:
                    mism[ek] += 1
            basis_n[basis] += 1
            for pos, e in enumerate(eps, start=1):
                gid = url2gid[e]
                rows.append((r["chain"], r["agent_id"], pos, gid, by_gid[gid]["host_group"], basis))

    if mism:
        sys.exit(f"{label}: recomputed flags differ from the panel: {dict(mism)}")
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"token_endpoints_{label}.csv"
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["chain", "agent_id", "position", "endpoint_group", "host_group", "basis"])
        w.writerows(rows)
    linked = sum(basis_n.values())
    print(f"{label}: B=1 tokens linked {linked} ({dict(basis_n)}), unlinked {len(unlinked)}; "
          f"rows {len(rows)}; D/E/D'/E' identical to the panel for every linked token")
    if label == "mc_t1":
        un = args.out / "token_endpoints_mc_t1_unlinked.csv"
        with un.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["chain", "agent_id"])
            w.writerows(unlinked)
        print(f"wrote {un.name}")
    print(f"wrote {out.name}")


if __name__ == "__main__":
    main()
