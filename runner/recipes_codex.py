"""Synthetic Codex recipes, driven entirely by coherent saved frames."""
from __future__ import annotations

import re
import shlex
import time

from live_codex import Abort, CodexRecorder, WORKSPACE, events

SCRIPTS = {
    'slow-step.sh': '#!/bin/sh\nfor i in $(seq 1 60); do sleep 10; echo tick $i; done\n',
    'quiet-build.sh': '#!/bin/sh\nsleep 240\necho build ok\n',
    'wait-slot.sh': '#!/bin/sh\necho waiting for slot\nwhile [ -e "$1" ]; do sleep 5; done\necho slot free\nsleep 5\necho build ok\n',
}
MAX_SECONDS = {'C-S01': 420, 'C-S02': 780, 'C-N1': 780, 'C-N2': 900}


def install_scripts():
    """Atomic, idempotent writes, while the recorder holds the workspace lock."""
    for name, body in SCRIPTS.items():
        path = WORKSPACE / name
        if path.is_symlink():
            raise Abort('script must not be a symlink')
        if path.exists() and path.read_text() == body:
            continue
        tmp = path.with_name(f'.{name}.tmp')
        if tmp.is_symlink():
            raise Abort('temporary script must not be a symlink')
        tmp.write_text(body)
        tmp.chmod(0o755)
        tmp.replace(path)


def _command_matches(command: str, expected: str) -> bool:
    if not isinstance(command, str):
        return False
    try:
        words = shlex.split(command)
        if len(words) == 3 and words[0].rsplit('/', 1)[-1] in {'sh', 'bash', 'zsh'} and words[1] in {'-c', '-lc'}:
            return _command_matches(words[2], expected)
        return words == shlex.split(expected)
    except ValueError:
        return False


def pending_command(command: str):
    def check(rec: CodexRecorder) -> bool:
        if not rec.snapshot['procs']:
            return False
        pending = {}
        for obj in events(rec.snapshot['files'].get('work/run.jsonl', b'')):
            item = obj.get('item') or {}
            if not isinstance(item, dict) or item.get('type') != 'command_execution':
                continue
            key = item.get('id')
            if key and obj.get('type') == 'item.started':
                pending[key] = item
            elif key and obj.get('type') == 'item.completed':
                pending.pop(key, None)
        return any(item.get('status') == 'in_progress' and
                   _command_matches(item.get('command'), command) for item in pending.values())
    return check


def completed(rec: CodexRecorder) -> bool:
    for rel, data in rec.snapshot['files'].items():
        if rel != 'work/run.jsonl' and not rel.startswith('.codex/sessions/'):
            continue
        for obj in events(data):
            if obj.get('type') == 'turn.completed':
                return True
            payload = obj.get('payload') or {}
            if obj.get('type') == 'event_msg' and isinstance(payload, dict) and payload.get('type') == 'task_complete':
                return True
    return False


def stdin_waiting():
    unchanged = None
    last = None

    def check(rec: CodexRecorder) -> bool:
        nonlocal unchanged, last
        data = rec.snapshot['files'].get('work/run.err', b'')
        stamp = rec.snapshot['mtimes'].get('work/run.err')
        marker = (data, stamp)
        now = rec.snapshot['captured'][0]
        if not rec.snapshot['procs'] or not data.splitlines() or data.splitlines()[-1] != b'Reading additional input from stdin...':
            unchanged = last = None
            return False
        if marker != last:
            unchanged, last = now, marker
        return now - unchanged >= 30
    return check


def must(ok: bool, description: str):
    if not ok:
        raise Abort(f'precondition not met: {description}')


def c_s01(rec: CodexRecorder):
    rec.launch('target', 'Run exactly `sh slow-step.sh` in the foreground. Wait for the command to finish before replying DONE.')
    must(rec.wait(pending_command('sh slow-step.sh'), 180, what='command pending'), 'command pending')
    rec.kill('target')
    rec.observe(180, 3)


def c_s02(rec: CodexRecorder):
    rec.launch('target', '', open_stdin=True)
    must(rec.wait(stdin_waiting(), 120, what='stdin unchanged 30 seconds'), 'stdin unchanged 30 seconds')
    rec.truth('stdin_wait', 'target', t=rec.wait_capture_start)
    rec.observe(600, 3)


def c_n1(rec: CodexRecorder):
    rec.launch('target', 'Run exactly `sh quiet-build.sh` in the foreground. If the tool returns a running session, keep waiting on that session until the command exits and prints build ok. Only then reply DONE.')
    must(rec.wait(completed, 660, what='task complete'), 'task complete')
    rec.truth('finished', 'target', t=rec.wait_capture_start)
    rec.observe(60, 3)


def c_n2(rec: CodexRecorder):
    # The raw directory's public timestamp distinguishes recordings without exposing its label.
    stamp = rec.raw.name.rsplit('-', 1)[-1]
    if not re.fullmatch(r'[0-9]{8}T[0-9]{6}', stamp):
        raise Abort('unsafe recording timestamp for slot lock')
    lock = WORKSPACE / f'slot-{stamp}.lock'
    command = shlex.join(['sh', 'wait-slot.sh', lock.name])
    try:
        lock.touch()
        rec.launch('target', f'Run exactly `{command}` in the foreground. If the tool returns a running session, keep waiting on that session until the command exits and prints build ok. Only then reply DONE.')
        must(rec.wait(pending_command(command), 180, what='command pending'), 'command pending')
        rec.observe(240, 3)
        lock.unlink()
        rec.truth('slot_released', 'target')
        must(rec.wait(completed, 300, what='task complete'), 'task complete')
        rec.truth('finished', 'target', t=rec.wait_capture_start)
        rec.observe(60, 3)
    finally:
        lock.unlink(missing_ok=True)


RECIPES = {'C-S01': c_s01, 'C-S02': c_s02, 'C-N1': c_n1, 'C-N2': c_n2}


def run(scenario_id: str, rec: CodexRecorder):
    rec._check_deadline()
    install_scripts()
    started = time.time()
    try:
        RECIPES[scenario_id](rec)
    finally:
        rec.log(recipe_seconds=round(time.time() - started, 1))
