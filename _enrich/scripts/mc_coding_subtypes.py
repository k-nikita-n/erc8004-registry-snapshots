"""Response subtype of each coded mc_t2 endpoint, from its stored 2 KB snippet.

    python mc_coding_subtypes.py --dist <deposit dir> --out <dir>

Applies `mc_protocol_audit.subtype`; a snippet whose JSON is cut off is matched by the same
markers as text. Needs the coding sheet with snippets, which is not deposited.
"""
import argparse
import collections
import csv
import io
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "_enrich" / "scripts"))
import mc_protocol_audit as pa  # noqa: E402

csv.field_size_limit(1 << 30)
ap = argparse.ArgumentParser()
ap.add_argument("--dist", type=Path, required=True)
ap.add_argument("--out", type=Path, required=True)
args = ap.parse_args()


def tolerant(snippet: str, ct: str) -> str:
    s = pa.subtype(snippet.encode("utf-8"), ct)
    if s not in ("json_other", "other", "empty"):
        return s
    t = snippet
    if re.search(r'"jsonrpc"\s*:\s*"2\.0"', t) and re.search(r'"(serverInfo|protocolVersion)"\s*:', t) and '"result"' in t:
        return "mcp_handshake"
    if re.search(r'"type"\s*:\s*"[^"]*(eip-8004|registration-v1)', t, re.I):
        return "erc8004_card"
    if re.search(r'"name"\s*:', t) and re.search(r'"(skills|capabilities)"\s*:', t) and re.search(r'"(url|protocolVersion|defaultInputModes|version)"\s*:', t):
        return "a2a_card"
    if "oasf" in t.lower():
        return "oasf_descriptor"
    return s


kind = lambda s: "operational" if s in pa.OPERATIONAL else "static" if s in pa.STATIC else "other"
internal = {r["idx"]: r for r in csv.DictReader(open(ROOT / "_enrich" / "coding" / "coding_sheet.csv", encoding="utf-8-sig"))}
z = zipfile.ZipFile(args.dist / "coding.zip")
rd = lambda n: list(csv.DictReader(io.StringIO(z.read(n).decode("utf-8"))))
dep = {r["idx"]: r for r in rd("coding_sheet.csv")}
samp = {r["endpoint_group"]: r for r in rd("sample.csv")}
c1 = {r["endpoint_group"]: r["label"] for r in rd("coder_1.csv")}
cons = {r["endpoint_group"]: r["consensus"] for r in rd("consensus.csv")}
assert set(internal) == set(dep)
rows, tab = [], collections.Counter()
for idx, d in sorted(dep.items(), key=lambda kv: int(kv[0])):
    i = internal[idx]
    assert (i["http_status"], i["body_len"]) == (d["http_status"], d["body_len"]), idx
    st = tolerant(i["body_snippet"] or "", i["content_type"] or "")
    eg = d["endpoint_group"]
    rows.append((idx, eg, d["host_group"], st, kind(st)))
    human = cons.get(eg, c1[eg])
    tab[(samp[eg]["stratum"], human, kind(st), st)] += 1
args.out.mkdir(parents=True, exist_ok=True)
with (args.out / "coding_subtypes.csv").open("w", encoding="utf-8", newline="") as fh:
    w = csv.writer(fh, lineterminator="\n")
    w.writerow(["idx", "endpoint_group", "host_group", "subtype", "kind"])
    w.writerows(rows)
print("stratum / human / kind / subtype -> n")
for k, n in sorted(tab.items()):
    print("  ", k, n)
