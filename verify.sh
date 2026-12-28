#!/bin/sh
# The verifier: proof that the simulator still works.   ./verify.sh          tests and lint
#                                                       ./verify.sh --live   and the real pages in a browser, with
#                                                                            screenshots saved to proof/<time>/
# A task is done only when this passes (CLAUDE.md). It starts nothing: --live needs ./start_all.sh to be running.
cd "$(dirname "$0")" || exit 1
FAIL=0
echo "== tests"
.venv/bin/python -m unittest discover tests > .verify_tests.log 2>&1 || FAIL=1
tail -4 .verify_tests.log | grep -E "^(Ran|OK|FAILED)"
[ $FAIL = 1 ] && grep -E "^(FAIL|ERROR):" .verify_tests.log
echo "== lint"
if command -v uvx >/dev/null; then uvx ruff check . || FAIL=1; else echo "uvx is not installed: lint skipped"; FAIL=1; fi
if [ "$1" = "--live" ]; then
  echo "== live pages"
  .venv/bin/python verify_live.py || FAIL=1
fi
[ $FAIL = 0 ] && echo "VERIFIED" || echo "NOT VERIFIED"
exit $FAIL
