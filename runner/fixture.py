"""Fixture files: frames.jsonl, blobs/, truth.jsonl, roles.json (SPEC.md section 4).

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path


def _blob_name(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_relpath(rel: str, root: Path) -> None:
    """A frame's file must stay inside the world: relative, no `..`, no empty part."""
    parts = rel.split("/")
    if rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"{root}: unsafe path in a frame: {rel!r}")


@dataclass
class Frame:
    t: float
    files: dict[str, dict]  # relpath -> {"blob": sha, "mtime": float}
    commands: dict[str, dict] = field(default_factory=dict)  # cmd -> {"blob": sha, "exit": int}
    procs: list[int] = field(default_factory=list)  # recorded pids alive at this frame (remapped)
    captured: list[float] | None = None  # capture start and end, when the recorder knows them


@dataclass
class Fixture:
    root: Path
    frames: list[Frame]
    truth: list[dict]
    roles: dict[str, dict]

    def blob(self, name: str) -> bytes:
        return (self.root / "blobs" / name).read_bytes()


def load(root: Path) -> Fixture:
    root = Path(root)
    frames = []
    for line in (root / "frames.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        for rel in raw.get("files", {}):
            _check_relpath(rel, root)
        frames.append(Frame(t=float(raw["t"]), files=raw.get("files", {}),
                            commands=raw.get("commands", {}),
                            procs=[int(p) for p in raw.get("procs", [])],
                            captured=raw.get("captured")))
    if any(b.t < a.t for a, b in zip(frames, frames[1:])):
        raise ValueError(f"{root}: frames are not in time order")
    truth = []
    truth_path = root / "truth.jsonl"
    if truth_path.exists():
        truth = [json.loads(line) for line in truth_path.read_text(encoding="utf-8").splitlines()
                 if line.strip()]
    roles = json.loads((root / "roles.json").read_text(encoding="utf-8"))
    return Fixture(root=root, frames=frames, truth=truth, roles=roles)


class Writer:
    """Builds a fixture: used by the recorder and by tests."""

    def __init__(self, root: Path):
        self.root = Path(root)
        (self.root / "blobs").mkdir(parents=True, exist_ok=True)
        self._frames: list[str] = []
        self._truth: list[str] = []

    def put(self, data: bytes) -> str:
        name = _blob_name(data)
        path = self.root / "blobs" / name
        if not path.exists():
            path.write_bytes(data)
        return name

    def frame(self, t: float, files: dict[str, tuple[bytes, float]],
              commands: dict[str, tuple[bytes, int]] | None = None,
              procs: list[int] | None = None, captured: list[float] | None = None) -> None:
        for rel in files:
            _check_relpath(rel, self.root)
        entry = {"t": t,
                 "files": {rel: {"blob": self.put(data), "mtime": mtime}
                           for rel, (data, mtime) in sorted(files.items())},
                 "commands": {cmd: {"blob": self.put(out), "exit": code}
                              for cmd, (out, code) in sorted((commands or {}).items())},
                 "procs": sorted(procs or [])}
        if captured is not None:
            entry["captured"] = captured
        self._frames.append(json.dumps(entry, sort_keys=True))

    def truth(self, t: float, event: str, **extra) -> None:
        self._truth.append(json.dumps({"t": t, "event": event, **extra}, sort_keys=True))

    def close(self, roles: dict[str, dict]) -> None:
        (self.root / "frames.jsonl").write_text("".join(f + "\n" for f in self._frames),
                                                encoding="utf-8")
        (self.root / "truth.jsonl").write_text("".join(t + "\n" for t in self._truth),
                                               encoding="utf-8")
        (self.root / "roles.json").write_text(json.dumps(roles, indent=1, sort_keys=True) + "\n",
                                              encoding="utf-8")
