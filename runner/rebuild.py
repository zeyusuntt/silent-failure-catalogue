"""Rebuild existing public fixtures from raw recordings without live sessions.

    python3 runner/rebuild.py <raw root>

A fixture is published only after redaction and a final scan including preserved metadata.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import tempfile

import redact

ROOT = Path(__file__).resolve().parent.parent


def _same_files(left: Path, right: Path) -> bool:
    def files(folder):
        return {path.relative_to(folder): path.read_bytes()
                for path in folder.rglob("*") if path.is_file()}
    return files(left) == files(right)


def _rebuild_fixture(raw_root: Path, dest: Path) -> str:
    scenario = json.loads((dest.parents[2] / "scenario.json").read_text())
    meta = json.loads((dest / "meta.json").read_text())
    raw_name = f"{scenario['id']}-{dest.name}-{meta['recorded']}"
    if any(separator in raw_name for separator in ("/", "\\")):
        raise ValueError("invalid raw recording name")
    raw = raw_root / raw_name
    if not raw.is_dir():
        raise FileNotFoundError(f"missing raw recording {raw.name}")
    codex = json.loads((raw / "ledger.json").read_text()).get("target", {}).get("agent") == "codex"
    # Codex raw recordings do not promise a prompts file. Never trust text discovered
    # in a rollout (or an arbitrary raw prompts file) as a scenario prompt.
    prompts = [] if codex else json.loads((raw / "prompts.json").read_text())
    if not isinstance(prompts, list) or any(not isinstance(prompt, str) for prompt in prompts):
        raise ValueError("prompts.json must contain a list of strings")
    temporary = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}-rebuild-"))
    preserve_recovery = False
    try:
        staged = temporary / "rebuilt"
        redact.build(raw, staged, scenario["id"], set(prompts))
        meta["redactor"] = 2
        (staged / "meta.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
        hits = redact.scan(staged, redact.deny_terms())
        if hits:
            raise redact.Leak(f"{len(hits)} deny-list hit(s) after metadata: {hits[:5]}")
        if _same_files(dest, staged):
            return "unchanged"
        backup = temporary / "original"
        dest.rename(backup)
        try:
            staged.rename(dest)
        except BaseException:
            try:
                backup.rename(dest)
            except OSError as exc:
                preserve_recovery = True
                raise RuntimeError(f"could not restore fixture; recovery copy at {backup}") from exc
            raise
    finally:
        if not preserve_recovery:
            shutil.rmtree(temporary)
    return "changed"


def rebuild(raw_root: Path, root: Path = ROOT) -> int:
    """Report each existing dev/eval fixture; return nonzero if any rebuild fails."""
    raw_root, root = Path(raw_root), Path(root)
    failed = False
    for dest in sorted((root / "scenarios").glob("*/fixtures/*/*")):
        if (not dest.is_dir() or dest.name not in ("dev", "eval") or
                not dest.parent.name.startswith(("claude-code-", "codex-"))):
            continue
        relative = dest.relative_to(root)
        try:
            status = _rebuild_fixture(raw_root, dest)
        except Exception as exc:
            failed = True
            print(f"failed {relative}: {type(exc).__name__}: {exc}")
        else:
            print(f"{status} {relative}")
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_root", type=Path)
    args = parser.parse_args()
    return rebuild(args.raw_root)


if __name__ == "__main__":
    raise SystemExit(main())
