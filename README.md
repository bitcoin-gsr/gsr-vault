# GSR vault

A Bitcoin vault built from Tapleaf 0xC2 (GSR) opcodes, run on regtest against
jmoik/bitcoin `gsr` @ ad6c16f and measured on the transaction shapes of
[Wang 2026](https://github.com/Skyler-Cloud/Bitcoin-Vault-Comparison)
([summary](https://www.dci.mit.edu/posts/bitcoin-vault-comparison),
[bitcoindev thread](https://groups.google.com/g/bitcoindev/c/Tv4k9kK5KYA)).

- A template vault, the same construction as Wang's TXHASH vault, reproduces the
  report's numbers to within 14 WU.
- The full GSR vault costs 3.1% (hot) and 4.3% (cold) more than CCV. For that it
  forces a revault on partial withdrawals and can pay fees from inside the vault, which
  CCV cannot.
- A merge variant spends up to 16 coins of one vault into one output, which halves the
  cost of moving 16 coins to one destination. Per extra coin it still costs 43% more
  than CCV's native merge and 53% more than OP_VAULT's.
- All 60 must-reject cases are rejected by the node. No transaction uses more than
  36.6% of its varops budget.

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
output is `U(d) = P2TR(TAPTWEAK(DATATWEAK(N, d), r_U))`, where `N` is the NUMS point and
`r_U` the root of `{withdraw, {recover, {withdraw_fee, recover_fee}}}`. So `d` lives in
the unvault output's internal key. `PAIR` is the OP_TX selector `00 00 00 11 04 03`: the
current input's amount, then the amount and scriptPubKey of the output at the same index.

```text
trigger  (125 B)  # witness: <d> <sig>
  <H> OP_CHECKSIGVERIFY <6> OP_CSV OP_DROP                                           # hot key; vault output >= 6 blocks old
  <00 00 20 00 00 00> OP_TX OP_TUCK OP_SWAP OP_CAT OP_SHA256 OP_SWAP OP_TWEAKADD   # K = DATATWEAK(N, d)
  OP_DUP <r_U> OP_CAT TAG(TapTweak) OP_SWAP OP_CAT OP_SHA256 OP_SWAP OP_TWEAKADD     # Q = TAPTWEAK(K, r_U)
  <5120> OP_SWAP OP_CAT                                                              # scriptPubKey of U(d)
  <PAIR> OP_TX 3 OP_ROLL OP_EQUALVERIFY                                              # the paired output is U(d)
  <max_fee> OP_ADD OP_LESSTHANOREQUAL                                                # in <= out + max_fee

withdraw     (61 B)   # keyless: after 144 blocks, the paired output pays d the whole amount
withdraw_fee (100 B)  # the same, signed by H, fee up to max_fee from inside
recover      (45 B)   # keyless: the paired output pays the recovery address the whole amount
recover_fee  (84 B)   # the same, signed by the watchtower key W, fee up to max_fee from inside
partial      (152 B)  # trigger part of the amount; output i + input_count revaults the rest
```

- **Pairing.** Each vault input claims the output at its own index (a partial trigger
  also claims `i + input_count`). No two inputs can share an output, so a batched
  trigger cannot pay half its value to fees.
- **Fees.** Keyless leaves keep the whole amount, so anyone can recover but nobody can
  skim. Paying the fee from inside, up to `max_fee`, needs the hot key or the
  watchtower key. Fee inputs and change are always free.
- **Cooldown.** A vault output must be 6 blocks old before it can be triggered. A
  revault from a partial trigger therefore cannot be triggered again before the
  watchtower recovers it.

Scripts: [gsr_vault.py](gsr_vault.py). Tests: [test/feature_gsr_vault.py](test/feature_gsr_vault.py).

## Results next to Wang 2026

Setup + trigger + hot (or cold) spend, in WU, on Wang's shapes: setup 1/1, trigger 2/2
(vault and fee input; unvault and change), hot and cold 2/1. Wang's figures are copied
from the report.

| Construction | Hot | Cold | |
|---|---:|---:|---|
| CTV | 2,064 | 1,990 | Wang |
| TXHASH | 2,074 | 2,008 | Wang |
| **GSR fixed template** | **2,082** | **2,022** | Wang's TXHASH vault on 0xC2 |
| Presigned | 2,139 | 2,138 | Wang |
| APOAS | 2,139 | 2,138 | Wang |
| OP_VAULT (BIP 345) | 2,148 | 2,146 | computed from its reference scripts, not in Wang |
| CCV | 2,186 | 2,177 | Wang |
| **GSR full vault** | **2,254** | **2,270** | +3.1% / +4.3% over CCV |
| CAT (Purrfect) | 3,011 | 2,888 | Wang |

- **Calibration.** Wang's TXHASH vault is the report's CTV vault with each `OP_CTV` replaced by a
  TXHASH check. The GSR fixed template is the same construction. The gap, +8 WU hot and
  +14 WU cold, is the 7-byte longer template check (a 6-byte selector plus
  `OP_SHA256`), once on the hot path and twice on the cold path.
- **The gap to CCV.** Rebuilding Wang's shapes from the pymatt CCV vault scripts gives
  the report's totals exactly, split as trigger 1,017, hot 725, cold 716. GSR pays +56 WU at
  trigger, mostly the 71-byte fragment that computes the key tweaks CCV does inside the
  opcode, and +37 WU at recovery, from a control block one level deeper.
- **What the bytes buy.** The partial withdrawal forces a revault (TXHASH cannot), fees
  can come from inside, bounded by `max_fee` (CCV cannot), and the destination is fixed
  at trigger.
- **Fees from inside.** Paying every fee from the vault and the unvault output (1/1
  shapes, no fee inputs) costs 1,790 WU hot and 1,774 WU cold. That is a different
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
| 1 | 1,378 | 1,346 | 691 | 659 |
| 2 | 2,035 | 2,608 | 1,276 | 1,276 |
| 4 | 3,181 | 5,132 | 2,338 | 2,510 |
| 8 | 5,473 | 10,180 | 4,462 | 4,978 |
| 16 | 10,057 | 20,276 | 8,710 | 9,914 |

Per extra coin, against CCV and OP_VAULT (theirs computed from the reference scripts,
since no batch measurements are published):

| WU per extra coin | CCV | OP_VAULT | GSR merge |
|---|---:|---:|---:|
| merged trigger | 401 | 375 | 573 |
| merged recovery, keyless | 304 | 267 | 426 |

Each GSR merge input carries the destination tweak and the amount scan in its own
script, where CCV and OP_VAULT do both inside the opcode. What GSR cannot do without a
new primitive such as `OP_FORWARDAMOUNT` (a per-transaction amount tally): merge coins
of different contracts, which cannot recognise each other, or more coins than the
bound fixed at setup.

## Rate-limited wallet

A wallet that spends at most X sats per period of P blocks, using the same building
blocks. The state, the period's start height and the amount spent so far, lives in
the output's internal key: `DATATWEAK(N, sha256(start) || spent)`.

- **`spend`** (189 B, hot key): authenticates the state, requires
  `spent + withdrawn ≤ X`, and requires the paired output to be the same wallet with
  the new state.
- **`new_period`** (214 B, hot key): starts a period at nLockTime, at least P blocks
  after the last start, and requires the input to be P blocks old, so idle periods
  cannot be saved up and spent at once.
- **`recover`** (watchtower key): sends everything to the recovery address.

At most 2X can leave in any window of P blocks, per wallet UTXO. A spend costs 876 WU,
a new period 936 WU, a recovery 627 WU.

## Tests and threat model

[test/feature_gsr_vault.py](test/feature_gsr_vault.py) runs every path on regtest and
checks 60 must-reject cases against the node: premature spends, wrong destinations, fees
above `max_fee` or without the right key, half-spends, chained partial triggers, rate
limits exceeded, merges that are short, unanchored or over the bound. Two negative
controls show what the checks prevent: a trigger paired with output 0 instead of its
own index accepts a half-spend, and a merge without the anchor accepts the collision
above. Every case and the node's reject reason is in [results/table.md](results/table.md).

Two independent reviews of the scripts found holes in the first version (chained
partial triggers, saved-up rate-limit periods, a keyless fee anyone could skim) and a
malleable merge index; each is fixed and has a test. What each party can still do:

- **No key:** take nothing. Anyone can push a vault or unvault output to the recovery
  address, paying the fee themselves.
- **Hot-key thief:** at most `max_fee` per vault UTXO, per cooldown the watchtower
  misses. Triggers to the thief's address are recovered within the delay.
- **Watchtower-key thief:** at most `max_fee` per UTXO, and only towards the recovery
  address.
- **Rate-limited wallet:** at most 2X per P blocks per UTXO.

## Varops

The varops figures are exact: [tools/varops_meter.cpp](tools/varops_meter.cpp) links the
node's interpreter and measures each input of the real transactions. The BIP 440 budget
never binds. A single-coin trigger (three 500k elliptic-curve operations) uses 20–25%
of its budget, and a 16-coin merge trigger 36.6%. Under a per-input budget of
(50 + witness bytes) × 10,000, as prototyped on `gsr-perinput-budget`, every input still
fits, the tightest at 56%.

## Running

```bash
./run.sh
```

`run.sh` builds the meter, runs the regtest suite and writes `results/`. It expects a
jmoik/bitcoin `gsr` @ ad6c16f checkout at `$GSR_ROOT/bitcoin` and its build at
`$GSR_ROOT/build/bitcoin` (default `GSR_ROOT`: `../gsr-stark-verifier`). The deployment
is activated on regtest with `-vbparams=tapleaf_0xc2:0:3999999999`.

```text
gsr_vault.py                 leaf scripts
test/feature_gsr_vault.py    regtest suite: every path, every must-reject case, measurements
tools/varops_meter.cpp       exact per-input varops of a transaction
tools/build_meter.sh         builds the meter against the gsr static libraries
tools/report.py              results/measurements.json -> results/table.md
```
