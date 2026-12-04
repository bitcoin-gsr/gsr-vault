#!/usr/bin/env python3
"""GSR vaults on regtest (jmoik/bitcoin gsr @ ad6c16f, Tapleaf 0xC2).

A. Fixed template: every covenant step a template (Wang's TXHASH vault on 0xC2).
B. Full GSR vault: destination fixed at trigger, max_fee, partial
   withdrawal with revault, batching, half-spend rejection (with a negative control).
C. Rate-limited wallet: at most X sats per period.
D. Bounded same-vault merge: up to 16 coins into one output, against paired batching,
   with a negative control.

Every accepted transaction of a path is measured: weight, and the exact
varops per input with the transaction's budget (tools/varops_meter).
Results go to results/measurements.json.
"""

import copy
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
GSR_ROOT = os.environ.get("GSR_ROOT", os.path.join(os.path.dirname(PROJECT), "gsr-stark-verifier"))
sys.path.insert(0, os.path.join(GSR_ROOT, "bitcoin", "test", "functional"))
sys.path.insert(0, PROJECT)

from test_framework.blocktools import COINBASE_MATURITY  # noqa: E402
from test_framework.key import compute_xonly_pubkey, generate_privkey, sign_schnorr, tweak_add_privkey  # noqa: E402
from test_framework.messages import COIN, COutPoint, CTransaction, CTxIn, CTxInWitness, CTxOut, tx_from_hex  # noqa: E402
from test_framework.script import LEAF_VERSION_0XC2, SIGHASH_DEFAULT, TaprootSignatureHash, taproot_construct  # noqa: E402
from test_framework.test_framework import BitcoinTestFramework  # noqa: E402
from test_framework.util import assert_equal  # noqa: E402
from test_framework.wallet import NodeSigner  # noqa: E402

from gsrc import listing  # noqa: E402
from gsr_vault import (  # noqa: E402
    FixedTemplateVault,
    GsrVault,
    MergeVault,
    RateLimitedWallet,
    WeakMergeVault,
    WeakPairingVault,
    leaf_witness,
    num_bytes,
    p2tr,
    sha256,
)

METER = os.path.join(PROJECT, "tools", "varops_meter")
RESULTS = os.path.join(PROJECT, "results", "measurements.json")

DELAY = 144                 # CSV blocks, one day
COOLDOWN = 6                # CSV blocks a vault output waits before it can be triggered
MAX_FEE = 100_000           # sats, GsrVault and wallet recovery bound
VAULT_AMOUNT = 10_000_000
SETUP_FEE = 1_000
STEP_FEE = 2_000            # fee of trigger, hot and cold steps
CHANGE = 50_000             # change returned by a trigger's fee input
SEQ = 0xFFFFFFFD
MERGE_BOUND = 16            # inputs a merge leaf scans


class Tx(CTransaction):
    """A transaction that remembers the outputs its inputs spend."""
    __slots__ = ("spent",)


class Coin:
    def __init__(self, outpoint, txout):
        self.outpoint, self.txout = outpoint, txout

    @property
    def value(self):
        return self.txout.nValue


