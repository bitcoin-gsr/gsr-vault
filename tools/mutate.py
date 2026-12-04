#!/usr/bin/env python3
"""Runs the suite on mutants of vault.gsr: each check dropped or weakened, delays and bounds off by
one, fields read from the wrong input or output. A mutant should make some case fail.

  python3 tools/mutate.py [-j 4] [numbers ...]

Each mutant runs in its own copy of the project. Programs not in vault.lock.json are scheduled
again, so a full run takes some minutes. Needs what run.sh needs."""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GSR_ROOT = os.path.abspath(os.environ.get("GSR_ROOT", os.path.join(os.path.dirname(ROOT), "gsr-stark-verifier")))
GSR = os.path.abspath(os.environ.get("GSR", os.path.join(os.path.dirname(ROOT), "gsr-tooling", "target", "release", "gsr")))
SOURCE = open(os.path.join(ROOT, "vault.gsr")).read()
NOP = "EQUAL DROP"                   # takes two items and checks nothing
FEE = "$max_fee ADD ADD 0NOTEQUAL"   # fee_at_most that accepts any fee

M = []   # (label, block, old, new, edit of gsr_vault.py or None)


def m(block, old, new, label=None, py=None):
    M.append((label or f"{block}: {old} -> {new}", block, old, new, py))


def zero(line, fields, var):
    """Read the fields of `line` named by var from index 0 instead."""
    side = fields.split(".")[0]
    rest = line.replace(f"{var} ", "", 1).replace(f" {fields}", "")
    return f"zero = : 0\n  {var} = tx {side}[zero].{fields.split('.')[1]}\n  {rest}"


m("fn signed", "= sig : $key CHECKSIGVERIFY", f"= sig : $key {NOP}")
m("fn after", "$blocks CHECKSEQUENCEVERIFY DROP", f"$blocks 1 {NOP}")
m("fn fee_at_most", "$max_fee ADD", "$max_fee 1ADD ADD")
m("fn minimal", "= m same : EQUALVERIFY", f"= m same : {NOP}")
m("fn anchored", "= anchor my_spk : EQUALVERIFY", f"= anchor my_spk : {NOP}")
m("part pay_inputs", "same = s my_spk : EQUAL", "same = s my_spk : CAT SIZE 0NOTEQUAL NIP")
m("part pay_inputs", "left2 = left v : SUB", "left2 = left v : 0 MUL SUB")
m("part pay_inputs", "repeat $bound", "repeat 15")
m("part pay_inputs", "asm DEPTH 2 EQUAL NOTIF", "asm DEPTH 1 EQUAL NOTIF")
m("leaf template", "ok = t : SHA256 $hash EQUAL", "ok = t : SHA256 $hash 2DROP 1")

TEMPLATE = 'f"<III{len(sequences)}I", 2, 0, len(sequences), *sequences'
for field, py in [
    ("version", (TEMPLATE, 'f"<II{len(sequences)}I", 0, len(sequences), *sequences')),
    ("locktime", (TEMPLATE, 'f"<II{len(sequences)}I", 2, len(sequences), *sequences')),
    ("n_in", (TEMPLATE, 'f"<II{len(sequences)}I", 2, 0, *sequences')),
    ("in[*].sequence", (TEMPLATE, '"<III", 2, 0, len(sequences)')),
    ("n_out", ('struct.pack("<I", len(outputs)) + ', "")),
    ("out[*].amount", ("o.serialize() for", "o.serialize()[8:] for")),
    ("out[*].spk", ("o.serialize() for", "o.serialize()[:8] for")),
    ("index", ("bytes(5)", "bytes(1)")),
    ("annex", ("bytes(5)", "bytes(4)")),
]:
    m("leaf template", f" {field}", "", f"template without {field}", py)

m("leaf hot_key", "  signed(sig $hot)", f"  = sig : $hot {NOP}")
m("leaf hot_key", "$delay CHECKSEQUENCEVERIFY", "$delay 1SUB CHECKSEQUENCEVERIFY")

