#!/bin/sh
# Build varops_meter against the prebuilt gsr static libraries (jmoik/bitcoin gsr @ ad6c16f).
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${GSR_ROOT:-/Users/julian/Code/bitcoin/projects/gsr-stark-verifier}
SRC=$ROOT/bitcoin/src
BUILD=$ROOT/build/bitcoin
c++ -O2 -std=c++20 -I"$BUILD/src" -I"$SRC" -I"$SRC/secp256k1/include" \
  "$HERE/varops_meter.cpp" -o "$HERE/varops_meter" \
  "$BUILD/lib/libbitcoin_common.a" "$BUILD/lib/libbitcoin_consensus.a" \
  "$BUILD/lib/libbitcoin_util.a" "$BUILD/lib/libbitcoin_clientversion.a" "$BUILD/lib/libbitcoin_crypto.a" \
  "$BUILD/src/univalue/libunivalue.a" "$BUILD/src/secp256k1/lib/libsecp256k1.a"
echo "built $HERE/varops_meter"
