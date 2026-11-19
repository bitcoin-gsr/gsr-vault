## Full-path weight next to Wang 2026

Setup + trigger + hot (or cold) spend, in WU. Wang's shapes: setup 1/1, trigger 2/2, hot and cold 2/1; the last GSR row uses 1/1 for every step, paying fees from the vault and the unvault output.

| Construction | Hot | Cold | Note |
|---|---:|---:|---|
| **GSR full, fees from inside** | 1,790 | 1,774 | 1/1 shapes |
| CTV | 2,064 | 1,990 | Wang 2026 |
| TXHASH | 2,074 | 2,008 | Wang 2026 |
| **GSR fixed template** | 2,082 | 2,022 | Wang's TXHASH vault on 0xC2 |
| Presigned | 2,139 | 2,138 | Wang 2026 |
| APOAS | 2,139 | 2,138 | Wang 2026 |
| CCV | 2,186 | 2,177 | Wang 2026 |
| **GSR full** | 2,254 | 2,270 | all features |
| CAT (Purrfect) | 3,011 | 2,888 | Wang 2026 |

## Per-transaction measurements

Varops are exact, from the node's interpreter (`tools/varops_meter`). Budget is the transaction's BIP 440 budget: 10,000 × the weight of its participating inputs and shared data, less 500,000 per 0xC2 script-path input. Key-path fee inputs fund nothing.

| Construction | Step | Shape | WU | Varops | Budget | Share |
|---|---|---|---:|---:|---:|---:|
| GSR fixed template | trigger | 2/2 | 859 | 21,840 | 5,790,000 | 0.4% |
| GSR fixed template | hot | 2/1 | 779 | 510,138 | 4,990,000 | 10.2% |
| GSR fixed template | cold | 2/1 | 719 | 20,264 | 4,390,000 | 0.5% |
| any (P2TR key path) | setup | 1/1 | 444 | 0 | – | – |
| GSR full | trigger | 2/2 | 1,073 | 1,570,380 | 7,930,000 | 19.8% |
| GSR full | hot | 2/1 | 737 | 530,806 | 4,570,000 | 11.6% |
| GSR full | cold | 2/1 | 753 | 12,022 | 4,730,000 | 0.3% |
| GSR full (self-funded) | trigger | 1/1 | 671 | 1,570,380 | 6,210,000 | 25.3% |
| GSR full (self-funded) | hot | 1/1 | 675 | 1,040,868 | 6,250,000 | 16.7% |
| GSR full (self-funded) | cold | 1/1 | 659 | 522,084 | 6,090,000 | 8.6% |
| GSR full | vault recovery | 2/1 | 785 | 12,022 | 5,050,000 | 0.2% |
| GSR full | vault recovery, fee inside | 1/1 | 659 | 522,084 | 6,090,000 | 8.6% |
| GSR full (partial) | trigger | 2/3 | 1,304 | 1,592,474 | 10,240,000 | 15.6% |
| GSR full (partial) | trigger self-funded | 1/2 | 902 | 1,592,474 | 8,520,000 | 18.7% |
| GSR full (batch) | trigger | 3/3 | 1,702 | 3,140,760 | 13,720,000 | 22.9% |
| GSR rate-limited wallet | spend | 1/2 | 876 | 2,107,042 | 8,260,000 | 25.5% |
| GSR rate-limited wallet | new period | 1/2 | 936 | 2,123,790 | 8,860,000 | 24.0% |
| GSR rate-limited wallet | recover | 1/1 | 627 | 522,084 | 5,770,000 | 9.0% |
| GSR merge | recover keyless | 4/2 | 1,894 | 739,128 | 15,140,000 | 4.9% |
| GSR merge (single-coin leaf) | trigger | 1/1 | 703 | 1,570,380 | 6,530,000 | 24.0% |
| GSR merge (single-coin leaf) | recover | 1/1 | 691 | 522,084 | 6,410,000 | 8.1% |

## Merging n vault coins (bounded same-vault merge, bound 16)

Every step pays its fee from inside (1 output per merge, n per paired batch). "To a destination" is trigger + withdraw. Recovery uses the watchtower-key leaves. For n = 1 the merge vault uses its single-coin leaves, one tree level deeper than in the plain vault; the budget shares are those of the merge leaves.

| n | To a destination: merged | paired | saving | Recovery: merged | paired | saving | Merge trigger budget share | Merge recovery budget share |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1,378 | 1,346 | -2% | 691 | 659 | -5% | 23.9% | 10.3% |
| 2 | 2,035 | 2,608 | 22% | 1,276 | 1,276 | 0% | 28.2% | 12.4% |
| 4 | 3,181 | 5,132 | 38% | 2,338 | 2,510 | 7% | 31.3% | 14.2% |
| 8 | 5,473 | 10,180 | 46% | 4,462 | 4,978 | 10% | 33.8% | 16.0% |
| 16 | 10,057 | 20,276 | 50% | 8,710 | 9,914 | 12% | 36.6% | 18.6% |

Per extra coin: merged trigger 573 WU, paired trigger 629 WU, paired withdraw 633 WU (merged withdraw stays 675 WU); merged recovery 531 WU, paired recovery 617 WU. Single-coin trigger from a merge vault: 703 WU (the extra leaves add one tree level).


## Must-reject cases (all rejected by the node unless marked)