PAIRED = {   # leaf -> its OP_TX line with the current input and the paired output
    "recover(": "ain aout to = tx in.amount out.amount out.spk",
    "recover_fee": "ain aout to = tx in.amount out.amount out.spk",
    "withdraw(": "ain aout d key = tx in.amount out.amount out.spk internal_key",
    "withdraw_fee": "ain aout d key = tx in.amount out.amount out.spk internal_key",
    "trigger": "ain aout to r = tx in.amount out.amount out.spk internal_key",
    "partial": "n_in ain aout to i r = tx n_in in.amount out.amount out.spk index internal_key",
    "rl_spend": "ain aout to key root = tx in.amount out.amount out.spk internal_key root",
    "rl_new_period": "ain aout to root = tx in.amount out.amount out.spk root",
}
for leaf, line in PAIRED.items():
    b = "leaf " + leaf
    m(b, line, "zero = : 0\n  " + line.replace("out.amount out.spk", "out[zero].amount out[zero].spk"), f"{leaf}: output 0")
    m(b, line, zero(line, "out.amount", "aout"), f"{leaf}: amount of output 0")
    m(b, line, zero(line, "in.amount", "ain"), f"{leaf}: amount of input 0")
for leaf in ("recover(", "recover_fee", "merge_recover(", "merge_recover_fee"):
    m("leaf " + leaf, "= to : SHA256 $cold_hash EQUALVERIFY", f"= to : SHA256 $cold_hash {NOP}")
for leaf in ("recover_fee", "withdraw_fee", "trigger"):
    m("leaf " + leaf, "ok = fee_at_most(ain aout $max_fee)", f"ok = ain aout : {FEE}")
for leaf in ("recover(", "withdraw("):
    m("leaf " + leaf, "ok = ain aout : LESSTHANOREQUAL", "ok = ain aout : 1ADD LESSTHANOREQUAL")
for leaf in ("withdraw(", "withdraw_fee"):
    m("leaf " + leaf, "= k key : EQUALVERIFY", f"= k key : {NOP}")
    m("leaf " + leaf, "after($delay)", "= : $delay 1SUB CHECKSEQUENCEVERIFY DROP")
for leaf, key in (("recover_fee", "watch"), ("withdraw_fee", "hot"), ("trigger", "hot"), ("partial", "hot"),
                  ("merge_trigger", "hot"), ("merge_recover_fee", "watch"), ("rl_spend", "hot"), ("rl_new_period", "hot")):
    m("leaf " + leaf, f"signed(sig ${key})", f"= sig : ${key} {NOP}")
for leaf in ("trigger", "partial", "merge_trigger"):
    m("leaf " + leaf, "after($cooldown)", "= : $cooldown 1SUB CHECKSEQUENCEVERIFY DROP")
    m("leaf " + leaf, "= to u : EQUALVERIFY", f"= to u : {NOP}")
m("leaf partial", "j = n_in i : ADD", "j = n_in i : 0 MUL ADD")
m("leaf partial", "j = n_in i : ADD", "j = n_in i : SWAP 0 MUL ADD")
m("leaf partial", "= revault_spk my_spk : EQUALVERIFY", f"= revault_spk my_spk : {NOP}")
m("leaf partial", "total_out = aout revault : ADD", "total_out = aout revault : 0 MUL ADD")
m("leaf partial", "ok = fee_at_most(ain total_out $max_fee)", f"ok = ain total_out : {FEE}")
REVAULT = "my_spk revault revault_spk = tx in.spk out[j].amount out[j].spk"
m("leaf partial", REVAULT, "revault = tx out[n_in].amount\n  my_spk revault_spk = tx in.spk out[j].spk", "partial: revault amount of output n_in")
m("leaf partial", REVAULT, "revault_spk = tx out[n_in].spk\n  my_spk revault = tx in.spk out[j].amount", "partial: revault script of output n_in")
for leaf, n in (("merge_trigger", 3), ("merge_recover(", 1), ("merge_recover_fee", 2)):
    m("leaf " + leaf, f"asm DEPTH {n} EQUALVERIFY", "")
for leaf in ("merge_trigger", "merge_recover_fee"):
    m("leaf " + leaf, "cap = merged : $max_fee ADD", "cap = merged : $max_fee 1ADD ADD")
