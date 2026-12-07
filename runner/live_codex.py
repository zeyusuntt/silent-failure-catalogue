"""Owned-process Codex recordings. No CLI discovery or private Codex database reads."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import time
from pathlib import Path

WORKSPACE = Path('/private/tmp/sfc-codex')


class Abort(RuntimeError):
    pass


def proc_command(pid: int) -> str:
    return subprocess.run(['ps', '-o', 'command=', '-p', str(pid)], capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=10).stdout.strip()


def proc_start(pid: int) -> str:
    return subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=10).stdout.strip()


def events(data: bytes) -> list[dict]:
    """Only complete JSON lines are evidence; a writer may still be appending the last line."""
    result = []
    for line in data.splitlines(keepends=True):
        if not line.endswith(b'\n'):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            result.append(obj)
    return result


def _thread(data: bytes) -> str:
    for obj in events(data):
        if obj.get('type') in {'thread.started', 'session.started', 'session_meta'}:
            payload = obj.get('payload')
            payload = payload if isinstance(payload, dict) else {}
            value = next((obj[key] for key in ('thread_id', 'session_id') if key in obj),
                         payload.get('id'))
            if value is not None:
                if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', value):
                    raise Abort('unsafe thread id in launched stream')
                return value
    return ''


def _read(root: Path, rel: Path) -> tuple[bytes, float, tuple] | None:
    """Open beneath a trusted root, without following a symlink at any component."""
    if rel.is_absolute() or any(p in {'.', '..'} for p in rel.parts):
        raise Abort('unsafe source path')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in rel.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        source = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            before = os.fstat(source)
            if not stat.S_ISREG(before.st_mode):
                raise Abort(f'not a regular source: {rel}')
            with os.fdopen(source, 'rb', closefd=False) as stream:
                data = stream.read()
            after = os.fstat(source)
            signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
            if signature(before) != signature(after):
                raise Abort(f'source changed while reading: {rel}')
            return data, after.st_mtime, signature(after)
        finally:
            os.close(source)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Abort(f'unsafe or unreadable source {rel}: {exc}') from exc
    finally:
        os.close(fd)


class CodexRecorder:
    def __init__(self, scenario_id: str, raw_dir: Path, max_seconds: float):
        self.sid = scenario_id
        self.workspace = WORKSPACE
        self.home = Path.home()
        self.raw = Path(raw_dir)
        self.raw.mkdir(parents=True, exist_ok=False)
        self.deadline = time.time() + max_seconds
        self.ledger: dict[str, dict] = {}
        # Private launch identity cannot be replaced by editing the serializable ledger.
        self._children: dict[str, tuple] = {}
        self.frames = 0
        self.wait_capture_start = None
        self.snapshot: dict = {'files': {}, 'procs': [], 'captured': [0, 0]}
        self._closed = False
        self._left: list[str] = []
        self.workspace.mkdir(parents=True, exist_ok=True)
        if self.workspace.is_symlink():
            raise Abort('workspace must not be a symlink')
        lock_fd = os.open(self.workspace / '.recorder.lock',
                          os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self._lock = os.fdopen(lock_fd, 'a')
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._lock.close()
            raise Abort('another Codex recorder owns the workspace') from exc
        try:
            self.truth_file = (self.raw / 'truth.jsonl').open('a', encoding='utf-8')
            self.log_file = (self.raw / 'recorder.log').open('a', encoding='utf-8')
            self._save_ledger()
        except BaseException:
            for handle in (getattr(self, 'truth_file', None), getattr(self, 'log_file', None)):
                if handle is not None:
                    handle.close()
            self._lock.close()
            raise

    def _save_ledger(self):
        (self.raw / 'ledger.json').write_text(json.dumps(self.ledger, sort_keys=True))

    def log(self, **extra):
        if self._closed:
            return
        self.log_file.write(json.dumps({'t': time.time(), **extra}, sort_keys=True) + '\n')
        self.log_file.flush()

    def truth(self, event: str, role: str, t: float | None = None, **extra):
        t = time.time() if t is None else t
        self.truth_file.write(json.dumps({'t': t, 'event': event, 'role': role, **extra},
                                        sort_keys=True) + '\n')
        self.truth_file.flush()
        return t

    def _check_deadline(self):
        if time.time() >= self.deadline:
            left = self.cleanup()
            raise Abort('recording time limit exceeded' + (f'; cleanup unresolved: {left}' if left else ''))
        if self._closed:
            raise Abort('recorder already closed')

    def launch(self, role: str, task: str, *, open_stdin: bool = False) -> str:
        self._check_deadline()
        if role != 'target' or self._children or self.ledger:
            raise Abort('only one target launch may use the redirect files')
        argv = ['codex', 'exec', '--json', '--skip-git-repo-check', '--sandbox', 'workspace-write',
                '-c', 'approval_policy="never"', '-c', 'model_reasoning_effort="low"',
                '-m', os.environ.get('SFC_CODEX_MODEL', 'gpt-6-luna'), task]
        read_fd = write_fd = None
        try:
            if open_stdin:
                read_fd, write_fd = os.pipe()
            handles = []
            try:
                for name in ('run.jsonl', 'run.err'):
                    fd = os.open(self.workspace / name,
                                 os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        os.close(fd)
                        raise Abort('redirect must be a regular file')
                    handles.append(os.fdopen(fd, 'wb'))
                proc = subprocess.Popen(argv, cwd=str(self.workspace),
                                        stdin=read_fd if open_stdin else subprocess.DEVNULL,
                                        stdout=handles[0], stderr=handles[1], start_new_session=True)
                self.ledger[role] = {'agent': 'codex', 'thread': '', 'pid': proc.pid,
                                     'name': f'sfc-{self.sid}-target'}
                self._children[role] = (proc.pid, '', proc, write_fd)
                write_fd = None  # now owned by cleanup, including if identity capture fails
                self._save_ledger()
                self.truth('launched', role)
                start = proc_start(proc.pid)
                self._children[role] = (proc.pid, start, proc, self._children[role][3])
                self.log(launch=role, pid=proc.pid, proc_start=start)
            finally:
                for handle in handles:
                    handle.close()
        except BaseException:
            self.cleanup()
            raise
        finally:
            for fd in (read_fd, write_fd):
                if fd is not None:
                    os.close(fd)
        # stdin-wait can have no thread yet; fast-completed children can still publish one.
        try:
            source = _read(self.workspace, Path('run.jsonl'))
            self._discover(source[0] if source else b'')
            self._check_deadline()
            return self.ledger[role]['thread']
        except BaseException:
            self.cleanup()
            raise

    def _discover(self, data: bytes):
        thread = _thread(data)
        if thread and not self.ledger['target']['thread']:
            self.ledger['target']['thread'] = thread
            self._save_ledger()
        elif thread and thread != self.ledger['target']['thread']:
            raise Abort('launched thread identity changed')

    def _verified(self, role: str) -> int:
        led = self.ledger.get(role)
        owned = self._children.get(role)
        if not led or not owned:
            raise Abort(f'{role}: no independently owned launch')
        pid, start, proc, _ = owned
        if type(pid) is not int or pid <= 1 or pid in {os.getpid(), os.getppid()} or led.get('pid') != pid:
            raise Abort(f'{role}: unsafe or replaced ledger pid')
        if proc.pid != pid or not start:
            raise Abort(f'{role}: missing launch identity')
        words = shlex.split(proc_command(pid))
        if len(words) < 2 or Path(words[0]).name != 'codex' or words[1] != 'exec':
            raise Abort(f'{role}: command is not codex exec')
        if proc_start(pid) != start:
            raise Abort(f'{role}: process start changed')
        return pid

    def _procs(self) -> list[int]:
        return sorted(self._verified(role) for role, (_, _, proc, _) in self._children.items()
                      if proc.poll() is None)

    def kill(self, role: str) -> float:
        self._check_deadline()
        pid = self._verified(role)
        if self._children[role][2].poll() is not None:
            raise Abort(f'{role}: launched process already ended')
        os.kill(pid, signal.SIGKILL)
        return self.truth('kill', role)

    def _sources(self, stream: bytes) -> list[tuple[Path, Path, str]]:
        sources = [(self.workspace, Path(n), f'work/{n}') for n in ('run.jsonl', 'run.err')]
        thread = self.ledger.get('target', {}).get('thread', '')
        if not thread:
            return sources
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', thread):
            raise Abort('unsafe ledger thread id')
        sessions = self.home / '.codex' / 'sessions'
        # Directory names and the launched thread's filename alone select a rollout. Never
        # inspect unrelated rollout contents, including to find session_meta records.
        matches = []
        for path in sessions.glob(f'[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]/rollout-*-{thread}.jsonl'):
            rel = path.relative_to(self.home)
            if any(parent.is_symlink() for parent in [path, *path.parents] if parent != self.home.parent):
                raise Abort('symlink in rollout path')
            matches.append(rel)
        if len(matches) > 1:
            raise Abort('ambiguous rollout for launched thread')
        sources.extend((self.home, rel, rel.as_posix()) for rel in matches)
        sources.append((self.home, Path('.codex/session_index.jsonl'), '.codex/session_index.jsonl'))
        return sources

    def frame(self) -> float | None:
        self._check_deadline()
        if not self._children:
            raise Abort('cannot capture before an owned launch')
        for attempt in range(3):
            self._check_deadline()
            start = time.time()
            try:
                before = self._procs()
                stream = _read(self.workspace, Path('run.jsonl'))
                if self.ledger:
                    self._discover(stream[0] if stream else b'')
                captured = {}
                for root, rel, dest in self._sources(stream[0] if stream else b''):
                    value = _read(root, rel)
                    if value is not None:
                        captured[dest] = (root, rel, value)
                # Require the sources and owned process state to stay stable across capture.
                after = self._procs()
                stable = before == after
                for root, rel, value in captured.values():
                    again = _read(root, rel)
                    stable = stable and again is not None and again[2] == value[2]
                current_stream = captured.get('work/run.jsonl')
                stable = stable and (stream is None and current_stream is None or
                                     stream is not None and current_stream is not None and
                                     stream[2] == current_stream[2][2])
                self._check_deadline()
                if not stable:
                    continue
                files, mtimes = {}, {}
                for dest, (_, _, (data, mtime, _)) in captured.items():
                    if dest == '.codex/session_index.jsonl':
                        selected = []
                        for line in data.splitlines(keepends=True):
                            try:
                                row = json.loads(line)
                            except ValueError:
                                continue
                            if isinstance(row, dict) and row.get('id') == self.ledger['target']['thread']:
                                selected.append(line)
                        data = b''.join(selected)
                    files[dest], mtimes[dest] = data, mtime
                folder = self.raw / 'frames' / f'{self.frames:05d}'
                for rel, data in files.items():
                    target = folder / 'files' / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    os.utime(target, (mtimes[rel], mtimes[rel]))
                end = time.time()
                self._check_deadline()
                meta = {'t': end, 'captured': [start, end], 'commands': {}, 'procs': after, 'mtimes': mtimes}
                folder.mkdir(parents=True, exist_ok=True)
                (folder / 'frame.json').write_text(json.dumps(meta, sort_keys=True))
                self.snapshot = {**meta, 'files': files}
                self.frames += 1
                return start
            except Abort:
                self._check_deadline()
                if self._closed:
                    raise
                self.log(incoherent_frame=self.frames, attempt=attempt)
                if attempt == 2:
                    raise
        self.log(dropped_frame=self.frames)
        return None

    def wait(self, predicate, timeout: float, step: float = 2, what: str = '') -> bool:
        self._check_deadline()
        self.wait_capture_start = None
        end = time.time() + timeout
        while time.time() < end:
            self._check_deadline()
            start = self.frame()
            if start is not None:
                matched = predicate(self)
                self._check_deadline()
                if matched:
                    self.wait_capture_start = start
                    return True
            time.sleep(max(0, min(step, end - time.time(), self.deadline - time.time())))
        self._check_deadline()
        return False

    def observe(self, seconds: float, step: float = 3):
        self._check_deadline()
        end = time.time() + seconds
        while time.time() < end:
            self.frame()
            time.sleep(max(0, min(step, end - time.time(), self.deadline - time.time())))
        self.frame()

    def cleanup(self) -> list[str]:
        if self._closed:
            return self._left[:]
        left = []

        def failed(role, exc):
            if role not in left:
                left.append(role)
            try:
                self.log(cleanup_error=role, error=str(exc))
            except OSError:
                pass

        try:
            for role, (_, _, proc, write_fd) in self._children.items():
                try:
                    if proc.poll() is None:
                        os.kill(self._verified(role), signal.SIGKILL)
                except (Abort, OSError, ValueError, subprocess.SubprocessError) as exc:
                    failed(role, exc)
                finally:
                    if write_fd is not None:
                        try:
                            os.close(write_fd)
                        except OSError as exc:
                            failed(role, exc)
                try:
                    proc.wait(timeout=5)
                except (OSError, subprocess.SubprocessError) as exc:
                    failed(role, exc)
            try:
                self._save_ledger()
                self.log(cleanup_left=left)
            except OSError as exc:
                failed('recorder metadata', exc)
        finally:
            for handle in (self.truth_file, self.log_file):
                try:
                    handle.close()
                except OSError as exc:
                    if 'recorder metadata' not in left:
                        left.append('recorder metadata')
            # Closing releases flock even if explicit unlocking or metadata writes fail.
            try:
                fcntl.flock(self._lock, fcntl.LOCK_UN)
            finally:
                self._lock.close()
                self._closed, self._left = True, left
        return left[:]
