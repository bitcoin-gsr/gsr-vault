#!/usr/bin/env python3
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""GSR vaults on regtest (jmoik/bitcoin gsr @ ad6c16f, Tapleaf 0xC2).

A. Fixed template: every covenant step a template (Wang's TXHASH vault on 0xC2).
B. Full GSR vault: destination fixed at trigger (DATATWEAK), max_fee, partial
   withdrawal with revault, batching, half-spend rejection (with a negative control).
C. Rate-limited wallet: at most X sats per period.
D. Bounded same-vault merge: up to 16 coins into one output, against paired batching,
   with a negative control.

Every accepted transaction in Wang's shapes is measured: weight, and the exact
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

from gsr_vault import (  # noqa: E402
    LOCKTIME_THRESHOLD,
    NUMS,
    FixedTemplateVault,
    GsrVault,
    MergeVault,
    RateLimitedWallet,
    WeakMergeVault,
    WeakPairingVault,
    leaf_witness,
    num_bytes,
    p2tr,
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
    def add_options(self, parser):
        parser.add_argument("--no-measure", dest="measure", default=True, action="store_false")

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
        self.hot_key = generate_privkey()
        self.hot = compute_xonly_pubkey(self.hot_key)[0]
        self.watch_key = generate_privkey()
        self.watch = compute_xonly_pubkey(self.watch_key)[0]
        self.cold_spk = p2tr(compute_xonly_pubkey(generate_privkey())[0])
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
    def tx(inputs, outputs, locktime=0):
        """inputs: [(Coin, sequence)]"""
        tx = Tx()
        tx.version = 2
        tx.nLockTime = locktime
        tx.vin = [CTxIn(c.outpoint, b"", seq) for c, seq in inputs]
        tx.vout = list(outputs)
        tx.wit.vtxinwit = [CTxInWitness() for _ in inputs]
        tx.spent = [c.txout for c, _ in inputs]
        return tx

    def sign_wallet(self, tx, *indexes):
        for i in indexes:
            sighash = TaprootSignatureHash(tx, tx.spent, SIGHASH_DEFAULT, input_index=i)
            tx.wit.vtxinwit[i].scriptWitness.stack = [sign_schnorr(self.wallet_tweaked, sighash)]
        return tx

    def leaf_sig(self, tx, i, leaf_script, key=None):
        sighash = TaprootSignatureHash(tx, tx.spent, SIGHASH_DEFAULT, input_index=i, scriptpath=True,
                                       leaf_script=leaf_script, leaf_ver=LEAF_VERSION_0XC2,
                                       codeseparator_pos=0xFFFFFFFF)
        return sign_schnorr(key or self.hot_key, sighash)

    def set_leaf(self, tx, i, tap, leaf, args=()):
        tx.wit.vtxinwit[i].scriptWitness.stack = leaf_witness(tap, leaf, args)
        return tx

    def finalize(self, tx):
        """Re-sign wallet inputs after a mutation (they commit to the whole tx)."""
        for i, spent in enumerate(tx.spent):
            if spent.scriptPubKey == self.wallet_spk:
                self.sign_wallet(tx, i)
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

    def measure(self, construction, step, tx, shape=None):
        if not self.options.measure:
            return
        args = [METER, tx.serialize().hex()] + [f"{o.nValue}:{o.scriptPubKey.hex()}" for o in tx.spent]
        out = json.loads(subprocess.check_output(args))
        assert all(i["ok"] for i in out["inputs"]), out
        assert_equal(out["weight"], tx.get_weight())
        shape = shape or f"{len(tx.vin)}/{len(tx.vout)}"
        rec = {
            "construction": construction, "step": step, "shape": shape,
            "weight": out["weight"], "vsize": (out["weight"] + 3) // 4,
            "varops": out["total_varops"], "budget": out["budget"],
            "varops_inputs": [i["varops"] for i in out["inputs"]],
            "witness_sizes": [i["witness_size"] for i in out["inputs"]],
            "spends_0xc2": [len(w.scriptWitness.stack) >= 2 and w.scriptWitness.stack[-1][:1] in (b"\xc2", b"\xc3")
                            for w in tx.wit.vtxinwit],
        }
        rec["budget_share"] = rec["varops"] / rec["budget"] if rec["budget"] else 0.0
        self.measurements.append(rec)
        self.log.info(f"    {construction} {step} {shape}: {rec['weight']} WU, {rec['vsize']} vB, "
                      f"{rec['varops']:,} varops / {rec['budget']:,} ({100 * rec['budget_share']:.1f}%)")

    def setup_vault(self, construction, vault_spk, amount=VAULT_AMOUNT):
        """Wang's setup: one wallet input, one vault output."""
        coin, = self.wallet_coins(amount + SETUP_FEE)
        tx = self.sign_wallet(self.tx([(coin, SEQ)], [CTxOut(amount, vault_spk)]), 0)
        self.accept(tx, f"{construction} setup")
        self.measure(construction, "setup", tx)
        return self.mine(tx)[0]

    def premature(self, tx, label):
        self.reject(tx, label, reason="non-BIP68-final")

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
            self.set_leaf(trig, 0, plan.vault_tap, "vault")
            self.sign_wallet(trig, 1)
            if path == "hot":
                for label, mutate in [
                    ("unvault amount -1", lambda t: setattr(t.vout[0], "nValue", t.vout[0].nValue - 1)),
                    ("change to another script", lambda t: setattr(t.vout[1], "scriptPubKey", self.new_spk())),
                    ("extra output", lambda t: t.vout.append(CTxOut(1_000, self.new_spk()))),
                    ("fee input sequence changed", lambda t: setattr(t.vin[1], "nSequence", 0)),
                ]:
                    bad = copy.deepcopy(trig)
                    mutate(bad)
                    self.reject(self.finalize(bad), f"fixed trigger: {label}")
            self.accept(trig, "fixed trigger")
            self.measure(name, "trigger", trig)
            unvault = self.mine(trig)[0]
            fee_coin, = self.wallet_coins(STEP_FEE)
            if path == "hot":
                hot = self.tx([(unvault, DELAY), (fee_coin, SEQ)], [CTxOut(VAULT_AMOUNT, self.new_spk())])
                self.sign_wallet(hot, 1)
                self.set_leaf(hot, 0, plan.unvault_tap, "hot", [self.leaf_sig(hot, 0, plan.hot_leaf)])
                self.sign_wallet(hot, 1)
                self.premature(hot, "fixed hot spend before the delay")
                self.generate(self.nodes[0], DELAY - 1)
                self.accept(hot, "fixed hot spend")
                self.measure(name, "hot", hot)
                self.mine(hot)
            else:
                cold = self.tx([(unvault, plan.seq), (fee_coin, plan.seq)], [copy.deepcopy(plan.cold_out)])
                self.set_leaf(cold, 0, plan.unvault_tap, "cold")
                self.sign_wallet(cold, 1)
                bad = copy.deepcopy(cold)
                bad.vout[0].scriptPubKey = self.new_spk()
                self.reject(self.finalize(bad), "fixed cold spend elsewhere")
                self.accept(cold, "fixed cold spend")
                self.measure(name, "cold", cold)
                self.mine(cold)

    # --- B. full GSR vault ------------------------------------------------------------
    def gsr_trigger(self, plan, inputs, outputs, d_by_input, leaf="trigger"):
        """inputs: [(Coin, seq)], d_by_input: {index: d} for vault inputs, which get the cooldown sequence."""
        tx = self.tx(inputs, outputs)
        for i in d_by_input:
            tx.vin[i].nSequence = plan.cooldown
        script = plan.trigger_leaf if leaf == "trigger" else plan.partial_leaf
        self.finalize(tx)
        for i, d in d_by_input.items():
            self.set_leaf(tx, i, plan.vault_tap, leaf, [d, self.leaf_sig(tx, i, script)])
        return tx

    def keyed(self, tx, i, tap, leaf, key):
        """A leaf whose only witness argument is a signature by key."""
        self.finalize(tx)
        return self.set_leaf(tx, i, tap, leaf, [self.leaf_sig(tx, i, tap.leaves[leaf].script, key=key)])

    def cool(self):
        """Mine until a vault output confirmed in the tip block can be triggered."""
        self.generate(self.nodes[0], COOLDOWN - 1)

    def test_gsr_vault(self):
        self.log.info("B. Full GSR vault")
        name = "GSR full"
        plan = GsrVault(hot=self.hot, watch=self.watch, cold_spk=self.cold_spk, delay=DELAY, max_fee=MAX_FEE, cooldown=COOLDOWN)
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
            if path == "hot":
                self.premature(trig, "trigger before the vault output is COOLDOWN blocks old")
            self.cool()
            if path == "hot":
                other = self.new_spk()
                bad = self.gsr_trigger(plan, ins, [CTxOut(vault.value, plan.unvault_tap(other).scriptPubKey), outs[1]], {0: d})
                self.reject(bad, "trigger: unvault output carries another destination than the witness")
                bad = copy.deepcopy(trig)
                bad.wit.vtxinwit[0].scriptWitness.stack[1] = self.leaf_sig(trig, 0, plan.trigger_leaf, key=generate_privkey())
                self.reject(bad, "trigger: not signed by the hot key")
            self.accept(trig, "trigger 2/2")
            self.measure(name, "trigger", trig)
            unvault = self.mine(trig)[0]
            fee_coin, = self.wallet_coins(STEP_FEE)
            if path == "hot":
                hot = self.tx([(unvault, DELAY), (fee_coin, SEQ)], [CTxOut(unvault.value, d)])
                self.set_leaf(hot, 0, U, "withdraw")
                self.sign_wallet(hot, 1)
                self.premature(hot, "withdraw before the delay")
                self.generate(self.nodes[0], DELAY - 1)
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
                self.set_leaf(cold, 0, U, "recover")
                self.sign_wallet(cold, 1)
                bad = copy.deepcopy(cold)
                bad.vout[0].scriptPubKey = self.new_spk()
                self.reject(self.finalize(bad), "recovery elsewhere")
                skim = MAX_FEE
                bad = self.set_leaf(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - skim, self.cold_spk),
                                                              CTxOut(skim - STEP_FEE, self.new_spk())]), 0, U, "recover")
                self.reject(bad, "keyless recovery skims max_fee to a third party's output")
                self.accept(cold, "recover 2/1")
                self.measure(name, "cold", cold)
                self.mine(cold)

        self.log.info("  Fees from inside the vault and the unvault output, bounded by max_fee and keyed")
        for path in ("hot", "cold"):
            vault = self.setup_vault(name + " (self-funded)", V)
            self.cool()
            ins = [(vault, SEQ)]
            over = self.gsr_trigger(plan, ins, [CTxOut(vault.value - MAX_FEE - 1, U.scriptPubKey)], {0: d})
            if path == "hot":
                self.reject(over, "trigger fee above max_fee")
            at_max = self.gsr_trigger(plan, ins, [CTxOut(vault.value - MAX_FEE, U.scriptPubKey)], {0: d})
            if path == "hot":
                self.accept(at_max, "trigger fee exactly max_fee")
            trig = self.gsr_trigger(plan, ins, [CTxOut(vault.value - STEP_FEE, U.scriptPubKey)], {0: d})
            self.accept(trig, "trigger 1/1, fee from the vault")
            self.measure(name + " (self-funded)", "trigger", trig)
            unvault = self.mine(trig)[0]
            if path == "hot":
                self.generate(self.nodes[0], DELAY - 1)
                hot = self.keyed(self.tx([(unvault, DELAY)], [CTxOut(unvault.value - STEP_FEE, d)]), 0, U, "withdraw_fee", self.hot_key)
                bad = self.keyed(self.tx([(unvault, DELAY)], [CTxOut(unvault.value - MAX_FEE - 1, d)]), 0, U, "withdraw_fee", self.hot_key)
                self.reject(bad, "withdraw fee above max_fee")
                bad = self.keyed(self.tx([(unvault, DELAY)], [CTxOut(unvault.value - STEP_FEE, d)]), 0, U, "withdraw_fee", generate_privkey())
                self.reject(bad, "withdraw fee from inside without the hot key")
                self.accept(hot, "withdraw 1/1, fee from the unvault output")
                self.measure(name + " (self-funded)", "hot", hot)
                self.mine(hot)
            else:
                bad = self.keyed(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - MAX_FEE - 1, self.cold_spk)]), 0, U, "recover_fee", self.watch_key)
                self.reject(bad, "recovery fee above max_fee")
                bad = self.keyed(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - STEP_FEE, self.cold_spk)]), 0, U, "recover_fee", self.hot_key)
                self.reject(bad, "recovery fee from inside without the watchtower key")
                bad = self.set_leaf(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - STEP_FEE, self.cold_spk)]), 0, U, "recover")
                self.reject(bad, "keyless recovery paying its fee from inside")
                cold = self.keyed(self.tx([(unvault, SEQ)], [CTxOut(unvault.value - STEP_FEE, self.cold_spk)]), 0, U, "recover_fee", self.watch_key)
                self.accept(cold, "recover 1/1, fee from the unvault output")
                self.measure(name + " (self-funded)", "cold", cold)
                self.mine(cold)

        self.log.info("  Recovery straight from the vault")
        vault = self.setup_vault(name + " (vault recovery)", V)
        fee_coin, = self.wallet_coins(STEP_FEE)
        bad = self.keyed(self.tx([(vault, SEQ)], [CTxOut(vault.value - STEP_FEE, self.new_spk())]), 0, plan.vault_tap, "recover_fee", self.watch_key)
        self.reject(bad, "vault recovery elsewhere")
        rec = self.set_leaf(self.tx([(vault, SEQ), (fee_coin, SEQ)], [CTxOut(vault.value, self.cold_spk)]), 0, plan.vault_tap, "recover")
        self.finalize(rec)
        self.accept(rec, "vault recovery 2/1, keyless")
        self.measure(name, "vault recovery", rec)
        rec = self.keyed(self.tx([(vault, SEQ)], [CTxOut(vault.value - STEP_FEE, self.cold_spk)]), 0, plan.vault_tap, "recover_fee", self.watch_key)
        self.accept(rec, "vault recovery 1/1, watchtower key")
        self.measure(name, "vault recovery, fee inside", rec)
        self.mine(rec)

        self.log.info("  Partial withdrawal with a forced revault")
        vault = self.setup_vault(name + " (partial)", V)
        self.cool()
        fee_coin, = self.wallet_coins(CHANGE + STEP_FEE)
        w = 3_000_000
        ins = [(vault, SEQ), (fee_coin, SEQ)]       # n_in = 2: unvault at 0, revault at 0 + 2
        good = [CTxOut(w, U.scriptPubKey), CTxOut(CHANGE, self.wallet_spk), CTxOut(vault.value - w, V)]
        part = self.gsr_trigger(plan, ins, good, {0: d}, leaf="partial")
        drain = MAX_FEE + 1
        bad = self.gsr_trigger(plan, ins, [good[0], good[1], CTxOut(vault.value - w - drain, V), CTxOut(drain, self.new_spk())], {0: d}, leaf="partial")
        self.reject(bad, "partial: a fourth output drains the revault by max_fee + 1")
        bad = self.gsr_trigger(plan, ins, [good[0], good[1], CTxOut(vault.value - w, self.new_spk())], {0: d}, leaf="partial")
        self.reject(bad, "partial: remainder to another script")
        bad = self.gsr_trigger(plan, ins, [good[0], CTxOut(vault.value - w, V), good[1]], {0: d}, leaf="partial")
        self.reject(bad, "partial: revault not at index i + input count")
        self.accept(part, "partial trigger 2/3")
        self.measure(name + " (partial)", "trigger", part)
        coins = self.mine(part)
        revault = coins[2]
        # A hot-key thief chaining partial triggers takes at most max_fee per hop;
        # the cooldown stops the next hop until the watchtower has recovered the revault.
        w2 = 2_000_000
        part2 = self.gsr_trigger(plan, [(revault, SEQ)],
                                 [CTxOut(w2, U.scriptPubKey), CTxOut(revault.value - w2 - STEP_FEE, V)], {0: d}, leaf="partial")
        self.premature(part2, "chained partial trigger on a fresh revault (before the cooldown)")
        fee_coin, = self.wallet_coins(STEP_FEE)
        rescue = self.set_leaf(self.tx([(revault, SEQ), (fee_coin, SEQ)], [CTxOut(revault.value, self.cold_spk)]), 0, plan.vault_tap, "recover")
        self.accept(self.finalize(rescue), "watchtower recovers the fresh revault at once")
        self.cool()
        self.accept(part2, "partial trigger 1/2, fee from inside, after the cooldown")
        self.measure(name + " (partial)", "trigger self-funded", part2)
        self.mine(part2)

        self.log.info("  Batched triggers with CURRENT-index pairing")
        v1, v2 = self.fund([(VAULT_AMOUNT, V), (VAULT_AMOUNT, V)])
        h1, h2 = self.fund([(VAULT_AMOUNT, V), (VAULT_AMOUNT, V)])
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
        half = self.gsr_trigger(plan, [(h1, SEQ), (h2, SEQ)],
                                [CTxOut(VAULT_AMOUNT, U.scriptPubKey), CTxOut(1_000, self.new_spk())], {0: d, 1: d})
        self.reject(half, "half-spend: input 1's paired output is not its unvault output")
        self.mine(batch)
        # Negative control: the same leaf checking output 0 instead of the paired output.
        attack = self.gsr_trigger(weak, [(w1, SEQ), (w2, SEQ)], [CTxOut(VAULT_AMOUNT, weak.unvault_tap(d).scriptPubKey)], {0: d, 1: d})
        res = self.accept(attack, "half-spend against output-0 pairing")
        self.log.info(f"    negative control: output-0 pairing ACCEPTS the half-spend, fee {res['fees']['base']} BTC")
        self.rejections.append({"case": "negative control: half-spend against output-0 pairing",
                                "reason": f"ACCEPTED, fee {res['fees']['base']} BTC (half the funds)"})

    # --- C. rate-limited wallet ------------------------------------------------------
    def rl_tx(self, rl, coin, start, spent, leaf, succ_value, succ_state, pay, locktime=0, seq=None):
        if seq is None:
            seq = rl.period if leaf == "new_period" else SEQ
        outs = [CTxOut(succ_value, rl.tap(*succ_state).scriptPubKey), CTxOut(pay, self.new_spk())]
        tx = self.tx([(coin, seq)], outs, locktime=locktime)
        tap = rl.tap(start, spent)
        script = rl.spend_leaf if leaf == "spend" else rl.new_period_leaf
        return self.set_leaf(tx, 0, tap, leaf, [self.leaf_sig(tx, 0, script), num_bytes(start), num_bytes(spent)])

    def test_rate_limited_wallet(self):
        self.log.info("C. Rate-limited wallet: at most X sats per period")
        node = self.nodes[0]
        X, P = 1_000_000, DELAY
        rl = RateLimitedWallet(hot=self.hot, watch=self.watch, cold_spk=self.cold_spk, limit=X, period=P, max_fee=MAX_FEE)
        S = node.getblockcount()
        coin, = self.fund([(VAULT_AMOUNT, rl.tap(S, 0).scriptPubKey)])
        fee = STEP_FEE

        a = 400_000
        tx = self.rl_tx(rl, coin, S, 0, "spend", coin.value - a, (S, a), a - fee)
        bad = self.rl_tx(rl, coin, S, 0, "spend", coin.value - (X + 1), (S, X + 1), X + 1 - fee)
        self.reject(bad, "wallet: one spend of X + 1")
        bad = self.rl_tx(rl, coin, S, 0, "spend", coin.value - a, (S, 0), a - fee)
        self.reject(bad, "wallet: successor resets the spent counter")
        self.accept(tx, "wallet spend")
        self.measure("GSR rate-limited wallet", "spend", tx)
        coin = self.mine(tx)[0]

        b = X - a + 1
        bad = self.rl_tx(rl, coin, S, a, "spend", coin.value - b, (S, a + b), b - fee)
        self.reject(bad, "wallet: second spend in the period exceeds X")
        b = X - a
        tx = self.rl_tx(rl, coin, S, a, "spend", coin.value - b, (S, a + b), b - fee)
        self.accept(tx, "wallet second spend up to X")
        coin = self.mine(tx)[0]
        spent = X

        c = 900_000
        lt = node.getblockcount()
        bad = self.rl_tx(rl, coin, S, spent, "new_period", coin.value - c, (lt, c), c - fee, locktime=lt)
        self.premature(bad, "wallet: new period from an output younger than P")
        # Dormancy: three periods pass, so a past-locktime chain would try to spend 3X at once.
        self.generate(node, S + 3 * P - node.getblockcount())
        lt = S + P - 1
        bad = self.rl_tx(rl, coin, S, spent, "new_period", coin.value - c, (lt, c), c - fee, locktime=lt)
        self.reject(bad, "wallet: new period with nLockTime before start + P")
        ts = LOCKTIME_THRESHOLD + S + P
        bad = self.rl_tx(rl, coin, S, spent, "new_period", coin.value - c, (ts, c), c - fee, locktime=ts)
        self.reject(bad, "wallet: new period with a time-based locktime")
        lt = S + P
        bad = self.rl_tx(rl, coin, S, spent, "new_period", coin.value - c, (lt, c), c - fee, locktime=lt, seq=0xFFFFFFFF)
        self.reject(bad, "wallet: new period with a final sequence (locktime unenforced)")
        bad = self.rl_tx(rl, coin, S, spent, "new_period", coin.value - (X + 1), (lt, X + 1), X + 1 - fee, locktime=lt)
        self.reject(bad, "wallet: new period spends X + 1")
        tx = self.rl_tx(rl, coin, S, spent, "new_period", coin.value - c, (lt, c), c - fee, locktime=lt)
        self.accept(tx, "wallet new period (backdated nLockTime S + P)")
        self.measure("GSR rate-limited wallet", "new period", tx)
        coin = self.mine(tx)[0]
        start, spent = lt, c
        # The reviewer's burst: chain the next idle period at once with nLockTime S + 2P.
        lt2 = S + 2 * P
        bad = self.rl_tx(rl, coin, start, spent, "new_period", coin.value - c, (lt2, c), c - fee, locktime=lt2)
        self.premature(bad, "wallet: chained new period spending a second idle period at once")
        bad = self.rl_tx(rl, coin, start, spent, "spend", coin.value - (X - c + 1), (start, X + 1), X - c + 1 - fee)
        self.reject(bad, "wallet: spend in the new period above X")

        tap = rl.tap(start, spent)
        rec = self.keyed(self.tx([(coin, SEQ)], [CTxOut(coin.value - fee, self.cold_spk)]), 0, tap, "recover", self.watch_key)
        bad = self.keyed(self.tx([(coin, SEQ)], [CTxOut(coin.value - fee, self.new_spk())]), 0, tap, "recover", self.watch_key)
        self.reject(bad, "wallet: recovery elsewhere")
        bad = self.keyed(self.tx([(coin, SEQ)], [CTxOut(coin.value - fee, self.cold_spk)]), 0, tap, "recover", generate_privkey())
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

    def keyed_all(self, tx, tap, leaf, key):
        """keyed() for every input that spends tap."""
        self.finalize(tx)
        script = tap.leaves[leaf].script
        for i, spent in enumerate(tx.spent):
            if spent.scriptPubKey == tap.scriptPubKey:
                self.set_leaf(tx, i, tap, leaf, [self.leaf_sig(tx, i, script, key=key)])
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

        def mtrig(outs, m=0, dd=d, key=None, inputs=ins):
            return self.merge_inputs(plan, self.tx(inputs, outs), "merge_trigger", m, d=dd, key=key)

        good = mtrig([CTxOut(total - 3 * STEP_FEE, U.scriptPubKey)])
        self.premature(good, "merge trigger before the coins are COOLDOWN blocks old")
        self.cool()
        self.reject(mtrig([CTxOut(total - MAX_FEE - 1, U.scriptPubKey)]), "merge trigger: output below the group total less max_fee")
        self.reject(mtrig([CTxOut(total - 3 * STEP_FEE, plan.unvault_tap(self.new_spk()).scriptPubKey)]),
                    "merge trigger: output carries another destination than the witness")
        self.reject(mtrig([CTxOut(total - 3 * STEP_FEE, U.scriptPubKey)], key=generate_privkey()), "merge trigger: not signed by the hot key")
        bad = copy.deepcopy(good)
        bad.wit.vtxinwit[0].scriptWitness.stack.insert(0, b"")
        self.reject(bad, "merge trigger: extra witness item (shifts the scan's stack base)")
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
        bad = mtrig([CTxOut(total - MAX_FEE - 1, U.scriptPubKey)])
        self.set_leaf(bad, 0, plan.vault_tap, "trigger", [d, self.leaf_sig(bad, 0, plan.trigger_leaf)])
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
        bad = copy.deepcopy(rgood)
        bad.wit.vtxinwit[0].scriptWitness.stack.insert(0, b"")
        self.reject(bad, "merge recovery (keyless): extra witness item")

        def mrec_fee(out):
            return self.merge_inputs(plan, self.tx([(x, SEQ) for x in c], [CTxOut(out, cold)]), "merge_recover_fee", 0)
        self.reject(mrec_fee(total - MAX_FEE - 1), "merge recovery fee above max_fee")
        ok = mrec_fee(total - MAX_FEE)
        self.accept(ok, "merge recovery fee exactly max_fee")
        bad = copy.deepcopy(ok)
        bad.wit.vtxinwit[1].scriptWitness.stack.insert(0, b"")
        self.reject(bad, "merge recovery (watchtower): extra witness item")

        # Collisions with other contracts' coins.
        victim, = self.fund([(VA, P)])
        plan2 = MergeVault(bound=MERGE_BOUND, **{**kw, "hot": compute_xonly_pubkey(generate_privkey())[0]})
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
            prx = self.keyed_all(self.tx([(x, SEQ) for x in pr], [CTxOut(VA - STEP_FEE, cold)] * n),
                                 paired.vault_tap, "recover_fee", self.watch_key)
            self.accept(prx, f"paired recovery {n}/{n}, watchtower key")
            self.measure("GSR paired", "recover", prx)
            if n == 1:
                single = self.gsr_trigger(plan, [(x, SEQ) for x in mr], [CTxOut(VA - STEP_FEE, U.scriptPubKey)], {0: d})
                self.accept(single, "merge vault, single-coin trigger leaf 1/1")
                self.measure("GSR merge (single-coin leaf)", "trigger", single)
                single = self.keyed(self.tx([(mt[0], SEQ)], [CTxOut(VA - STEP_FEE, cold)]), 0, plan.vault_tap, "recover_fee", self.watch_key)
                self.accept(single, "merge vault, single-coin recover_fee leaf 1/1")
                self.measure("GSR merge (single-coin leaf)", "recover", single)
            unvaults[n] = (self.mine(mtx)[0], self.mine(ptx))
            self.mine(mrx)
            self.mine(prx)

        self.generate(self.nodes[0], DELAY)
        for n, (mu, pus) in unvaults.items():
            if n == 1:
                wtx = self.keyed(self.tx([(mu, DELAY)], [CTxOut(mu.value - STEP_FEE, d)]), 0, U, "withdraw_fee", self.hot_key)
                self.accept(wtx, "withdraw of a merged unvault output 1/1")
                self.measure("GSR merge", "withdraw", wtx)
            ptx = self.keyed_all(self.tx([(x, DELAY) for x in pus], [CTxOut(x.value - STEP_FEE, d) for x in pus]),
                                 U, "withdraw_fee", self.hot_key)
            self.accept(ptx, f"paired withdraw {n}/{n}")
            self.measure("GSR paired", "withdraw", ptx)

    def run_test(self):
        self.setup_wallet()
        self.activate()
        assert NUMS == bytes.fromhex("50929b74c1a04954b78b4b6035e97a5e078a5a0f28ec96d547bfee9ace803ac0")
        self.test_fixed_template()
        self.test_gsr_vault()
        self.test_rate_limited_wallet()
        self.test_merge()
        if self.options.measure:
            os.makedirs(os.path.dirname(RESULTS), exist_ok=True)
            with open(RESULTS, "w") as f:
                json.dump({"node": "jmoik/bitcoin gsr @ ad6c16f", "delay": DELAY, "cooldown": COOLDOWN, "max_fee": MAX_FEE,
                           "measurements": self.measurements, "rejections": self.rejections}, f, indent=1)
            self.log.info(f"wrote {RESULTS}")


if __name__ == "__main__":
    GsrVaultTest(__file__).main()
