# GSR vault

A Bitcoin vault written in Tapleaf 0xC2 Script: the Great Script Restoration (GSR, BIP 440
and 441) plus the OP_TX, OP_TWEAKADD and macro drafts that the GSR node implements. The same building blocks give a rate-limited wallet and a merge of
up to 16 coins. Everything runs on regtest against a GSR node and is measured on the
transaction shapes of the vault comparison
[Wang 2026](https://github.com/Skyler-Cloud/Bitcoin-Vault-Comparison)
([summary](https://www.dci.mit.edu/posts/bitcoin-vault-comparison),
[bitcoindev thread](https://groups.google.com/g/bitcoindev/c/Tv4k9kK5KYA)).

- The full vault costs 2,168 WU on the hot path and 2,225 WU on the cold path: 0.8% less
  and 2.2% more than CCV. It can also pay fees from inside the vault, which CCV cannot.
  With the merge leaves, which CCV has natively, it costs 0.6% and 3.7% more.
- Wang's TXHASH vault, rebuilt on GSR, matches the report's numbers to within 14 WU.
- Merging 16 coins into one output halves the cost of moving them to one destination. Per
  extra coin it costs 27–51% more than the native merges of CCV and OP_VAULT.
- The node rejects all 114 must-reject cases, and the tests catch 97 of 100 mutants of the
  leaves. No transaction uses more than 40.5% of its varops budget.

## How it works

```text
vault ──trigger (hot key, names destination d)──► unvault U(d) ──after 144 blocks──► d
  │                                                  │
  └──recover (any time)──► recovery address ◄────────┘ recover (before d is paid)
```

The hot key starts a withdrawal to a destination `d`. The coins then wait 144 blocks in
the unvault output, and until they reach `d` anyone can send them to the recovery
address. A thief with the hot key can only start a public, delayed withdrawal, and make
each step lose at most `max_fee` to fees. Because `d` is fixed at the trigger, a watchtower can tell
the owner's withdrawals from a thief's.

The vault output's tree is `{trigger, {partial, {recover, recover_fee}}}`, and the
unvault output's tree is `{withdraw, {recover, {withdraw_fee, recover_fee}}}`, with root
`r_U`. Two values sit in internal keys instead of in the scripts:

- **The destination.** The unvault output is `U(d) = P2TR(K(d), r_U)` with
  `K(d) = N + sha256(d)·G`. `N` is the point whose x-coordinate is `sha256("")`, so
  nobody knows its discrete logarithm.
- **The unvault root.** The vault output's internal key is `r_U`, and the triggers read
  it with OP_TX instead of pushing 32 bytes. `r_U` is a hash, so nobody knows its
  discrete logarithm either. Half of all hashes are not valid keys: setup lowers
  `max_fee` by the fewest sats that make `r_U` one (the tests' keys need none).

The leaves are in [vault.gsr](vault.gsr). The trigger, without the bodies of its
functions, and the sizes of the others:

```text
leaf trigger(hot:32 max_fee cooldown)                 # 81 B
  in d sig                                            # the witness
  out ok
  signed(sig $hot)
  after($cooldown)                                    # vault output >= 6 blocks old
  ain aout to r = tx in.amount out.amount out.spk internal_key
                                                      # this input and the output at its index
  k = datatweak(d)                                    # K(d)
  u = p2tr(k r)                                       # scriptPubKey of U(d)
  = to u : EQUALVERIFY                                # the paired output is U(d)
  ok = fee_at_most(ain aout $max_fee)                 # in <= out + max_fee

withdraw     (19 B)   # keyless: after 144 blocks, the paired output pays d the whole amount
withdraw_fee (58 B)   # the same, signed by the hot key, fee up to max_fee from inside
recover      (44 B)   # keyless: the paired output pays the recovery address the whole amount
recover_fee  (83 B)   # the same, signed by the watchtower key, fee up to max_fee from inside
partial      (96 B)   # trigger part of the amount; output i + input_count revaults the rest
                      # (i: the input's own index)
```

[gsrc.py](gsrc.py) compiles this to Script with
[gsr-tooling](https://github.com/bitcoin-gsr/gsr-tooling): `gsr schedule` chooses the
order of the steps and the stack moves. The results are kept in
[vault.lock.json](vault.lock.json) and checked again on every use, and the compiled
leaves are listed in [results/leaves.txt](results/leaves.txt).
[TOOLING_FEEDBACK.md](TOOLING_FEEDBACK.md) describes what the tool changed and lists the
designs and encodings that were measured but not adopted.

The single-coin vault leaves follow three rules:

- **Pairing.** Each vault input i claims output i (a partial trigger also claims output
  i + input_count). No two inputs can share an output, so a batched
  trigger cannot pay half its value to fees.
- **Fees.** Keyless leaves keep the whole amount, so anyone can recover and nobody can
  skim. Paying a fee from inside, up to `max_fee`, needs the hot key or the watchtower
  key. Fee inputs and change outputs are not constrained.
- **Cooldown.** A vault output must be 6 blocks old before it can be triggered, so the
  revault of a partial trigger gives the watchtower 6 blocks to recover it.

## Cost next to Wang 2026

The sum of setup, trigger and hot (or cold) spend, in WU, on Wang's shapes (inputs/outputs): setup
1/1, trigger 2/2 (vault and fee input; unvault and change), hot and cold 2/1. Wang's
figures are copied from the report.

| Construction | Hot | Cold | |
|---|---:|---:|---|
| CTV | 2,064 | 1,990 | Wang |
| TXHASH | 2,074 | 2,008 | Wang |
| **GSR fixed template** | **2,081** | **2,022** | Wang's TXHASH vault on 0xC2 |
| Presigned | 2,139 | 2,138 | Wang |
| APOAS | 2,139 | 2,138 | Wang |
| OP_VAULT (BIP 345) | 2,148 | 2,146 | computed from its reference scripts, not in Wang |
| **GSR full vault** | **2,168** | **2,225** | −0.8% / +2.2% against CCV |
| CCV | 2,186 | 2,177 | Wang |
| CAT (Purrfect) | 3,011 | 2,888 | Wang |

- **Calibration.** The GSR fixed template is Wang's TXHASH vault with each TXHASH check
  written as a 6-byte OP_TX selector plus `OP_SHA256`. Those 7 extra bytes, once on the
  hot path and twice on the cold path, are the whole gap: +7 WU hot, +14 WU cold.
- **The gap to CCV.** Wang's CCV shapes, rebuilt from the pymatt vault scripts (not in
  this repository), give the report's totals exactly, split as trigger 1,017, hot 725,
  cold 716 WU. GSR pays +12 WU at the trigger, where it computes the key tweaks that CCV does
  inside the opcode, and +36 WU at recovery, 32 of them for a control block one level
  deeper. It saves 30 WU on the hot spend. With the merge leaves the GSR vault
  costs 2,200 / 2,257 WU.
- **What the bytes buy.** A partial withdrawal that must revault the rest (TXHASH cannot
  enforce this), fees from inside up to `max_fee` (CCV cannot), and a destination fixed
  at the trigger.
- **Fees from inside.** With every fee paid from the vault and unvault outputs (1/1
  shapes, no fee inputs) the paths cost 1,704 WU hot and 1,729 WU cold. A template vault
  could also drop its fee input, but only with a fee fixed at setup.

Every transaction with its WU, varops and budget share is in
[results/table.md](results/table.md).

## Merging coins

Several coins of one vault can be triggered or recovered into a single output, with the
leaves `merge_trigger`, `merge_recover` and `merge_recover_fee`. All coins of a vault
have the same scriptPubKey, so each merging input adds up the amounts of all inputs at
its own address and requires the merge output to hold that sum, less at most `max_fee`
(nothing less for the keyless leaf).

- **Anchor.** The merge output sits at index `m`, and input `m` must belong to the
  group, so the merge output can never be another coin's paired output. A test leaf
  without the anchor shows why: the node accepts a merge that claims another
  vault's paired output and pays that coin's whole value as fees.
- **Bound.** Script has no loops, so the scan is 16 copies of one step, stored once as a
  macro. At most 16 inputs in all: 16 coins with the keyed leaves, 15 plus a fee input
  keyless.
- **Price.** The extra leaves put the single-coin leaves one tree level deeper: +32 WU
  per single-coin spend.

Moving n coins to one destination (trigger and withdraw) and recovering them, every step
paying its fee from inside, in WU:

| n coins | To d: merged | paired | Recovery: merged | paired |
|---:|---:|---:|---:|---:|
| 1 | 1,292 | 1,260 | 690 | 658 |
| 2 | 1,867 | 2,436 | 1,230 | 1,274 |
| 4 | 2,887 | 4,788 | 2,246 | 2,506 |
| 8 | 4,927 | 9,492 | 4,278 | 4,970 |
| 16 | 9,007 | 18,900 | 8,342 | 9,898 |

Per extra coin, against CCV and OP_VAULT (theirs computed from their reference scripts,
outside this repository, since no batch measurements are published):

| WU per extra coin | CCV | OP_VAULT | GSR merge |
|---|---:|---:|---:|
| merged trigger | 401 | 375 | 510 |
| merged recovery, keyless | 304 | 267 | 404 |

The keyless figure comes from the measured 4/2 recovery (1,828 WU): three merge inputs of
404 WU each, plus the fee input and the outputs.

Each GSR merge input does the amount scan in its own script, and each merge trigger input
also the destination tweak, where CCV and OP_VAULT do both inside the opcode. Without a new primitive, such as a
per-transaction amount tally, GSR cannot merge coins of different contracts (they cannot
recognise each other), or more coins than the bound fixed at setup unless the group is
alone in the transaction (then OP_TX's total input amount would do).

## Rate-limited wallet

A wallet that spends at most X sats per P blocks. What is left to spend in the current
period lives in the output's internal key, `N + sha256(left)·G`.

- **`spend`** (82 B, hot key) authenticates `left` and requires the paired output to be
  the same wallet, with `left` reduced by what leaves the wallet. The subtraction fails
  below zero.
- **`new_period`** (81 B, hot key) requires the input to be P blocks old, and the paired
  output to be the same wallet with X less what leaves now.
- **`recover`** (watchtower key) sends the coin, less a fee of at most `max_fee`, to the
  recovery address.

A new period needs P blocks without a spend, so at most X leaves each wallet UTXO in any
P consecutive blocks. Deposits must go to the address with `left = X`: no leaf caps the
`left` a coin starts with. A spend costs 769 WU, a new period 796 WU, a recovery 626 WU.

## Security

[test/feature_gsr_vault.py](test/feature_gsr_vault.py) runs every path on regtest and
checks 114 must-reject cases against the node: spends one block early (by BIP 68, and by
the leaf's CSV alone), wrong destinations, fees above `max_fee` or without the right key,
half-spends of every paired leaf, chained partial triggers, exceeded rate limits, wrong
wallet states, merges that are short, unanchored or over the bound, and extra witness
items. Two negative controls show what the checks prevent: a trigger paired with output
0 instead of its own index accepts a half-spend, and a merge without the anchor accepts
the collision above. Each case and the node's reject reason is in
[results/table.md](results/table.md).

[tools/mutate.py](tools/mutate.py) runs the tests on 100 mutants of
[vault.gsr](vault.gsr): checks dropped, delays and bounds off by one, outputs and amounts
read from index 0. The tests catch 97. The other three drop the input count, the output
count or the annex from the fixed template. The tests miss them because they cannot change
the input or output count without also changing the hashed sequences or outputs, and the
node's relay policy rejects any transaction with an annex.

What each party can still do:

- **No key:** take nothing. Anyone can push a vault or unvault output to the recovery
  address, paying the fee themselves.
- **Hot-key thief:** can move a vault UTXO only to an unvault output, which the
  watchtower recovers within the delay. It can make each vault UTXO lose up to `max_fee`
  to fees at the trigger, again at `withdraw_fee` if the unvault output is not recovered
  (also by racing the owner's own keyless withdrawal), and again per partial trigger
  after each cooldown the watchtower misses.
- **Watchtower-key thief:** at most `max_fee` per UTXO, and only towards the recovery
  address.
- **Rate-limited wallet:** at most X per P blocks leaves each wallet UTXO. The other
  outputs of a spend are not constrained, so the hot key can put allowance into new
  wallet outputs (at `left = X`) and spend them later all at once: on average at most X
  per P blocks leaves the wallet, but not in every window.
- **Relayer:** can re-witness a keyless recovery of a coin of a vault with merge leaves, using
  `merge_recover`, `m` set to the coin's own index: same txid, 32 WU heavier (33 if the
  coin is not input 0).

## Varops

The varops figures are exact: [tools/varops_meter.cpp](tools/varops_meter.cpp) links the
node's interpreter and measures each input of the real transactions. The BIP 440 budget
never binds. Single-coin triggers (three elliptic-curve operations of 500k varops each) use 16–29%
of their budget, and a 16-coin merge trigger 40.5%. Under a per-input budget of
(50 + witness bytes) × 10,000, an alternative to BIP 440's transaction-wide budget, every
input still fits; the tightest, the wallet spend, uses 77.1%.

## Limitations

The data tweak has no tag. For d = tag‖tag‖N‖root, with tag = sha256("TapTweak"),
`N + sha256(d)·G` is the taproot output key of (N, root). No leaf here compares a
data-tweaked key with a taproot output key, but a construction that does should add a tag.

## Running

It needs the GSR node at jmoik/bitcoin ad6c16f, the `gsr` tool at
bitcoin-gsr/gsr-tooling 9491f6f, Python 3.10 or later, a C++20 compiler and Rust. The
node commit is on no branch, so it is fetched by its full hash.

```bash
git clone https://github.com/bitcoin-gsr/gsr-vault
mkdir gsr && git -C gsr init -q bitcoin
git -C gsr/bitcoin fetch --depth 1 https://github.com/jmoik/bitcoin ad6c16ff0214014023ff2a81504048a8850a1c1c
git -C gsr/bitcoin checkout -q FETCH_HEAD
cmake -S gsr/bitcoin -B gsr/build/bitcoin -DENABLE_WALLET=OFF -DENABLE_IPC=OFF -DBUILD_TESTS=OFF
cmake --build gsr/build/bitcoin -j 8
git clone https://github.com/bitcoin-gsr/gsr-tooling && git -C gsr-tooling checkout -q 9491f6f
cargo build --release --manifest-path gsr-tooling/Cargo.toml
GSR_ROOT=$PWD/gsr GSR=$PWD/gsr-tooling/target/release/gsr sh gsr-vault/run.sh
```

`run.sh` builds the varops meter, runs the regtest
suite with the deployment active (`-vbparams=tapleaf_0xc2:0:3999999999`) and writes
`results/`. `python3 gsr-vault/tools/mutate.py` runs the mutants, with the same
variables set.

```text
vault.gsr                    leaves, as named steps
gsrc.py                      vault.gsr -> Script, with gsr schedule, compress and check
vault.lock.json              scheduled and compressed pieces
gsr_vault.py                 constructions: trees, keys, constants
test/feature_gsr_vault.py    regtest suite: every path, every must-reject case, measurements
tools/varops_meter.cpp       exact per-input varops of a transaction
tools/build_meter.sh         builds the meter against the node's static libraries
tools/report.py              results/measurements.json -> results/table.md
tools/mutate.py              runs the tests on mutants of vault.gsr
results/leaves.txt           the compiled leaves, one instruction per line
```
