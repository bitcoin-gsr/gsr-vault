#!/usr/bin/env python3
"""Build results/table.md from results/measurements.json."""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
data = json.load(open(os.path.join(ROOT, "results", "measurements.json")))
M = data["measurements"]

# Wang 2026, Table 1: full hot / cold path (setup + trigger + hot or cold spend), WU.
WANG = [
    ("CTV", 2064, 1990),
    ("TXHASH", 2074, 2008),
    ("Presigned", 2139, 2138),
    ("APOAS", 2139, 2138),
    ("CCV", 2186, 2177),
    ("CAT (Purrfect)", 3011, 2888),
]


def get(construction, step):
    for m in M:
        if m["construction"] == construction and m["step"] == step:
            return m
    raise KeyError((construction, step))


def path_total(construction, path, setup_from=None):
    steps = [get(setup_from or construction, "setup"), get(construction, "trigger"), get(construction, path)]
    return sum(s["weight"] for s in steps), steps


rows = []
for label, cons, note in [
    ("GSR fixed template", "GSR fixed template", "CTV-like"),
    ("GSR indexed output", "GSR indexed output", "TXHASH-like"),
    ("GSR full", "GSR full", "all features"),
    ("GSR full, fees from inside", "GSR full (self-funded)", "1/1 shapes"),
]:
    hot, hs = path_total(cons, "hot")
    cold, cs = path_total(cons, "cold")
    rows.append((label, hot, cold, note, hs, cs))

out = []
out.append("## Full-path weight next to Wang 2026\n")
out.append("Setup + trigger + hot (or cold) spend, in WU. Wang's shapes: setup 1/1, trigger 2/2, hot and cold 2/1; "
           "the last GSR row uses 1/1 for every step, paying fees from the vault and the unvault output.\n")
out.append("| Construction | Hot | Cold | Note |")
out.append("|---|---:|---:|---|")
merged = [(n, h, c, "Wang 2026") for n, h, c in WANG] + [(n, h, c, note) for n, h, c, note, _hs, _cs in rows]
for n, h, c, note in sorted(merged, key=lambda r: r[1]):
    bold = "**" if n.startswith("GSR") else ""
    out.append(f"| {bold}{n}{bold} | {h:,} | {c:,} | {note} |")

out.append("\n## Per-transaction measurements\n")
out.append("Varops are exact, from the node's interpreter (`tools/varops_meter`). Budget is the transaction's "
           "BIP 440 budget: 10,000 × the weight of its participating inputs and shared data, less 500,000 per "
           "0xC2 script-path input. Key-path fee inputs fund nothing.\n")
out.append("| Construction | Step | Shape | WU | Varops | Budget | Share |")
out.append("|---|---|---|---:|---:|---:|---:|")
seen = set()
for m in M:
    key = (m["construction"], m["step"], m["shape"])
    if key in seen or (m["step"] == "setup" and m["construction"] != "GSR full"):
        continue
    seen.add(key)
    share = f"{100 * m['budget_share']:.1f}%" if m["budget"] else "–"
    budget = f"{m['budget']:,}" if m["budget"] else "–"
    cons = "any (P2TR key path)" if m["step"] == "setup" else m["construction"]
    out.append(f"| {cons} | {m['step']} | {m['shape']} | {m['weight']:,} | {m['varops']:,} | {budget} | {share} |")

out.append("\n## Must-reject cases (all rejected by the node unless marked)\n")
out.append("| Case | Node result |")
out.append("|---|---|")
for r in data["rejections"]:
    reason = r["reason"]
    m = re.search(r"\(([^)]*)\)", reason)
    short = reason if reason.startswith("ACCEPTED") else (m.group(1) if m else reason.split()[0])
    out.append(f"| {r['case']} | {short} |")

path = os.path.join(ROOT, "results", "table.md")
open(path, "w").write("\n".join(out) + "\n")
print(f"wrote {path}")
for n, h, c, note, hs, cs in rows:
    print(f"{n}: hot {h} ({'+'.join(str(s['weight']) for s in hs)}), cold {c} ({'+'.join(str(s['weight']) for s in cs)})")