| Case | Node result |
|---|---|
| fixed trigger: unvault amount -1 | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: change to another script | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: extra output | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: fee input sequence changed | Script evaluated without error but finished with a false/empty top stack element |
| fixed hot spend before the delay | non-BIP68-final |
| fixed cold spend elsewhere | Script evaluated without error but finished with a false/empty top stack element |
| trigger before the vault output is COOLDOWN blocks old | non-BIP68-final |
| trigger: unvault output carries another destination than the witness | Script failed an OP_EQUALVERIFY operation |
| trigger: not signed by the hot key | Invalid Schnorr signature |
| withdraw before the delay | non-BIP68-final |
| withdraw to another address than the one fixed at trigger | Script failed an OP_EQUALVERIFY operation |
| keyless withdraw takes 1 sat from the unvault output | Script evaluated without error but finished with a false/empty top stack element |
| recovery elsewhere | Script failed an OP_EQUALVERIFY operation |
| keyless recovery skims max_fee to a third party's output | Script evaluated without error but finished with a false/empty top stack element |
| trigger fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| withdraw fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| withdraw fee from inside without the hot key | Invalid Schnorr signature |
| recovery fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| recovery fee from inside without the watchtower key | Invalid Schnorr signature |
| keyless recovery paying its fee from inside | Script evaluated without error but finished with a false/empty top stack element |
| vault recovery elsewhere | Script failed an OP_EQUALVERIFY operation |
| partial: a fourth output drains the revault by max_fee + 1 | Script evaluated without error but finished with a false/empty top stack element |
| partial: remainder to another script | Script failed an OP_EQUALVERIFY operation |
| partial: revault not at index i + input count | Script failed an OP_EQUALVERIFY operation |
| chained partial trigger on a fresh revault (before the cooldown) | non-BIP68-final |
| half-spend: two vault inputs, one output (input 1 has no paired output) | OP_TX selection outside the transaction, or transaction context unavailable |
| half-spend: input 1's paired output is not its unvault output | Script failed an OP_EQUALVERIFY operation |
| negative control: half-spend against output-0 pairing | ACCEPTED, fee 0.10000000 BTC (half the funds) |
| wallet: one spend of X + 1 | Script failed an OP_VERIFY operation |
| wallet: successor resets the spent counter | Script failed an OP_EQUALVERIFY operation |
| wallet: second spend in the period exceeds X | Script failed an OP_VERIFY operation |
| wallet: new period from an output younger than P | non-BIP68-final |
| wallet: new period with nLockTime before start + P | Script failed an OP_VERIFY operation |
| wallet: new period with a time-based locktime | Script failed an OP_VERIFY operation |
| wallet: new period with a final sequence (locktime unenforced) | Locktime requirement not satisfied |
| wallet: new period spends X + 1 | Script failed an OP_VERIFY operation |
| wallet: chained new period spending a second idle period at once | non-BIP68-final |
| wallet: spend in the new period above X | Script failed an OP_VERIFY operation |
| wallet: recovery elsewhere | Script failed an OP_EQUALVERIFY operation |
| wallet: recovery without the watchtower key | Invalid Schnorr signature |
| merge trigger before the coins are COOLDOWN blocks old | non-BIP68-final |
| merge trigger: output below the group total less max_fee | Script evaluated without error but finished with a false/empty top stack element |
| merge trigger: output carries another destination than the witness | Script failed an OP_EQUALVERIFY operation |
| merge trigger: not signed by the hot key | Invalid Schnorr signature |
| merge trigger: extra witness item (shifts the scan's stack base) | Script failed an OP_EQUALVERIFY operation |
| merge trigger: anchor m at the fee input, not a group member | Script failed an OP_EQUALVERIFY operation |
| merge trigger: a relayer pads m with a zero byte (same txid, heavier) | Script failed an OP_EQUALVERIFY operation |
| merge trigger: members carry different destinations | Script failed an OP_EQUALVERIFY operation |
| merge trigger: anchor runs the single-coin trigger, output below the total less max_fee | Script evaluated without error but finished with a false/empty top stack element |
| merge trigger: anchor m beyond the last input | OP_TX selection outside the transaction, or transaction context unavailable |
| merge recovery (keyless): 1 sat short of the group total | Script evaluated without error but finished with a false/empty top stack element |
| merge recovery: member 0 recovers alone into output 0, the merge cannot count it twice | Script evaluated without error but finished with a false/empty top stack element |
| merge recovery fee from inside without the watchtower key | Invalid Schnorr signature |
| merge recovery (keyless) to another script than the recovery address | Script failed an OP_EQUALVERIFY operation |
| merge recovery: each member anchors its own output holding one coin | Script evaluated without error but finished with a false/empty top stack element |
| merge recovery (keyless): extra witness item | Script failed an OP_EQUALVERIFY operation |
| merge recovery fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| merge recovery (watchtower): extra witness item | Script failed an OP_EQUALVERIFY operation |
| merge output on another vault's paired output (anchor not a member) | Script failed an OP_EQUALVERIFY operation |
| two vaults with the same recovery address merge into one output | Script failed an OP_EQUALVERIFY operation |
| negative control: unanchored merge claims another vault's paired output | ACCEPTED, fee 0.10002000 BTC (the other vault's whole coin) |
| merge with 17 inputs, above the bound 16 | Script failed an OP_EQUALVERIFY operation |
