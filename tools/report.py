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


def path_total(construction, path):
    steps = [get(construction, step) for step in ("setup", "trigger", path)]
    return sum(s["weight"] for s in steps), steps


rows = []
for label, cons, note in [
    ("GSR fixed template", "GSR fixed template", "Wang's TXHASH vault on 0xC2"),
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
tight, tightest = max((v / (10_000 * (50 + w)), f"{m['construction']}, {m['step']}") for m in M
                      for v, w, c2 in zip(m["varops_inputs"], m["witness_sizes"], m["spends_0xc2"]) if c2)
out.append(f"Under a per-input budget of 10,000 × (50 + witness bytes), the tightest input uses {100 * tight:.1f}% ({tightest}).\n")
out.append("| Construction | Step | Shape | WU | Varops | Budget | Share |")
out.append("|---|---|---|---:|---:|---:|---:|")
seen = set()
SERIES = ("GSR merge", "GSR paired")   # tabulated by coin count below
for m in M:
    key = (m["construction"], m["step"], m["shape"])
    if key in seen or (m["step"] == "setup" and m["construction"] != "GSR full"):
        continue
    if m["construction"] in SERIES and m["step"] in ("trigger", "recover", "withdraw"):
        continue
    seen.add(key)
    share = f"{100 * m['budget_share']:.1f}%" if m["budget"] else "–"
    budget = f"{m['budget']:,}" if m["budget"] else "–"
    cons = "any (P2TR key path)" if m["step"] == "setup" else m["construction"]
    out.append(f"| {cons} | {m['step']} | {m['shape']} | {m['weight']:,} | {m['varops']:,} | {budget} | {share} |")


def series(construction, step):
    """{n: measurement} keyed by input count."""
    return {int(m["shape"].split("/")[0]): m for m in M if m["construction"] == construction and m["step"] == step}


mt, pt = series("GSR merge", "trigger"), series("GSR paired", "trigger")
mr, pr = series("GSR merge", "recover"), series("GSR paired", "recover")
mw, pw = get("GSR merge", "withdraw"), series("GSR paired", "withdraw")
single = get("GSR merge (single-coin leaf)", "trigger")
single_rec = get("GSR merge (single-coin leaf)", "recover")
merge_rows = []
for n in sorted(mt):
    # A merge vault moves or recovers one coin with its single-coin leaves.
    merged_move = (single if n == 1 else mt[n])["weight"] + mw["weight"]
    paired_move = pt[n]["weight"] + pw[n]["weight"]
    merged_rec = (single_rec if n == 1 else mr[n])["weight"]
    merge_rows.append((n, merged_move, paired_move, merged_rec, pr[n]["weight"],
                       mt[n]["budget_share"], mr[n]["budget_share"]))

out.append("\n## Merging n vault coins (bounded same-vault merge, bound 16)\n")
out.append("Every step pays its fee from inside (1 output per merge, n per paired batch). "
           "\"To a destination\" is trigger + withdraw. Recovery uses the watchtower-key leaves. "
           "For n = 1 the merge vault uses its single-coin leaves, one tree level deeper than in the "
           "plain vault; the budget shares are those of the merge leaves.\n")
out.append("| n | To a destination: merged | paired | saving | Recovery: merged | paired | saving | Merge trigger budget share | Merge recovery budget share |")
out.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
for n, mm, pm, mrw, prw, ts, rs in merge_rows:
    out.append(f"| {n} | {mm:,} | {pm:,} | {100 * (pm - mm) / pm:.0f}% | {mrw:,} | {prw:,} | "
               f"{100 * (prw - mrw) / prw:.0f}% | {100 * ts:.1f}% | {100 * rs:.1f}% |")
lo, hi = min(mt), max(mt)
per_coin = lambda s: (s[hi]["weight"] - s[lo]["weight"]) / (hi - lo)  # noqa: E731
out.append(f"\nPer extra coin: merged trigger {per_coin(mt):.0f} WU, paired trigger {per_coin(pt):.0f} WU, "
           f"paired withdraw {per_coin(pw):.0f} WU (merged withdraw stays {mw['weight']} WU); "
           f"merged recovery {per_coin(mr):.0f} WU, paired recovery {per_coin(pr):.0f} WU. "
           f"Single-coin trigger from a merge vault: {single['weight']} WU (the extra leaves add one tree level).\n")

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
