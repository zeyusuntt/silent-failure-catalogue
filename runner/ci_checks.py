#!/usr/bin/env python3
"""Checks CI runs on every push, standard library only. Exit 0 only when all pass.

1. unit tests;
2. layout: every scenario has a scenario.json with the fields SPEC.md section 3 requires, and every
   ranked scenario has a `dev` and an `eval` recording;
3. privacy: no recording holds a home path, an email address, an account field or a token file;
4. the frozen bundle: BUNDLE.json matches every listed frozen behavior input;
5. determinism: the baselines scored twice give byte-identical results.

    python3 runner/ci_checks.py [--skip-determinism]
    python3 runner/ci_checks.py --freeze
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINES = ["claude-agents-state", "reference-poller", "job-file-reader", "codex-rollout-reader"]
LEAKS = [re.compile(p) for p in (r"/Users/", r"/home/(?!sfc\b)[a-z]", r"[\w.+-]+@[\w-]+\.[a-z]{2,}",
                                  r"accountUuid", r"organizationUuid", r"peerToken",
                                  r"messagingSocketPath", r"bridgeSessionId\": \"")]
failures: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        failures.append(what)


def _local_only(adapter: Path) -> bool:
    """A local-only adapter ("ci": false) is never official and never public, so it is not frozen.
    An unreadable adapter.json counts as a CI adapter: it stays frozen."""
    try:
        return json.loads((adapter / "adapter.json").read_text()).get("ci", True) is False
    except (OSError, ValueError, AttributeError):
        return False


def bundle_files(root: Path | None = None) -> list[Path]:
    root = root or ROOT
    files = set(root.glob("scenarios/*/scenario.json"))
    files.update(p for p in root.glob("scenarios/*/fixtures/*/eval/**/*") if p.is_file())
    files.update(root.glob("runner/*.py"))
    for folder in ("shim", "clockshim"):
        files.update(p for p in (root / "runner" / folder).glob("*") if p.is_file())
    for name in ("detect", "adapter.json", "requirements.txt", "install.sh"):
        files.update(p for p in root.glob(f"adapters/detectors/*/{name}") if not _local_only(p.parent))
    return sorted(p for p in files if p.is_file())


def bundle_manifest(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in bundle_files(root)}


def validate_bundle(root: Path) -> tuple[bool, list[str]]:
    """Validate frozen entries; report later additions without silently freezing them."""
    path = root / "BUNDLE.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"cannot read BUNDLE.json: {exc}"]
    if not isinstance(manifest, dict) or not manifest:
        return False, ["invalid BUNDLE.json: expected a nonempty path-to-sha256 object"]
    for rel, digest in manifest.items():
        if (not isinstance(rel, str) or not rel or Path(rel).is_absolute()
                or any(part in ("", ".", "..") for part in rel.split("/"))
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            return False, [f"invalid BUNDLE.json entry: {rel!r}"]
    errors = []
    for rel, digest in sorted(manifest.items()):
        target = root / rel
        try:
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError:
            errors.append(f"frozen input missing or unreadable: {rel}")
            continue
        if actual != digest:
            errors.append(f"frozen input changed: {rel}")
    additions = sorted(p.relative_to(root).as_posix() for p in bundle_files(root)
                       if p.relative_to(root).as_posix() not in manifest)
    messages = errors + [f"new input allowed (not frozen): {rel}" for rel in additions]
    return not errors, messages


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--freeze" in argv:
        manifest = bundle_manifest(ROOT)
        if not manifest:
            print("cannot freeze an empty bundle", file=sys.stderr)
            return 1
        (ROOT / "BUNDLE.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                                          encoding="utf-8")
        print(f"wrote BUNDLE.json ({len(manifest)} inputs)")
        return 0
    failures.clear()
    tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                           cwd=ROOT, capture_output=True, text=True)
    check(tests.returncode == 0, "unit tests " + (tests.stderr.strip().splitlines() or [""])[-1])

    for path in sorted(ROOT.glob("scenarios/*/scenario.json")):
        s = json.loads(path.read_text())
        need = {"id", "title", "track", "provenance", "postconditions"}
        if not s.get("control"):
            need |= {"class", "expect", "incident"}
        missing = sorted(need - set(s))
        check(not missing, f"{s.get('id', path.parent.name)}: fields {missing or 'complete'}")
        if s.get("track") == "ranked":
            for copy in ("dev", "eval"):
                found = list(path.parent.glob(f"fixtures/*/{copy}/frames.jsonl"))
                check(bool(found), f"{s['id']}: {copy} recording present")

    hits = []
    for path in sorted(ROOT.glob("scenarios/*/fixtures/**/*")):
        if path.is_file():
            text = path.read_bytes().decode("utf-8", "replace")
            hits += [f"{path.relative_to(ROOT)}: {p.pattern}" for p in LEAKS if p.search(text)]
            if path.name.endswith(".key"):
                hits.append(f"{path.relative_to(ROOT)}: a key file")
    check(not hits, "privacy scan of recordings" + (": " + "; ".join(hits[:5]) if hits else ""))

    frozen, diagnostics = validate_bundle(ROOT)
    check(frozen, "frozen bundle matches BUNDLE.json")
    for message in diagnostics:
        print(message)

    if "--skip-determinism" not in argv:
        for d in BASELINES:
            runs = [subprocess.run([sys.executable, str(ROOT / "runner" / "sfc.py"), "score",
                                    "--detector", d, "--stdout"], capture_output=True)
                    for _ in range(2)]
            same = runs[0].returncode == 0 and runs[0].stdout == runs[1].stdout
            check(same, f"{d}: two runs byte-identical")

    print(f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
