#!/bin/sh
# Run the GSR vault regtest suite against jmoik/bitcoin gsr @ ad6c16f.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
GSR_ROOT=${GSR_ROOT:-/Users/julian/Code/bitcoin/projects/gsr-stark-verifier}
export GSR_ROOT
[ -x "$HERE/tools/varops_meter" ] || sh "$HERE/tools/build_meter.sh"
python3 "$HERE/test/feature_gsr_vault.py" --configfile="$GSR_ROOT/build/bitcoin/test/config.ini" "$@"
python3 "$HERE/tools/report.py"
