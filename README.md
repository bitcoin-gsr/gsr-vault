# GSR vault

A Bitcoin vault built from Tapleaf 0xC2 (GSR) opcodes, run on regtest against
jmoik/bitcoin `gsr` @ ad6c16f and measured on the transaction shapes of
[Wang 2026](https://github.com/Skyler-Cloud/Bitcoin-Vault-Comparison)
([summary](https://www.dci.mit.edu/posts/bitcoin-vault-comparison),
[bitcoindev thread](https://groups.google.com/g/bitcoindev/c/Tv4k9kK5KYA)).

- A template vault, the same construction as Wang's TXHASH vault, reproduces the
  report's numbers to within 14 WU.
- The full GSR vault costs 0.6% (hot) and 3.6% (cold) more than CCV. It can also pay fees
  from inside the vault, which CCV cannot.
- A merge variant spends up to 16 coins of one vault into one output, which halves the
  cost of moving 16 coins to one destination. Per extra coin it still costs 35% (trigger)
  and 33% (recovery) more than CCV's native merge, and 44% and 51% more than OP_VAULT's.
- All 111 must-reject cases are rejected by the node. No transaction uses more than
  38.0% of its varops budget.
- The leaves are written as named steps and scheduled with
  [gsr-tooling](https://github.com/bitcoin-gsr/gsr-tooling); see
  [TOOLING_FEEDBACK.md](TOOLING_FEEDBACK.md) for what that changed.

## How the vault works

```text
vault ──trigger (hot key, names destination d)──► unvault U(d) ──after 144 blocks──► d
  │                                                  │
  └──recover (any time)──► recovery address ◄────────┘ recover (before d is paid)
```

A stolen hot key buys the thief only a public, delayed withdrawal, which anyone can
redirect to the recovery address. The destination `d` is fixed at trigger, so a
watchtower can tell a thief's withdrawal from the owner's.

The vault output's tree is `{trigger, {partial, {recover, recover_fee}}}`. The unvault
output is `U(d) = P2TR(TAPTWEAK(K(d), r_U))` with `K(d) = N + sha256(d)·G`, where `N` is
the point whose x-coordinate is `sha256("")`, so that nobody knows its discrete
logarithm, and `r_U` the root of `{withdraw, {recover, {withdraw_fee, recover_fee}}}`.
So `d` lives in the unvault output's internal key.

The leaves are in [vault.gsr](vault.gsr). The trigger, without the bodies of its
functions:

```text
leaf trigger(hot:32 unvault_root:32 max_fee cooldown) # 112 B
  in d sig                                            # the witness
  out ok
  signed(sig $hot)
  after($cooldown)                                    # vault output >= 6 blocks old
  ain aout to = tx in.amount out.amount out.spk       # this input and the output at its index
  k = datatweak(d)                                    # K(d)
  u = p2tr(k $unvault_root)                           # scriptPubKey of U(d)
  = to u : EQUALVERIFY                                # the paired output is U(d)
  ok = fee_at_most(ain aout $max_fee)                 # in <= out + max_fee

withdraw     (19 B)   # keyless: after 144 blocks, the paired output pays d the whole amount
withdraw_fee (58 B)   # the same, signed by H, fee up to max_fee from inside
recover      (44 B)   # keyless: the paired output pays the recovery address the whole amount
recover_fee  (83 B)   # the same, signed by the watchtower key W, fee up to max_fee from inside
partial      (127 B)  # trigger part of the amount; output i + input_count revaults the rest
```

[gsrc.py](gsrc.py) turns this into Script: it inlines the functions, builds the OP_TX
selectors, lets `gsr schedule` choose the order of the steps and the stack moves, and
stores the results in [vault.lock.json](vault.lock.json). Every stored result is checked
again when it is used. The resulting instructions are in
[results/leaves.txt](results/leaves.txt).

- **Pairing.** Each vault input claims the output at its own index (a partial trigger
  also claims `i + input_count`). No two inputs can share an output, so a batched
  trigger cannot pay half its value to fees.
- **Fees.** Keyless leaves keep the whole amount, so anyone can recover but nobody can
  skim. Paying the fee from inside, up to `max_fee`, needs the hot key or the
  watchtower key. Fee inputs and change are always free.
- **Cooldown.** A vault output must be 6 blocks old before it can be triggered. A
  revault from a partial trigger therefore cannot be triggered again before the
  watchtower recovers it.

## Results next to Wang 2026

Setup + trigger + hot (or cold) spend, in WU, on Wang's shapes: setup 1/1, trigger 2/2
(vault and fee input; unvault and change), hot and cold 2/1. Wang's figures are copied
from the report.

| Construction | Hot | Cold | |
|---|---:|---:|---|
| CTV | 2,064 | 1,990 | Wang |
| TXHASH | 2,074 | 2,008 | Wang |
| **GSR fixed template** | **2,081** | **2,022** | Wang's TXHASH vault on 0xC2 |
| Presigned | 2,139 | 2,138 | Wang |
| APOAS | 2,139 | 2,138 | Wang |
| OP_VAULT (BIP 345) | 2,148 | 2,146 | computed from its reference scripts, not in Wang |
| CCV | 2,186 | 2,177 | Wang |
| **GSR full vault** | **2,199** | **2,256** | +0.6% / +3.6% over CCV |
| CAT (Purrfect) | 3,011 | 2,888 | Wang |

- **Calibration.** Wang's TXHASH vault is the report's CTV vault with each `OP_CTV` replaced by a
  TXHASH check. The GSR fixed template is the same construction. The gap, +7 WU hot and
  +14 WU cold, is the 7-byte longer template check (a 6-byte selector plus
  `OP_SHA256`), once on the hot path and twice on the cold path.
- **The gap to CCV.** Rebuilding Wang's shapes from the pymatt CCV vault scripts (not in
  this repository) gives the report's totals exactly, split as trigger 1,017, hot 725,
  cold 716. GSR pays +43 WU at trigger, where it computes the key tweaks CCV does inside
  the opcode, and +36 WU at
  recovery, 32 of them from a control block one level deeper. It saves 30 WU on the hot spend.
- **What the bytes buy.** The partial withdrawal forces a revault (TXHASH cannot), fees
  can come from inside, bounded by `max_fee` (CCV cannot), and the destination is fixed
  at trigger.
- **Fees from inside.** Paying every fee from the vault and the unvault output (1/1
  shapes, no fee inputs) costs 1,735 WU hot and 1,760 WU cold. That is a different
  shape from the table: a template vault could also drop its fee input, but only with a
  fee fixed at setup.

Every transaction with its WU, varops and budget share is in
[results/table.md](results/table.md).

## Merging coins

Several coins of one vault can be triggered or recovered into a single output. Every
coin of a vault has the same scriptPubKey, so each merging input sums the amounts of
all inputs at its own address and requires the merge output to hold that sum, less at
most `max_fee`. Three leaves do this: `merge_trigger`, `merge_recover` and
`merge_recover_fee`.

- **Anchor.** The merge output sits at index `m`, and input `m` must be a member of the
  group. That keeps the merge output off any other coin's paired output. Without the
  anchor (the negative control), a merge can claim another vault's paired output, and
  the node accepts a transaction that pays that coin's whole value as fees.
- **Bound.** Script has no loops, so the scan is 16 copies of one step, stored once as
  a macro. At most 16 inputs in all: 16 coins with the keyed leaves, 15 plus a fee input
  keyless.
- **Price.** The extra leaves put the single-coin leaves one tree level deeper:
  +32 WU per single-coin spend.

Moving n coins to one destination (trigger + withdraw) and recovering them, every step
paying its fee from inside, in WU:

| n coins | To d: merged | paired | Recovery: merged | paired |
|---:|---:|---:|---:|---:|
| 1 | 1,323 | 1,291 | 690 | 658 |
| 2 | 1,929 | 2,498 | 1,230 | 1,274 |
| 4 | 3,011 | 4,912 | 2,246 | 2,506 |
| 8 | 5,175 | 9,740 | 4,278 | 4,970 |
| 16 | 9,503 | 19,396 | 8,342 | 9,898 |

Per extra coin, against CCV and OP_VAULT (theirs computed from the reference scripts,
outside this repository, since no batch measurements are published):

| WU per extra coin | CCV | OP_VAULT | GSR merge |
|---|---:|---:|---:|
| merged trigger | 401 | 375 | 541 |
| merged recovery, keyless | 304 | 267 | 404 |

Each GSR merge input carries the destination tweak and the amount scan in its own
script, where CCV and OP_VAULT do both inside the opcode. What GSR cannot do without a
new primitive such as `OP_FORWARDAMOUNT` (a per-transaction amount tally): merge coins
of different contracts, which cannot recognise each other, or more coins than the
bound fixed at setup.

## Rate-limited wallet

A wallet that spends at most X sats per period of P blocks, using the same building
blocks. What may still be spent in the period lives in the output's internal key:
`N + sha256(left)·G`.

- **`spend`** (82 B, hot key): authenticates `left`, and requires the paired output to be
  the same wallet with `left` reduced by what leaves the wallet. The subtraction fails
  below zero.
- **`new_period`** (81 B, hot key): requires the input to be P blocks old, and the paired
  output to be the same wallet with X less what leaves now.
- **`recover`** (watchtower key): sends everything to the recovery address.

A new period needs P blocks without any spend, so at most X leaves in any P consecutive
blocks, per wallet UTXO. Deposits must go to the address with `left = X`: no leaf caps the
`left` a coin starts with. A spend costs 769 WU, a new period 796 WU, a recovery 626 WU.

## Tests and threat model

[test/feature_gsr_vault.py](test/feature_gsr_vault.py) runs every path on regtest and
checks 111 must-reject cases against the node: spends one block early (by BIP 68, and by
the leaf's CSV alone), wrong destinations, fees above `max_fee` or without the right key,
half-spends of every paired leaf (another output, too little in it, a larger second coin),
chained partial triggers, rate limits exceeded or wrong states claimed, merges that are
short, unanchored or over the bound, extra witness items. Two negative controls show what
the checks prevent: a trigger paired with output 0 instead of its own index accepts a
half-spend, and a merge without the anchor accepts the collision above. Every case and the
node's reject reason is in [results/table.md](results/table.md).
Of 90 mutants of [vault.gsr](vault.gsr), run by hand (checks dropped, delays and bounds
off by one, outputs and amounts read from index 0), the suite catches 87. The other three
drop the input count, the output count or the annex from the fixed template.

What each party can still do:

- **No key:** take nothing. Anyone can push a vault or unvault output to the recovery
  address, paying the fee themselves.
- **Hot-key thief:** `max_fee` once per vault UTXO, and once more for each cooldown the
  watchtower misses. Triggers to the thief's address are recovered within the delay.
- **Watchtower-key thief:** at most `max_fee` per UTXO, and only towards the recovery
  address.
- **Rate-limited wallet:** at most X per P blocks per UTXO.

## Varops

The varops figures are exact: [tools/varops_meter.cpp](tools/varops_meter.cpp) links the
node's interpreter and measures each input of the real transactions. The BIP 440 budget
never binds. A single-coin trigger (three 500k elliptic-curve operations) uses 20–26%
of its budget, and a 16-coin merge trigger 38.0%. Under a per-input budget of
(50 + witness bytes) × 10,000, as prototyped on the branch `gsr-perinput-budget` of
jmoik/bitcoin, every input still fits, the tightest, the wallet spend, at 77.1%.

## Reviewed and left as is

- **Designs measured by reviewers, not adopted.** They change the transaction shapes, who
  must sign, or what is known at setup. The largest: with the unvault root as the vault
  output's internal key, the full vault costs 2,168 / 2,225 WU, less than CCV on the hot
  path. Half of all roots are not valid keys, so setup must search for one. All options
  are in [TOOLING_FEEDBACK.md](TOOLING_FEEDBACK.md).
- **Small encodings:** a 4·4 macro tree for the merge loop (2 B, a gap in
  `gsr compress`), `partial` with its two outputs swapped (1 B), `gsr schedule --beam
  10000` (at most 1 B per piece).
- **Data tweak without a tag.** For d = tag‖tag‖N‖root, with tag = sha256("TapTweak"),
  `N + sha256(d)·G` is the taproot output key of (N, root). No leaf compares the two. A
  construction that does should add a tag.
- **Lock file.** Two compilations at once can drop each other's new entries, which are
  then computed again.

## Running

```bash
./run.sh
```

`run.sh` builds the meter, runs the regtest suite and writes `results/`. It expects a
jmoik/bitcoin `gsr` @ ad6c16f checkout at `$GSR_ROOT/bitcoin` and its build at
`$GSR_ROOT/build/bitcoin` (default `GSR_ROOT`: `../gsr-stark-verifier`), and the `gsr`
binary of gsr-tooling @ 9491f6f at `$GSR` (default
`../gsr-tooling/target/release/gsr`). The deployment is activated on regtest with
`-vbparams=tapleaf_0xc2:0:3999999999`.

```text
vault.gsr                    leaves, as named steps
gsrc.py                      vault.gsr -> Script, with gsr schedule, compress and check
vault.lock.json              scheduled and compressed pieces
gsr_vault.py                 constructions: trees, keys, constants
test/feature_gsr_vault.py    regtest suite: every path, every must-reject case, measurements
tools/varops_meter.cpp       exact per-input varops of a transaction
tools/build_meter.sh         builds the meter against the gsr static libraries
tools/report.py              results/measurements.json -> results/table.md
results/leaves.txt           the compiled leaves, one instruction per line
```
