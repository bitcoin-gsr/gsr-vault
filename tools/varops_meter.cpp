// Exact per-input varops of a complete transaction, measured with the gsr
// branch's own interpreter (linked from its static libraries).
//
// Usage: varops_meter <tx_hex> <amount>:<spk_hex> [<amount>:<spk_hex> ...]
// Prints one JSON object: weight, budget, and per input the varops charged,
// whether it verifies under the transaction's own shared budget, and its error.

#include <core_io.h>
#include <policy/policy.h>
#include <primitives/transaction.h>
#include <script/interpreter.h>
#include <script/script_error.h>
#include <script/varops.h>
#include <util/strencodings.h>

#include <cstdio>
#include <iostream>
#include <string>
#include <vector>

int main(int argc, char** argv)
{
    if (argc < 3) {
        std::cerr << "usage: varops_meter <tx_hex> <amount>:<spk_hex>...\n";
        return 2;
    }
    CMutableTransaction mtx;
    if (!DecodeHexTx(mtx, argv[1])) {
        std::cerr << "bad tx hex\n";
        return 2;
    }
    const CTransaction tx{mtx};
    std::vector<CTxOut> spent;
    for (int i = 2; i < argc; ++i) {
        const std::string arg{argv[i]};
        const auto colon{arg.find(':')};
        const auto spk{ParseHex(arg.substr(colon + 1))};
        spent.emplace_back(std::stoll(arg.substr(0, colon)), CScript(spk.begin(), spk.end()));
    }
    if (spent.size() != tx.vin.size()) {
        std::cerr << "need one spent output per input\n";
        return 2;
    }

    PrecomputedTransactionData txdata;
    txdata.Init(tx, std::vector<CTxOut>{spent}, /*force=*/true);
    const uint64_t budget{GetTransactionVaropsBudget(tx, spent)};
    const script_verify_flags flags{STANDARD_SCRIPT_VERIFY_FLAGS};

    // The transaction's own budget, shared by its inputs in order.
    varops::Budget shared{budget};
    std::cout << "{\"weight\":" << GetTransactionWeight(tx) << ",\"budget\":" << budget << ",\"inputs\":[";
    uint64_t total{0};
    for (size_t i = 0; i < tx.vin.size(); ++i) {
        const TransactionSignatureChecker checker{&tx, static_cast<unsigned>(i), spent[i].nValue, txdata, MissingDataBehavior::FAIL};
        constexpr uint64_t HUGE_BUDGET{uint64_t{1} << 62};
        varops::Budget alone{HUGE_BUDGET};
        ScriptError err_alone{SCRIPT_ERR_OK};
        const bool ok_alone{VerifyScript(tx.vin[i].scriptSig, spent[i].scriptPubKey, &tx.vin[i].scriptWitness, flags, checker, &err_alone, alone)};
        const uint64_t used{HUGE_BUDGET - alone.Remaining()};
        total += used;
        ScriptError err{SCRIPT_ERR_OK};
        const bool ok{VerifyScript(tx.vin[i].scriptSig, spent[i].scriptPubKey, &tx.vin[i].scriptWitness, flags, checker, &err, shared)};
        if (i) std::cout << ",";
        std::cout << "{\"varops\":" << used << ",\"witness_size\":" << ::GetSerializeSize(tx.vin[i].scriptWitness.stack)
                  << ",\"ok_unbounded\":" << (ok_alone ? "true" : "false")
                  << ",\"ok\":" << (ok ? "true" : "false") << ",\"error\":\"" << ScriptErrorString(ok ? err_alone : err) << "\"}";
    }
    std::cout << "],\"total_varops\":" << total << "}\n";
    return 0;
}