m("leaf merge_recover(", "cap to = anchored(m my_spk)", "cap0 to = anchored(m my_spk)\n  cap = cap0 : 1ADD")
m("leaf rl_spend", "= k key : EQUALVERIFY", f"= k key : {NOP}")
m("leaf rl_spend", "ok = next_spk to : EQUAL", "ok = next_spk to : 2DROP 1")
m("leaf rl_new_period", "= next_spk to : EQUALVERIFY", f"= next_spk to : {NOP}")
m("leaf rl_new_period", "$period CHECKSEQUENCEVERIFY", "$period 1SUB CHECKSEQUENCEVERIFY")
m("leaf rl_new_period", "limit = : $limit", "limit = : $limit 1ADD")
ANCHORED = "  minimal(m)\n  anchor merged to = tx in[m].spk out[m].amount out[m].spk\n  = anchor my_spk : EQUALVERIFY"
for leaf, call in (("merge_trigger", "merged to = anchored(m my_spk)"), ("merge_recover(", "cap to = anchored(m my_spk)"),
                   ("merge_recover_fee", "merged to = anchored(m my_spk)")):
    body = ANCHORED.replace("merged to", call.split(" =")[0])
    m("leaf " + leaf, call, body.replace("  minimal(m)\n", "").lstrip(), f"{leaf}: m not minimal")
    m("leaf " + leaf, call, body.replace("EQUALVERIFY", NOP).lstrip(), f"{leaf}: anchor not a member")
for leaf, line in (("rl_spend", "left2 = left ain aout : SUB SUB"), ("rl_new_period", "left = limit ain aout : SUB SUB")):
    m("leaf " + leaf, line, line.replace("SUB SUB", "SUB 0 MUL SUB"), f"{leaf}: spent amount ignored")
    m("leaf " + leaf, line, line.replace("ain aout : SUB SUB", "aout ain : TOALTSTACK ADD FROMALTSTACK SUB"),
      f"{leaf}: coins added raise what is left")


def block(header):
    i = SOURCE.index("\n" + header) + 1
    ends = [k for k in (SOURCE.find("\n" + w, i) for w in ("fn ", "leaf ", "part ", "# ---")) if k > 0]
    return i, min(ends, default=len(SOURCE))


def run(n, work):
    label, header, old, new, py = M[n]
    i, j = block(header)
    assert SOURCE[i:j].count(old) == 1, label
    d = os.path.join(work, str(n))
    shutil.copytree(ROOT, d, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    open(os.path.join(d, "vault.gsr"), "w").write(SOURCE[:i] + SOURCE[i:j].replace(old, new) + SOURCE[j:])
    if py:
        path = os.path.join(d, "gsr_vault.py")
        text = open(path).read()
        assert text.count(py[0]) == 1, label
        open(path, "w").write(text.replace(*py))
    r = subprocess.run([sys.executable, os.path.join(d, "test", "feature_gsr_vault.py"), f"--portseed={4000 + n}",
                        f"--configfile={GSR_ROOT}/build/bitcoin/test/config.ini", f"--tmpdir={d}/node"],
                       capture_output=True, text=True, env=dict(os.environ, GSR_ROOT=GSR_ROOT, GSR=GSR))
    if r.returncode == 0:
        return f"{n:3} SURVIVES  {label}"
    errors = re.findall(r"^\w*Error[^\n]*", r.stdout + r.stderr, re.M) or [f"exit {r.returncode}"]
    # Caught means a case of the suite failed; anything else is a broken run.
    kind = "caught  " if errors[-1].startswith("AssertionError") else "BROKEN  "
    return f"{n:3} {kind}  {label}\n      {errors[-1][:160]}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("numbers", type=int, nargs="*")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as work:
        with ThreadPoolExecutor(args.j) as ex:
            out = list(ex.map(lambda n: run(n, work), args.numbers or range(len(M))))
    print("\n".join(out))
    print(f"{sum('SURVIVES' in o for o in out)} of {len(out)} mutants survive, {sum('BROKEN' in o for o in out)} runs broken")
