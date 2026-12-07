#!/bin/sh
# Build the public copy of the catalogue: a brand-new repository with one commit, from the tracked
# tree of HEAD, without the private planning (docs/, progress.md) and without local-only adapters
# (adapter.json "ci": false, whose artifacts are not public). The private repository is never pushed.
#
# Usage: scripts/export-public.sh <new empty folder>
set -eu
dest="$1"
src="$(cd "$(dirname "$0")/.." && pwd)"
[ ! -e "$dest" ] || { echo "$dest exists" >&2; exit 2; }
mkdir -p "$dest"
git -C "$src" archive HEAD | tar -x -C "$dest"
rm -rf "$dest/docs" "$dest/progress.md" "$dest/runner/record_when_idle.sh"
for adapter in "$dest"/adapters/detectors/*/; do
  info=$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get('ci', True), d['name'], d['version'])" "$adapter/adapter.json")
  set -- $info
  if [ "$1" != "True" ]; then
    rm -rf "$adapter" "$dest/results/$2/$3.json"
    echo "left out local-only adapter: $(basename "$adapter") (results/$2/$3.json)"
  fi
done
cd "$dest"
# The board and the README table must show only the rows that stay public; CI regenerates the
# board and fails if results/ differs.
python3 runner/sfc.py board > /dev/null
python3 scripts/readme_board.py "$dest"
git init -q -b main
git add -A
git -c user.name="Zeyu Sun" -c user.email=zeyusuntt@users.noreply.github.com \
  commit -q -m "Silent failure catalogue $(sed -n 's/^CATALOGUE_VERSION = "\(.*\)"$/\1/p' runner/sfc.py)"
git config push.default nothing
echo "public copy: $dest ($(git rev-parse --short HEAD))"
if ! python3 runner/ci_checks.py --skip-determinism > ci-checks.log 2>&1; then
  grep FAIL ci-checks.log >&2; rm -f ci-checks.log; echo "checks FAILED in the public copy" >&2; exit 1
fi
tail -1 ci-checks.log; rm -f ci-checks.log