class GsrVaultTest(BitcoinTestFramework):
    def set_test_params(self):
        self.num_nodes = 1
        self.setup_clean_chain = True
        self.extra_args = [["-vbparams=tapleaf_0xc2:0:3999999999", "-acceptnonstdtxn=0"]]

    # --- chain and wallet ---------------------------------------------------------
    def activate(self):
        node = self.nodes[0]

        def status():
            return node.getdeploymentinfo()["deployments"]["tapleaf_0xc2"]["bip9"]["status"]
        while status() != "active":
            self.generate(node, 144 - node.getblockcount() % 144)
        self.log.info(f"tapleaf_0xc2 active at height {node.getblockcount()}")

    def setup_wallet(self):
        node = self.nodes[0]
        self.signer = NodeSigner(node)
        self.generatetoaddress(node, COINBASE_MATURITY + 20, self.signer.getnewaddress(address_type="bech32")[2])
        # A P2TR key-path wallet: every setup and fee input is a 64-byte key-path spend.
        self.wallet_key = generate_privkey()
        self.wallet_tap = taproot_construct(compute_xonly_pubkey(self.wallet_key)[0])
        self.wallet_spk = self.wallet_tap.scriptPubKey
        self.wallet_tweaked = tweak_add_privkey(self.wallet_key, self.wallet_tap.tweak)
        # Fixed keys give a fixed max_fee (see GsrVault), so every run compiles the same leaves.
        self.hot_key = sha256(b"hot")
        self.hot = compute_xonly_pubkey(self.hot_key)[0]
        self.watch_key = sha256(b"watchtower")
        self.watch = compute_xonly_pubkey(self.watch_key)[0]
        self.cold_spk = p2tr(compute_xonly_pubkey(sha256(b"cold"))[0])
        self.measurements = []
        self.rejections = []

    def new_spk(self):
        return p2tr(compute_xonly_pubkey(generate_privkey())[0])

    def fund(self, outputs):
        """Pay [(amount, spk)] from one coinbase; returns Coins."""
        node = self.nodes[0]
        utxo = max(self.signer.listunspent(), key=lambda u: u["amount"])
        value = int(utxo["amount"] * COIN)
        tx = CTransaction()
        tx.vin = [CTxIn(COutPoint(int(utxo["txid"], 16), utxo["vout"]))]
        tx.vout = [CTxOut(a, s) for a, s in outputs]
        _pub, change_spk, _addr = self.signer.getnewaddress(address_type="bech32")
        tx.vout.append(CTxOut(value - sum(a for a, _ in outputs) - 20_000, change_spk))
        tx = tx_from_hex(self.signer.signrawtransaction(tx.serialize().hex(), [utxo])["hex"])
        txid = node.sendrawtransaction(tx.serialize().hex(), 0)
        self.generate(node, 1)
        return [Coin(COutPoint(int(txid, 16), i), tx.vout[i]) for i in range(len(outputs))]

    def wallet_coins(self, *amounts):
        return self.fund([(a, self.wallet_spk) for a in amounts])

    # --- transactions -------------------------------------------------------------
    @staticmethod
    def tx(inputs, outputs):
        """inputs: [(Coin, sequence)]"""
        tx = Tx()
        tx.version = 2
        tx.vin = [CTxIn(c.outpoint, b"", seq) for c, seq in inputs]
        tx.vout = list(outputs)
        tx.wit.vtxinwit = [CTxInWitness() for _ in inputs]
        tx.spent = [c.txout for c, _ in inputs]
        return tx

    def leaf_sig(self, tx, i, leaf_script, key=None):
        sighash = TaprootSignatureHash(tx, tx.spent, SIGHASH_DEFAULT, input_index=i, scriptpath=True,
                                       leaf_script=leaf_script, leaf_ver=LEAF_VERSION_0XC2,
                                       codeseparator_pos=0xFFFFFFFF)
        return sign_schnorr(key or self.hot_key, sighash)

    def set_leaf(self, tx, i, tap, leaf, args=()):
        tx.wit.vtxinwit[i].scriptWitness.stack = leaf_witness(tap, leaf, args)
        return tx

    def spend(self, tx, tap, leaf, *args, key=None):
        """Sign the wallet inputs; every input that spends tap runs the leaf with args, then a signature by key."""
        self.finalize(tx)
        for i, spent in enumerate(tx.spent):
            if spent.scriptPubKey == tap.scriptPubKey:
                sig = [self.leaf_sig(tx, i, tap.leaves[leaf].script, key=key)] if key else []
                self.set_leaf(tx, i, tap, leaf, [*args, *sig])
        return tx

    def finalize(self, tx):
        """Sign the wallet inputs, again after a mutation (they commit to the whole tx)."""
        for i, spent in enumerate(tx.spent):
            if spent.scriptPubKey == self.wallet_spk:
                sighash = TaprootSignatureHash(tx, tx.spent, SIGHASH_DEFAULT, input_index=i)
                tx.wit.vtxinwit[i].scriptWitness.stack = [sign_schnorr(self.wallet_tweaked, sighash)]
        return tx

    def accept(self, tx, label):
        res = self.nodes[0].testmempoolaccept([tx.serialize().hex()], maxfeerate=0)[0]
        assert res["allowed"], f"{label}: {res}"
        return res

    def reject(self, tx, label, reason="script-verify-flag-failed"):
        res = self.nodes[0].testmempoolaccept([tx.serialize().hex()], maxfeerate=0)[0]
        assert not res["allowed"], f"{label}: unexpectedly accepted"
        got = res.get("reject-reason", "") + " " + res.get("reject-details", "")
        assert reason in got, f"{label}: wrong reason {res}"
        self.rejections.append({"case": label, "reason": got.strip()})
        self.log.info(f"    rejects {label}: {got.strip()}")

    def mine(self, tx):
        txid = self.nodes[0].sendrawtransaction(tx.serialize().hex(), 0)
        self.generate(self.nodes[0], 1)
        return [Coin(COutPoint(int(txid, 16), i), o) for i, o in enumerate(tx.vout)]

    def measure(self, construction, step, tx):
        args = [METER, tx.serialize().hex()] + [f"{o.nValue}:{o.scriptPubKey.hex()}" for o in tx.spent]
        out = json.loads(subprocess.check_output(args))
        assert all(i["ok"] for i in out["inputs"]), out
        assert_equal(out["weight"], tx.get_weight())
        shape = f"{len(tx.vin)}/{len(tx.vout)}"
        rec = {
            "construction": construction, "step": step, "shape": shape,
            "weight": out["weight"],
            "varops": out["total_varops"], "budget": out["budget"],
            "varops_inputs": [i["varops"] for i in out["inputs"]],
            "witness_sizes": [i["witness_size"] for i in out["inputs"]],
            "spends_0xc2": [len(w.scriptWitness.stack) >= 2 and w.scriptWitness.stack[-1][:1] in (b"\xc2", b"\xc3")
                            for w in tx.wit.vtxinwit],
        }
        rec["budget_share"] = rec["varops"] / rec["budget"] if rec["budget"] else 0.0
        self.measurements.append(rec)
        self.log.info(f"    {construction} {step} {shape}: {rec['weight']} WU, "
                      f"{rec['varops']:,} varops / {rec['budget']:,} ({100 * rec['budget_share']:.1f}%)")

    def setup_vault(self, construction, vault_spk):
        """Wang's setup: one wallet input, one vault output."""
        coin, = self.wallet_coins(VAULT_AMOUNT + SETUP_FEE)
        tx = self.finalize(self.tx([(coin, SEQ)], [CTxOut(VAULT_AMOUNT, vault_spk)]))
        self.accept(tx, f"{construction} setup")
        self.measure(construction, "setup", tx)
        return self.mine(tx)[0]

    def early(self, coin, blocks, spend, label):
        """Mine until `coin` is one block younger than `blocks`. spend(blocks) then fails BIP 68, and
        spend(blocks - 1) the leaf's CSV. Mine one more block."""
        txid = f"{coin.outpoint.hash:064x}"
        self.generate(self.nodes[0], blocks - 1 - self.nodes[0].gettxout(txid, coin.outpoint.n)["confirmations"])
        self.reject(spend(blocks), f"{label}: one block early", reason="non-BIP68-final")
        self.reject(spend(blocks - 1), f"{label}: one block early, nSequence lowered to match", reason="Locktime requirement not satisfied")
        self.generate(self.nodes[0], 1)

    def half_spend(self, tap, leaf, coins, seq, out, label, args=(), key=None, spk="OP_EQUALVERIFY", amount="false/empty top"):
        """Input 0 and its paired output `out` are good, input 1's paired output is not. coins: two of one
        amount, and a larger one. spk, amount: the reject reasons of the two checks."""
        coin, same, larger = coins
        for second, out2, reason, what in [
            (same, CTxOut(out.nValue - STEP_FEE, self.new_spk()), spk, "input 1's paired output pays someone else"),
            (same, CTxOut(1_000, out.scriptPubKey), amount, "input 1's paired output holds 1,000 sats"),
            (larger, out, amount, "input 1 is larger than its paired output"),
        ]:
            tx = self.spend(self.tx([(coin, seq), (second, seq)], [out, out2]), tap, leaf, *args, key=key)
            self.reject(tx, f"{label}, two inputs: {what}", reason=reason)

    def unsigned(self, tx, i, label):
        """tx with an empty signature as the last argument of input i."""
        bad = copy.deepcopy(tx)
        bad.wit.vtxinwit[i].scriptWitness.stack[-3] = b""
        self.reject(bad, f"{label}: empty signature", reason="OP_CHECKSIGVERIFY")

    def fake_record(self, tx, label):
        """tx with two witness items below the arguments, where the scan would read an input record."""
        bad = copy.deepcopy(tx)
        bad.wit.vtxinwit[0].scriptWitness.stack[:0] = [b"", b""]
        self.reject(bad, f"{label}: two extra witness items (a fake input record)", reason="OP_EQUALVERIFY")

    # --- A. fixed template ------------------------------------------------------------
    def test_fixed_template(self):
        self.log.info("A. Fixed-template vault")
        name = "GSR fixed template"
        change_spk = self.wallet_spk
        plan = FixedTemplateVault(hot=self.hot, cold_spk=self.cold_spk, change_spk=change_spk,
                                  vault_amount=VAULT_AMOUNT, change_amount=CHANGE, delay=DELAY)
        for path in ("hot", "cold"):
            vault = self.setup_vault(name, plan.vault_tap.scriptPubKey)
            fee_coin, = self.wallet_coins(CHANGE + STEP_FEE)
            trig = self.tx([(vault, plan.seq), (fee_coin, plan.seq)], copy.deepcopy(plan.trigger_outputs))
            self.spend(trig, plan.vault_tap, "vault")
            if path == "hot":
                for label, mutate in [
                    ("unvault amount -1", lambda t: setattr(t.vout[0], "nValue", t.vout[0].nValue - 1)),
                    ("change to another script", lambda t: setattr(t.vout[1], "scriptPubKey", self.new_spk())),
                    ("extra output", lambda t: t.vout.append(CTxOut(1_000, self.new_spk()))),
                    ("fee input sequence changed", lambda t: setattr(t.vin[1], "nSequence", 0)),
                    ("version 1", lambda t: setattr(t, "version", 1)),
                    ("locktime 1", lambda t: setattr(t, "nLockTime", 1)),
                    ("vault input at index 1", lambda t: [x.reverse() for x in (t.vin, t.spent, t.wit.vtxinwit)]),
                ]:
                    bad = copy.deepcopy(trig)
                    mutate(bad)
                    self.reject(self.finalize(bad), f"fixed trigger: {label}")
            self.accept(trig, "fixed trigger")
            self.measure(name, "trigger", trig)
            unvault = self.mine(trig)[0]
            fee_coin, = self.wallet_coins(STEP_FEE)
            if path == "hot":
                def hot_spend(seq, key=self.hot_key):
                    tx = self.tx([(unvault, seq), (fee_coin, SEQ)], [CTxOut(VAULT_AMOUNT, self.new_spk())])
                    return self.spend(tx, plan.unvault_tap, "hot", key=key)
                self.early(unvault, DELAY, hot_spend, "fixed hot spend")
                hot = hot_spend(DELAY)
                self.reject(hot_spend(DELAY, generate_privkey()), "fixed hot spend: not signed by the hot key")
                self.unsigned(hot, 0, "fixed hot spend")
                self.accept(hot, "fixed hot spend")
                self.measure(name, "hot", hot)
                self.mine(hot)
            else:
                cold = self.tx([(unvault, plan.seq), (fee_coin, plan.seq)], [copy.deepcopy(plan.cold_out)])
                self.spend(cold, plan.unvault_tap, "cold")
                bad = copy.deepcopy(cold)
                bad.vout[0].scriptPubKey = self.new_spk()
                self.reject(self.finalize(bad), "fixed cold spend elsewhere")
                self.accept(cold, "fixed cold spend")
                self.measure(name, "cold", cold)
                self.mine(cold)

    # --- B. full GSR vault ------------------------------------------------------------
    def gsr_trigger(self, plan, inputs, outputs, d_by_input, leaf="trigger", seq=None):
        """inputs: [(Coin, seq)], d_by_input: {index: d} for vault inputs, which get the cooldown sequence."""
        tx = self.tx(inputs, outputs)
        for i in d_by_input:
            tx.vin[i].nSequence = seq or plan.cooldown
        script = plan.vault_tap.leaves[leaf].script
        self.finalize(tx)
        for i, d in d_by_input.items():
            self.set_leaf(tx, i, plan.vault_tap, leaf, [d, self.leaf_sig(tx, i, script)])
        return tx

    def cool(self):
        """Mine until a vault output confirmed in the tip block can be triggered."""
        self.generate(self.nodes[0], COOLDOWN - 1)

    def test_gsr_vault(self):
        self.log.info("B. Full GSR vault")
        name = "GSR full"
        plan = GsrVault(hot=self.hot, watch=self.watch, cold_spk=self.cold_spk, delay=DELAY, max_fee=MAX_FEE, cooldown=COOLDOWN)
        self.max_fee = plan.max_fee
        V = plan.vault_tap.scriptPubKey
        d = self.new_spk()                      # withdrawal destination, chosen at trigger
        U = plan.unvault_tap(d)

        self.log.info("  Wang's shapes: trigger 2/2, hot 2/1, cold 2/1 (fees from a wallet input)")
        for path in ("hot", "cold"):
            vault = self.setup_vault(name, V)
            fee_coin, = self.wallet_coins(CHANGE + STEP_FEE)
            ins = [(vault, SEQ), (fee_coin, SEQ)]
            outs = [CTxOut(vault.value, U.scriptPubKey), CTxOut(CHANGE, self.wallet_spk)]
            trig = self.gsr_trigger(plan, ins, outs, {0: d})
            if path == "cold":
                self.cool()
            else:
                self.early(vault, COOLDOWN, lambda seq: self.gsr_trigger(plan, ins, outs, {0: d}, seq=seq), "trigger")
                other = self.new_spk()
                bad = self.gsr_trigger(plan, ins, [CTxOut(vault.value, plan.unvault_tap(other).scriptPubKey), outs[1]], {0: d})
                self.reject(bad, "trigger: unvault output carries another destination than the witness")
                bad = copy.deepcopy(trig)
                bad.wit.vtxinwit[0].scriptWitness.stack[1] = self.leaf_sig(trig, 0, plan.vault_tap.leaves["trigger"].script, key=generate_privkey())
                self.reject(bad, "trigger: not signed by the hot key")
                self.unsigned(trig, 0, "trigger")
            self.accept(trig, "trigger 2/2")
            self.measure(name, "trigger", trig)
            unvault = self.mine(trig)[0]
            fee_coin, = self.wallet_coins(STEP_FEE)
            if path == "hot":
                def withdraw(seq):
                    return self.spend(self.tx([(unvault, seq), (fee_coin, SEQ)], [CTxOut(unvault.value, d)]), U, "withdraw")
                self.early(unvault, DELAY, withdraw, "withdraw")
                hot = withdraw(DELAY)
                bad = copy.deepcopy(hot)
                bad.vout[0].scriptPubKey = self.new_spk()
                self.reject(self.finalize(bad), "withdraw to another address than the one fixed at trigger")
                bad = copy.deepcopy(hot)
                bad.vout[0].nValue -= 1
                self.reject(self.finalize(bad), "keyless withdraw takes 1 sat from the unvault output")
                self.accept(hot, "withdraw 2/1")
                self.measure(name, "hot", hot)
                self.mine(hot)
            else:
                cold = self.tx([(unvault, SEQ), (fee_coin, SEQ)], [CTxOut(unvault.value, self.cold_spk)])
                self.spend(cold, U, "recover")
                bad = copy.deepcopy(cold)
                bad.vout[0].scriptPubKey = self.new_spk()
                self.reject(self.finalize(bad), "recovery elsewhere")
                bad = copy.deepcopy(cold)
                bad.vout[0].nValue -= 1
                self.reject(self.finalize(bad), "keyless recovery takes 1 sat from the unvault output")
                self.accept(cold, "recover 2/1")
                self.measure(name, "cold", cold)
                self.mine(cold)

        self.log.info("  Fees from inside the vault and the unvault output, bounded by max_fee and keyed")
        for path in ("hot", "cold"):
            vault = self.setup_vault(name + " (self-funded)", V)
            self.cool()
            ins = [(vault, SEQ)]
            if path == "hot":
                over = self.gsr_trigger(plan, ins, [CTxOut(vault.value - plan.max_fee - 1, U.scriptPubKey)], {0: d})
                self.reject(over, "trigger fee above max_fee")
                at_max = self.gsr_trigger(plan, ins, [CTxOut(vault.value - plan.max_fee, U.scriptPubKey)], {0: d})
                self.accept(at_max, "trigger fee exactly max_fee")
            trig = self.gsr_trigger(plan, ins, [CTxOut(vault.value - STEP_FEE, U.scriptPubKey)], {0: d})
            self.accept(trig, "trigger 1/1, fee from the vault")
            self.measure(name + " (self-funded)", "trigger", trig)
            unvault = self.mine(trig)[0]
            if path == "hot":
                def withdraw_fee(seq):
                    return self.spend(self.tx([(unvault, seq)], [CTxOut(unvault.value - STEP_FEE, d)]), U, "withdraw_fee", key=self.hot_key)
                self.early(unvault, DELAY, withdraw_fee, "withdraw fee from inside")
                hot = withdraw_fee(DELAY)
                bad = self.spend(self.tx([(unvault, DELAY)], [CTxOut(unvault.value - plan.max_fee - 1, d)]), U, "withdraw_fee", key=self.hot_key)
                self.reject(bad, "withdraw fee above max_fee")
                bad = self.spend(self.tx([(unvault, DELAY)], [CTxOut(unvault.value - STEP_FEE, d)]), U, "withdraw_fee", key=generate_privkey())
                self.reject(bad, "withdraw fee from inside without the hot key")
                self.unsigned(hot, 0, "withdraw fee from inside")
                bad = self.spend(self.tx([(unvault, DELAY)], [CTxOut(unvault.value - STEP_FEE, self.new_spk())]), U, "withdraw_fee", key=self.hot_key)
                self.reject(bad, "withdraw fee from inside to another address than the one fixed at trigger")
                self.accept(hot, "withdraw 1/1, fee from the unvault output")
                self.measure(name + " (self-funded)", "hot", hot)
                self.mine(hot)
            else:
                bad = self.spend(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - plan.max_fee - 1, self.cold_spk)]), U, "recover_fee", key=self.watch_key)
                self.reject(bad, "recovery fee above max_fee")
                bad = self.spend(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - STEP_FEE, self.cold_spk)]), U, "recover_fee", key=self.hot_key)
                self.reject(bad, "recovery fee from inside without the watchtower key")
                cold = self.spend(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - STEP_FEE, self.cold_spk)]), U, "recover_fee", key=self.watch_key)
                self.unsigned(cold, 0, "recovery fee from inside")
                self.accept(cold, "recover 1/1, fee from the unvault output")
                self.measure(name + " (self-funded)", "cold", cold)
                self.mine(cold)

        self.log.info("  Recovery straight from the vault")
        vault = self.setup_vault(name + " (vault recovery)", V)
        fee_coin, = self.wallet_coins(STEP_FEE)
        bad = self.spend(self.tx([(vault, SEQ)], [CTxOut(vault.value - STEP_FEE, self.new_spk())]), plan.vault_tap, "recover_fee", key=self.watch_key)
        self.reject(bad, "vault recovery elsewhere")
        rec = self.spend(self.tx([(vault, SEQ), (fee_coin, SEQ)], [CTxOut(vault.value, self.cold_spk)]), plan.vault_tap, "recover")
        self.accept(rec, "vault recovery 2/1, keyless")
        self.measure(name, "vault recovery", rec)
        rec = self.spend(self.tx([(vault, SEQ)], [CTxOut(vault.value - STEP_FEE, self.cold_spk)]), plan.vault_tap, "recover_fee", key=self.watch_key)
        self.accept(rec, "vault recovery 1/1, watchtower key")
        self.measure(name, "vault recovery, fee inside", rec)
        self.mine(rec)

        self.log.info("  Partial withdrawal with a forced revault")
        vault = self.setup_vault(name + " (partial)", V)
        fee_coin, = self.wallet_coins(CHANGE + STEP_FEE)
        w = 3_000_000
        ins = [(vault, SEQ), (fee_coin, SEQ)]       # n_in = 2: unvault at 0, revault at 0 + 2
        good = [CTxOut(w, U.scriptPubKey), CTxOut(CHANGE, self.wallet_spk), CTxOut(vault.value - w, V)]
        self.early(vault, COOLDOWN, lambda seq: self.gsr_trigger(plan, ins, good, {0: d}, leaf="partial", seq=seq), "partial")
        part = self.gsr_trigger(plan, ins, good, {0: d}, leaf="partial")
        drain = plan.max_fee + 1
        bad = self.gsr_trigger(plan, ins, [good[0], good[1], CTxOut(vault.value - w - drain, V), CTxOut(drain, self.new_spk())], {0: d}, leaf="partial")
        self.reject(bad, "partial: a fourth output drains the revault by max_fee + 1")
        bad = self.gsr_trigger(plan, ins, [good[0], good[1], CTxOut(vault.value - w, self.new_spk())], {0: d}, leaf="partial")
        self.reject(bad, "partial: remainder to another script")
        bad = self.gsr_trigger(plan, ins, [good[0], CTxOut(vault.value - w, V), good[1]], {0: d}, leaf="partial")
        self.reject(bad, "partial: revault not at index i + input count")
        bad = self.gsr_trigger(plan, ins, [CTxOut(w, self.new_spk()), *good[1:]], {0: d}, leaf="partial")
        self.reject(bad, "partial: withdrawn part to another script than the unvault output")
        self.unsigned(part, 0, "partial")
        self.accept(part, "partial trigger 2/3")
        self.measure(name + " (partial)", "trigger", part)
        coins = self.mine(part)
        revault = coins[2]
        # A hot-key thief chaining partial triggers takes at most max_fee per hop;
        # the cooldown stops the next hop until the watchtower has recovered the revault.
        w2 = 2_000_000
        part2 = self.gsr_trigger(plan, [(revault, SEQ)],
                                 [CTxOut(w2, U.scriptPubKey), CTxOut(revault.value - w2 - STEP_FEE, V)], {0: d}, leaf="partial")
        self.reject(part2, "chained partial trigger on a fresh revault (before the cooldown)", reason="non-BIP68-final")
        fee_coin, = self.wallet_coins(STEP_FEE)
        rescue = self.spend(self.tx([(revault, SEQ), (fee_coin, SEQ)], [CTxOut(revault.value, self.cold_spk)]), plan.vault_tap, "recover")
        self.accept(rescue, "watchtower recovers the fresh revault at once")
        self.cool()
        self.accept(part2, "partial trigger 1/2, fee from inside, after the cooldown")
        self.measure(name + " (partial)", "trigger self-funded", part2)
        self.mine(part2)

        self.log.info("  Batched triggers with CURRENT-index pairing")
        v1, v2 = self.fund([(VAULT_AMOUNT, V), (VAULT_AMOUNT, V)])
        h1, h2, h3 = h = self.fund([(VAULT_AMOUNT, V), (VAULT_AMOUNT, V), (2 * VAULT_AMOUNT, V)])
        weak = WeakPairingVault(hot=self.hot, watch=self.watch, cold_spk=self.cold_spk, delay=DELAY, max_fee=MAX_FEE, cooldown=COOLDOWN)
        w1, w2 = self.fund([(VAULT_AMOUNT, weak.vault_tap.scriptPubKey), (VAULT_AMOUNT, weak.vault_tap.scriptPubKey)])
        self.cool()
        fee_coin, = self.wallet_coins(CHANGE + STEP_FEE)
        d2 = self.new_spk()
        batch = self.gsr_trigger(plan, [(v1, SEQ), (v2, SEQ), (fee_coin, SEQ)],
                                 [CTxOut(VAULT_AMOUNT, U.scriptPubKey), CTxOut(VAULT_AMOUNT, plan.unvault_tap(d2).scriptPubKey),
                                  CTxOut(CHANGE, self.wallet_spk)], {0: d, 1: d2})
        self.accept(batch, "batched trigger 3/3")
        self.measure(name + " (batch)", "trigger", batch)
        # Half-spend: two vault inputs, one unvault output, half to fees.
        half = self.gsr_trigger(plan, [(h1, SEQ), (h2, SEQ)], [CTxOut(VAULT_AMOUNT, U.scriptPubKey)], {0: d, 1: d})
        self.reject(half, "half-spend: two vault inputs, one output (input 1 has no paired output)")
        self.half_spend(plan.vault_tap, "trigger", h, COOLDOWN, CTxOut(VAULT_AMOUNT, U.scriptPubKey), "trigger", args=[d], key=self.hot_key)
        rest = VAULT_AMOUNT - w
        unvault, revault = CTxOut(w, U.scriptPubKey), CTxOut(rest, V)
        for second, out1, out3, reason, what in [
            (h2, CTxOut(1_000, self.new_spk()), revault, "OP_EQUALVERIFY", "input 1's unvault output pays someone else"),
            (h2, CTxOut(1_000, U.scriptPubKey), revault, "false/empty top", "input 1's unvault output holds 1,000 sats"),
            (h2, unvault, CTxOut(1_000, self.new_spk()), "OP_EQUALVERIFY", "input 1's revault output pays someone else"),
            (h2, unvault, CTxOut(1_000, V), "false/empty top", "input 1's revault output holds 1,000 sats"),
            (h3, unvault, revault, "false/empty top", "input 1 is larger than its two outputs"),
        ]:
            half = self.gsr_trigger(plan, [(h1, SEQ), (second, SEQ)], [unvault, out1, revault, out3], {0: d, 1: d}, leaf="partial")
            self.reject(half, f"partial, two inputs: {what}", reason=reason)
        u = self.fund([(VAULT_AMOUNT, U.scriptPubKey)] * 2 + [(2 * VAULT_AMOUNT, U.scriptPubKey)])
        self.generate(self.nodes[0], DELAY - 1)
        to_cold, to_d = CTxOut(VAULT_AMOUNT, self.cold_spk), CTxOut(VAULT_AMOUNT, d)
        self.half_spend(plan.vault_tap, "recover", h, SEQ, to_cold, "recovery")
        self.half_spend(plan.vault_tap, "recover_fee", h, SEQ, to_cold, "recovery fee from inside", key=self.watch_key)
        self.half_spend(U, "withdraw", u, DELAY, to_d, "withdraw")
        self.half_spend(U, "withdraw_fee", u, DELAY, to_d, "withdraw fee from inside", key=self.hot_key)
        self.mine(batch)
        # Negative control: the same leaf checking output 0 instead of the paired output.
        attack = self.gsr_trigger(weak, [(w1, SEQ), (w2, SEQ)], [CTxOut(VAULT_AMOUNT, weak.unvault_tap(d).scriptPubKey)], {0: d, 1: d})
        res = self.accept(attack, "half-spend against output-0 pairing")
        self.log.info(f"    negative control: output-0 pairing ACCEPTS the half-spend, fee {res['fees']['base']} BTC")
        self.rejections.append({"case": "negative control: half-spend against output-0 pairing",
                                "reason": f"ACCEPTED, fee {res['fees']['base']} BTC (half the funds)"})

    # --- C. rate-limited wallet ------------------------------------------------------
    def rl_tx(self, rl, coin, left, leaf, spend, left2, seq=None, claim=None):
        """Spend `spend` sats (fee included) from a coin with state `left`, the successor carrying left2.
        claim: the state the witness claims, when it is not the coin's."""
        outs = [CTxOut(coin.value - spend, rl.tap(left2).scriptPubKey), CTxOut(spend - STEP_FEE, self.new_spk())]
        tx = self.tx([(coin, seq or (rl.period if leaf == "new_period" else SEQ))], outs)
        state = [num_bytes(left if claim is None else claim)] if leaf == "spend" else []
        return self.spend(tx, rl.tap(left), leaf, *state, key=self.hot_key)

    def test_rate_limited_wallet(self):
        self.log.info("C. Rate-limited wallet: at most X sats per period")
        X, P = 1_000_000, DELAY
        rl = RateLimitedWallet(hot=self.hot, watch=self.watch, cold_spk=self.cold_spk, limit=X, period=P, max_fee=MAX_FEE)
        coin, *h = self.fund([(VAULT_AMOUNT, rl.tap(X).scriptPubKey)] * 3 + [(2 * VAULT_AMOUNT, rl.tap(X).scriptPubKey)])
        tap = rl.tap(X)

        a = 400_000
        tx = self.rl_tx(rl, coin, X, "spend", a, X - a)
        self.reject(self.rl_tx(rl, coin, X, "spend", X + 1, 0), "wallet: one spend of X + 1")
        self.reject(self.rl_tx(rl, coin, X, "spend", a, X), "wallet: successor does not count what is spent")
        bad = copy.deepcopy(tx)
        bad.vout[0].scriptPubKey = self.new_spk()
        self.spend(bad, tap, "spend", num_bytes(X), key=self.hot_key)
        self.reject(bad, "wallet: spend to another script than the wallet's")
        self.unsigned(tx, 0, "wallet")
        self.half_spend(tap, "spend", h, SEQ, CTxOut(VAULT_AMOUNT - a, rl.tap(X - a).scriptPubKey), "wallet spend",
                        args=[num_bytes(X)], key=self.hot_key, spk="false/empty top", amount="OP_SUB")
        self.accept(tx, "wallet spend")
        self.measure("GSR rate-limited wallet", "spend", tx)
        coin, left = self.mine(tx)[0], X - a

        self.reject(self.rl_tx(rl, coin, left, "spend", left + 1, 0), "wallet: second spend in the period exceeds X")
        bad = self.rl_tx(rl, coin, left, "spend", X, 0, claim=X)
        self.reject(bad, "wallet: spend claims nothing was spent before", reason="OP_EQUALVERIFY")
        fee_coin, = self.wallet_coins(2 * STEP_FEE)

        def top_up(seq, state, leaf, *args):
            """Adds STEP_FEE sats to the coin, and to what is left."""
            tx = self.tx([(coin, seq), (fee_coin, SEQ)], [CTxOut(coin.value + STEP_FEE, rl.tap(state + STEP_FEE).scriptPubKey)])
            self.reject(self.spend(tx, rl.tap(left), leaf, *args, key=self.hot_key), f"wallet {leaf}: adding coins raises what is left", reason="OP_SUB")
        top_up(SEQ, left, "spend", num_bytes(left))
        tx = self.rl_tx(rl, coin, left, "spend", left, 0)
        self.accept(tx, "wallet second spend up to X")
        coin, left = self.mine(tx)[0], 0

        c = 900_000
        self.early(coin, P, lambda seq: self.rl_tx(rl, coin, left, "new_period", c, X - c, seq=seq), "wallet new period")
        top_up(P, X, "new_period")
        self.half_spend(tap, "new_period", h, P, CTxOut(VAULT_AMOUNT - a, rl.tap(X - a).scriptPubKey), "wallet new period",
                        key=self.hot_key, amount="OP_SUB")
        # Idle for three periods, so a wallet that saved them up could spend 3X.
        self.generate(self.nodes[0], 3 * P)
        self.reject(self.rl_tx(rl, coin, left, "new_period", X + 1, 0), "wallet: new period spends X + 1")
        bad = self.rl_tx(rl, coin, left, "new_period", c, X)
        self.reject(bad, "wallet: new period's successor does not count what is spent", reason="OP_EQUALVERIFY")
        tx = self.rl_tx(rl, coin, left, "new_period", c, X - c)
        self.unsigned(tx, 0, "wallet new period")
        self.accept(tx, "wallet new period")
        self.measure("GSR rate-limited wallet", "new period", tx)
        coin, left = self.mine(tx)[0], X - c
        self.reject(self.rl_tx(rl, coin, left, "new_period", c, X - c), "wallet: chained new period spending a second idle period at once", reason="non-BIP68-final")
        self.reject(self.rl_tx(rl, coin, left, "spend", left + 1, 0), "wallet: spend in the new period above X")

        tap = rl.tap(left)
        rec = self.spend(self.tx([(coin, SEQ)], [CTxOut(coin.value - STEP_FEE, self.cold_spk)]), tap, "recover", key=self.watch_key)
        bad = self.spend(self.tx([(coin, SEQ)], [CTxOut(coin.value - STEP_FEE, self.new_spk())]), tap, "recover", key=self.watch_key)
        self.reject(bad, "wallet: recovery elsewhere")
        bad = self.spend(self.tx([(coin, SEQ)], [CTxOut(coin.value - STEP_FEE, self.cold_spk)]), tap, "recover", key=generate_privkey())
        self.reject(bad, "wallet: recovery without the watchtower key")
        self.accept(rec, "wallet recovery")
        self.measure("GSR rate-limited wallet", "recover", rec)
        self.mine(rec)

    # --- D. bounded same-vault merge ----------------------------------------------------
    def merge_inputs(self, plan, tx, leaf, m, d=None, key=None):
        """Fill the witness of every input that spends plan's vault with merge leaf `leaf`,
        anchored at m (an index, or {input: index})."""
        self.finalize(tx)
        script = plan.vault_tap.leaves[leaf].script
        for i, spent in enumerate(tx.spent):
            if spent.scriptPubKey != plan.vault_tap.scriptPubKey:
                continue
            args = [num_bytes(m[i] if isinstance(m, dict) else m)]
            if leaf == "merge_trigger":
                args += [d, self.leaf_sig(tx, i, script, key=key)]
            elif leaf == "merge_recover_fee":
                args += [self.leaf_sig(tx, i, script, key=key or self.watch_key)]
            self.set_leaf(tx, i, plan.vault_tap, leaf, args)
        return tx

    def test_merge(self):
        self.log.info(f"D. Bounded same-vault merge (bound {MERGE_BOUND} inputs)")
        kw = dict(hot=self.hot, watch=self.watch, cold_spk=self.cold_spk, delay=DELAY, max_fee=MAX_FEE, cooldown=COOLDOWN)
        plan = MergeVault(bound=MERGE_BOUND, **kw)
        paired = GsrVault(**kw)
        V, P = plan.vault_tap.scriptPubKey, paired.vault_tap.scriptPubKey
        d = self.new_spk()
        U = plan.unvault_tap(d)
        assert_equal(U.scriptPubKey, paired.unvault_tap(d).scriptPubKey)   # same unvault tree
        cold = self.cold_spk
        VA = VAULT_AMOUNT

        self.log.info("  Must-reject cases, three coins")
        c = self.fund([(VA, V)] * 3)
        total = 3 * VA
        ins = [(x, COOLDOWN) for x in c]

        def mtrig(outs, m=0, key=None, inputs=ins):
            return self.merge_inputs(plan, self.tx(inputs, outs), "merge_trigger", m, d=d, key=key)

        good = mtrig([CTxOut(total - 3 * STEP_FEE, U.scriptPubKey)])
        self.early(c[0], COOLDOWN, lambda seq: mtrig([CTxOut(total - 3 * STEP_FEE, U.scriptPubKey)], inputs=[(x, seq) for x in c]), "merge trigger")
        self.reject(mtrig([CTxOut(total - plan.max_fee - 1, U.scriptPubKey)]), "merge trigger: output below the group total less max_fee")
        self.reject(mtrig([CTxOut(total - 3 * STEP_FEE, plan.unvault_tap(self.new_spk()).scriptPubKey)]),
                    "merge trigger: output carries another destination than the witness")
        self.reject(mtrig([CTxOut(total - 3 * STEP_FEE, U.scriptPubKey)], key=generate_privkey()), "merge trigger: not signed by the hot key")
        self.fake_record(good, "merge trigger")
        self.unsigned(good, 0, "merge trigger")
        fee_coin, = self.wallet_coins(CHANGE + STEP_FEE)
        fins = [(fee_coin, SEQ)] + ins
        fouts = [CTxOut(total, U.scriptPubKey), CTxOut(CHANGE, self.wallet_spk)]
        self.reject(mtrig(fouts, m=0, inputs=fins), "merge trigger: anchor m at the fee input, not a group member")
        self.accept(mtrig([fouts[1], fouts[0]], m=1, inputs=fins), "merge trigger anchored at member input 1")
        self.accept(good, "merge trigger 3/1")
        bad = copy.deepcopy(good)
        for i in range(3):
            bad.wit.vtxinwit[i].scriptWitness.stack[0] = b"\x00"
        self.reject(bad, "merge trigger: a relayer pads m with a zero byte (same txid, heavier)")
        bad = copy.deepcopy(good)
        bad.wit.vtxinwit[2].scriptWitness.stack[1] = self.new_spk()
        self.reject(bad, "merge trigger: members carry different destinations")
        bad = mtrig([CTxOut(total - plan.max_fee - 1, U.scriptPubKey)])
        self.set_leaf(bad, 0, plan.vault_tap, "trigger", [d, self.leaf_sig(bad, 0, plan.vault_tap.leaves["trigger"].script)])
        self.reject(bad, "merge trigger: anchor runs the single-coin trigger, output below the total less max_fee")
        outs = [CTxOut(1_000, self.wallet_spk)] * 3 + [CTxOut(total - 3 * STEP_FEE - 3_000, U.scriptPubKey)]
        self.reject(mtrig(outs, m=3), "merge trigger: anchor m beyond the last input")

        rins = [(x, SEQ) for x in c] + [(fee_coin, SEQ)]
        rgood = self.merge_inputs(plan, self.tx(rins, [CTxOut(total, cold), CTxOut(CHANGE, self.wallet_spk)]), "merge_recover", 0)
        bad = self.merge_inputs(plan, self.tx(rins, [CTxOut(total - 1, cold), CTxOut(CHANGE + 1, self.wallet_spk)]), "merge_recover", 0)
        self.reject(bad, "merge recovery (keyless): 1 sat short of the group total")
        bad = self.merge_inputs(plan, self.tx(rins, [CTxOut(VA, cold), CTxOut(CHANGE, self.wallet_spk)]), "merge_recover", 0)
        self.set_leaf(bad, 0, plan.vault_tap, "recover")
        self.reject(bad, "merge recovery: member 0 recovers alone into output 0, the merge cannot count it twice")
        bad = self.merge_inputs(plan, self.tx([(x, SEQ) for x in c], [CTxOut(total - 3 * STEP_FEE, cold)]),
                                "merge_recover_fee", 0, key=self.hot_key)
        self.reject(bad, "merge recovery fee from inside without the watchtower key")
        bad = self.merge_inputs(plan, self.tx(rins, [CTxOut(total, self.new_spk()), CTxOut(CHANGE, self.wallet_spk)]), "merge_recover", 0)
        self.reject(bad, "merge recovery (keyless) to another script than the recovery address")
        bad = self.merge_inputs(plan, self.tx(rins, [CTxOut(VA, cold)] * 3 + [CTxOut(CHANGE, self.wallet_spk)]),
                                "merge_recover", {0: 0, 1: 1, 2: 2})
        self.reject(bad, "merge recovery: each member anchors its own output holding one coin")
        self.fake_record(rgood, "merge recovery (keyless)")
        bad = copy.deepcopy(rgood)
        for i in range(3):
            bad.wit.vtxinwit[i].scriptWitness.stack[0] = b"\x00"
        self.reject(bad, "merge recovery (keyless): a relayer pads m with a zero byte")

        def mrec_fee(out, to=cold):
            return self.merge_inputs(plan, self.tx([(x, SEQ) for x in c], [CTxOut(out, to)]), "merge_recover_fee", 0)
        self.reject(mrec_fee(total - plan.max_fee, self.new_spk()), "merge recovery (watchtower) to another script than the recovery address", reason="OP_EQUALVERIFY")
        self.reject(mrec_fee(total - plan.max_fee - 1), "merge recovery fee above max_fee")
        ok = mrec_fee(total - plan.max_fee)
        self.accept(ok, "merge recovery fee exactly max_fee")
        bad = copy.deepcopy(ok)
        for i in range(3):
            bad.wit.vtxinwit[i].scriptWitness.stack[0] = b"\x00"
        self.reject(bad, "merge recovery (watchtower): a relayer pads m with a zero byte")
        bad = self.merge_inputs(plan, self.tx(fins, [CTxOut(total - 3 * STEP_FEE, cold), CTxOut(CHANGE, self.wallet_spk)]), "merge_recover_fee", 0)
        self.reject(bad, "merge recovery (watchtower): anchor m at the fee input, not a group member", reason="OP_EQUALVERIFY")
        self.fake_record(ok, "merge recovery (watchtower)")
        self.unsigned(ok, 0, "merge recovery (watchtower)")

        # Collisions with other contracts' coins.
        victim, = self.fund([(VA, P)])
        plan2 = MergeVault(bound=MERGE_BOUND, **{**kw, "hot": compute_xonly_pubkey(sha256(b"hot2"))[0]})
        b0, b1 = self.fund([(VA, plan2.vault_tap.scriptPubKey)] * 2)
        weak = WeakMergeVault(bound=MERGE_BOUND, **kw)
        w0, w1 = self.fund([(VA, weak.vault_tap.scriptPubKey)] * 2)
        fee_coin, = self.wallet_coins(STEP_FEE)

        def collide(merger, coins):
            tx = self.tx([(victim, SEQ)] + [(x, SEQ) for x in coins] + [(fee_coin, SEQ)], [CTxOut(2 * VA, cold)])
            self.merge_inputs(merger, tx, "merge_recover", 0)
            return self.set_leaf(tx, 0, paired.vault_tap, "recover")    # victim: keyless, pairs with output 0
        self.reject(collide(plan, c[:2]), "merge output on another vault's paired output (anchor not a member)")
        tx = self.tx([(c[0], SEQ), (c[1], SEQ), (b0, SEQ), (b1, SEQ), (fee_coin, SEQ)], [CTxOut(2 * VA, cold)])
        self.merge_inputs(plan, tx, "merge_recover", 0)
        self.merge_inputs(plan2, tx, "merge_recover", 0)
        self.reject(tx, "two vaults with the same recovery address merge into one output")
        res = self.accept(collide(weak, [w0, w1]), "unanchored merge takes another vault's paired output")
        self.log.info(f"    negative control: unanchored merge ACCEPTS the collision, fee {res['fees']['base']} BTC")
        self.rejections.append({"case": "negative control: unanchored merge claims another vault's paired output",
                                "reason": f"ACCEPTED, fee {res['fees']['base']} BTC (the other vault's whole coin)"})

        self.accept(rgood, "merge recovery 4/2, keyless")
        self.measure("GSR merge", "recover keyless", rgood)
        self.mine(rgood)

        self.log.info("  Cost against paired batching: n coins to one destination, and n coins recovered")
        unvaults = {}
        for n in (1, 2, 4, 8, MERGE_BOUND):
            coins = self.fund([(VA, V)] * (2 * n) + [(VA, P)] * (2 * n))
            mt, mr, pt, pr = coins[:n], coins[n:2 * n], coins[2 * n:3 * n], coins[3 * n:]
            if n == MERGE_BOUND:
                fee_coin, = self.wallet_coins(STEP_FEE)
                tx = self.tx([(x, SEQ) for x in mr] + [(fee_coin, SEQ)], [CTxOut(n * VA, cold)])
                self.reject(self.merge_inputs(plan, tx, "merge_recover", 0), f"merge with {n + 1} inputs, above the bound {n}")
                # The bound counts every input: a keyless merge at the bound takes n - 1 coins and a fee input.
                tx = self.tx([(x, SEQ) for x in mr[:n - 1]] + [(fee_coin, SEQ)], [CTxOut((n - 1) * VA, cold)])
                self.accept(self.merge_inputs(plan, tx, "merge_recover", 0), f"keyless merge of {n - 1} coins plus a fee input")
            self.cool()
            fee = n * STEP_FEE
            mtx = self.merge_inputs(plan, self.tx([(x, COOLDOWN) for x in mt], [CTxOut(n * VA - fee, U.scriptPubKey)]),
                                    "merge_trigger", 0, d=d)
            self.accept(mtx, f"merge trigger {n}/1")
            self.measure("GSR merge", "trigger", mtx)
            ptx = self.gsr_trigger(paired, [(x, SEQ) for x in pt], [CTxOut(VA - STEP_FEE, U.scriptPubKey)] * n,
                                   {i: d for i in range(n)})
            self.accept(ptx, f"paired trigger {n}/{n}")
            self.measure("GSR paired", "trigger", ptx)
            mrx = self.merge_inputs(plan, self.tx([(x, SEQ) for x in mr], [CTxOut(n * VA - fee, cold)]), "merge_recover_fee", 0)
            self.accept(mrx, f"merge recovery {n}/1, watchtower key")
            self.measure("GSR merge", "recover", mrx)
            prx = self.spend(self.tx([(x, SEQ) for x in pr], [CTxOut(VA - STEP_FEE, cold)] * n), paired.vault_tap, "recover_fee", key=self.watch_key)
            self.accept(prx, f"paired recovery {n}/{n}, watchtower key")
            self.measure("GSR paired", "recover", prx)
            if n == 1:
                single = self.gsr_trigger(plan, [(x, SEQ) for x in mr], [CTxOut(VA - STEP_FEE, U.scriptPubKey)], {0: d})
                self.accept(single, "merge vault, single-coin trigger leaf 1/1")
                self.measure("GSR merge (single-coin leaf)", "trigger", single)
                single = self.spend(self.tx([(mt[0], SEQ)], [CTxOut(VA - STEP_FEE, cold)]), plan.vault_tap, "recover_fee", key=self.watch_key)
                self.accept(single, "merge vault, single-coin recover_fee leaf 1/1")
                self.measure("GSR merge (single-coin leaf)", "recover", single)
            unvaults[n] = (self.mine(mtx)[0], self.mine(ptx))
            self.mine(mrx)
            self.mine(prx)

        self.generate(self.nodes[0], DELAY)
        for n, (mu, pus) in unvaults.items():
            if n == 1:
                wtx = self.spend(self.tx([(mu, DELAY)], [CTxOut(mu.value - STEP_FEE, d)]), U, "withdraw_fee", key=self.hot_key)
                self.accept(wtx, "withdraw of a merged unvault output 1/1")
                self.measure("GSR merge", "withdraw", wtx)
            ptx = self.spend(self.tx([(x, DELAY) for x in pus], [CTxOut(x.value - STEP_FEE, d) for x in pus]), U, "withdraw_fee", key=self.hot_key)
            self.accept(ptx, f"paired withdraw {n}/{n}")
            self.measure("GSR paired", "withdraw", ptx)

    def run_test(self):
        self.setup_wallet()
        self.activate()
        self.test_fixed_template()
        self.test_gsr_vault()
        self.test_rate_limited_wallet()
        self.test_merge()
        with open(RESULTS, "w") as f:
            json.dump({"node": "jmoik/bitcoin gsr @ ad6c16f", "delay": DELAY, "cooldown": COOLDOWN, "max_fee": self.max_fee,
                       "measurements": self.measurements, "rejections": self.rejections}, f, indent=1)
        with open(os.path.join(os.path.dirname(RESULTS), "leaves.txt"), "w") as f:
            f.write(listing())
        self.log.info(f"wrote {RESULTS}")


if __name__ == "__main__":
    GsrVaultTest(__file__).main()
