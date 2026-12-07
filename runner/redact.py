"""Turn a raw live recording into a public fixture (SPEC.md section 4).

Allowlists, not blocklists: a transcript keeps only known line types and fields; text a person or
a model wrote is kept only when it is one of the recorder's own task prompts, a known Claude Code
runtime note, or a short all-caps reply such as DONE. Ids, session ids, names, paths and process ids
are remapped to synthetic values consistently across every file. A final scan fails on any term
from the deny list kept outside the repo, and on a few built-in ones.

Standard library only.
"""

from __future__ import annotations

import json
import os
import random
import re
import uuid
from pathlib import Path

import fixture as fixture_mod

KEEP_LINE_TYPES = {"user", "assistant", "system", "queue-operation", "custom-title", "agent-name",
                   "mode", "permission-mode", "last-prompt", "tools-used"}
KEEP_LINE_KEYS = {"type", "subtype", "uuid", "parentUuid", "sessionId", "session_id", "timestamp",
                  "cwd", "isSidechain", "isMeta", "message", "toolUseResult",
                  "sourceToolAssistantUUID", "version", "entrypoint", "sessionKind", "userType",
                  "permissionMode", "durationMs", "messageCount", "level", "content", "turnOrigin",
                  "customTitle", "agentName", "mode", "lastPrompt", "leafUuid", "tools",
                  "operation", "agentId"}
KEEP_SUBAGENT_META_KEYS = {"agentType", "isBuiltIn", "spawnDepth", "finished", "toolUseId"}
KEEP_STATE_KEYS = {"state", "detail", "tempo", "inFlight", "fan", "tokens", "output", "children",
                   "template", "respawnFlags", "intent", "name", "nameSource", "sessionId",
                   "resumeSessionId", "daemonShort", "cliVersion", "cwd", "backend", "createdAt",
                   "updatedAt", "firstTerminalAt", "lastTerminalAt", "needs", "waitingFor",
                   "linkScanPath", "linkScanOffset"}
KEEP_LISTING_KEYS = {"pid", "id", "cwd", "kind", "startedAt", "sessionId", "name", "status",
                     "state", "waitingFor"}
KEEP_SESSION_FILE_KEYS = {"pid", "sessionId", "cwd", "startedAt", "procStart", "version", "kind",
                          "entrypoint", "name", "nameSource", "status", "updatedAt",
                          "statusUpdatedAt", "jobId"}  # jobId: the session's own job
RUNTIME_NOTES = ("Continue from where you left off. Note: this session was automatically restarted",
                 "[Request interrupted by user")
SHORT_REPLY = re.compile(r"^[A-Z][A-Z0-9 .!_-]{0,39}$")
REMOVED = "[removed by the catalogue redactor]"
# Generic leak markers only. Private names live in the maintainer's list outside the
# repository ($PUBLIC_DENY_LIST, default ~/.config/public-deny-list/terms).
BUILTIN_DENY = ["/Users/", "@gmail.com", "accountUuid", "organizationUuid"]
COMMAND_PREFIXES = ("sh slow-step.sh", "sh long-step.sh", "sh hang.sh", "sh quiet-build.sh",
                    "sh run-tests.sh", "sh pause.sh", "sh slow-api.sh", "sh wait-slot.sh",
                    "claude --bg ", "claude stop ")
OUTPUT_LINE = re.compile(
    r"(?:tick [0-9]+|test [0-9]+ passed|build ok|api ok|waiting for slot|slot free|"
    r"(?:stopped|removed) [0-9a-f]{8}|"
    r"claude agents\s+list sessions|claude attach [0-9a-f]{8}\s+open in this terminal|"
    r"claude logs [0-9a-f]{8}\s+show recent output|"
    r"claude stop [0-9a-f]{8}\s+stop this session)")
TASK_NOTIFICATION_LINE = re.compile(
    r"(?:<task-id>[a-z0-9]{1,32}</task-id>|"
    r"<tool-use-id>[A-Za-z0-9_]{1,64}</tool-use-id>|"
    r"<output-file>[A-Za-z0-9_./-]+</output-file>|"
    r"<status>[a-z_]{1,32}</status>|<exit-code>-?[0-9]{1,4}</exit-code>)")
NESTED_KEYS = (KEEP_LINE_KEYS | KEEP_STATE_KEYS | KEEP_LISTING_KEYS | KEEP_SESSION_FILE_KEYS |
               {"role", "model", "stop_reason", "id", "input", "command", "description",
                "at", "text", "thinking", "is_error", "tool_use_id", "stdout", "stderr",
                "drainableMonitors", "kinds", "queued", "tasks", "result", "label", "doneAt"})
OBSERVATION_EVENTS = {"prompt_open", "hang_start", "loop_eligible"}
ANCHORED_RECORDING_CUTOFF = "20261204T105000"
FAKE_PID_BASE = 4_000_000


class Leak(RuntimeError):
    pass


ID_TOKEN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                      r"|\b(?:msg|toolu)_[A-Za-z0-9]{10,}")
ID_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
AGENT_FILE = re.compile(r"\bagent-([A-Za-z0-9_-]+)(?=\.jsonl\b|\.meta\.json\b)")


class Mapper:
    """Consistent replacement of real identifiers with synthetic ones."""

    def __init__(self, ledger: dict, scenario: str, seed: str):
        rng = random.Random(seed)
        self.pairs: list[tuple[str, str]] = []
        self.roles: dict[str, dict] = {}
        self.names = {led["name"] for led in ledger.values()}
        self.pids: dict[int, int] = {}
        for role, led in sorted(ledger.items()):
            ids = []
            if led.get("id"):
                fake = "".join(rng.choice("0123456789abcdef") for _ in range(8))
                self.pairs.append((led["id"], fake))
                ids.append(fake)
            if led.get("thread"):
                fake = str(uuid.UUID(int=rng.getrandbits(128), version=4))
                self.pairs.append((led["thread"], fake))
                ids.append(fake)
            if led.get("session"):
                fake = str(uuid.UUID(int=rng.getrandbits(128), version=4))
                self.pairs.append((led["session"], fake))
                ids.append(fake)
            fake_name = f"sfc-{scenario.lower()}-{role}"
            self.pairs.append((led["name"], fake_name))
            ids.append(fake_name)
            if led.get("agent") == "codex" and type(led.get("pid")) is int:
                # A Codex run that never starts a thread (waiting on stdin) is visible only as its
                # process, so its mapped pid identifies it too (catalogue 0.2, C-S02).
                ids.append(str(self.pid(led["pid"])))
            self.roles[role] = {"ids": ids}
        home = str(Path.home())
        self.pairs += [("/private/tmp/sfc-codex", "/home/sfc/work"),
                       ("/tmp/sfc-codex", "/home/sfc/work"), ("/private/tmp/ap-demo", "/home/sfc/work"), ("-private-tmp-ap-demo",
                       "-home-sfc-work"), (home, "/home/sfc"), (home.replace("/", "-"),
                       "-home-sfc"), ("/tmp/cc-daemon-" + str(os.getuid()), "/tmp/cc-daemon"),
                       ("/opt/homebrew/Caskroom/claude-code@latest", "/opt/claude-code")]
        self.pairs.sort(key=lambda p: -len(p[0]))  # longest first, so a path beats its prefix
        # Any other UUID (transcript record ids) and API message or tool ids get synthetic values,
        # drawn in order of first sight, so links between records survive.
        self.rng = rng
        self.synthetic = {fake for _, fake in self.pairs}
        self.tokens: dict[str, str] = {}

    def text(self, s: str) -> str:
        s = AGENT_FILE.sub(lambda m: "agent-" + self.identifier(m[1]), s)
        for real, fake in self.pairs:
            s = s.replace(real, fake)
        return ID_TOKEN.sub(self._token, s)

    def _token(self, match: re.Match) -> str:
        real = match.group(0)
        if real in self.synthetic:
            return real
        if real not in self.tokens:
            if real.startswith(("msg_", "toolu_")):
                prefix, rest = real.split("_", 1)
                fake = prefix + "_" + "".join(self.rng.choice(ID_ALPHABET) for _ in rest)
            else:
                fake = str(uuid.UUID(int=self.rng.getrandbits(128), version=4))
            self.tokens[real] = fake
            self.synthetic.add(fake)
        return self.tokens[real]

    def identifier(self, value: str) -> str:
        """Map even non-UUID agent, call and item ids without exposing their text."""
        for real, fake in self.pairs:
            if value == real:
                return fake
        if value in self.synthetic:
            return value
        if value not in self.tokens:
            self.tokens[value] = str(uuid.UUID(int=self.rng.getrandbits(128), version=4))
            self.synthetic.add(self.tokens[value])
        return self.tokens[value]

    def pid(self, pid: int) -> int:
        if pid not in self.pids:
            self.pids[pid] = FAKE_PID_BASE + len(self.pids) + 1
        return self.pids[pid]

    def deep(self, obj):
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, list):
            return [self.deep(x) for x in obj]
        if isinstance(obj, dict):
            return {self.text(k): (self.identifier(v) if k == "agentId" and isinstance(v, str)
                                  else self.deep(v)) for k, v in obj.items()}
        return obj


def _allowed_command(command) -> bool:
    return isinstance(command, str) and command.startswith(COMMAND_PREFIXES)


def _clean_input(value):
    if not isinstance(value, dict) or not _allowed_command(value.get("command")):
        return {"command": REMOVED}
    clean = {"command": value["command"]}
    if isinstance(value.get("description"), str):
        clean["description"] = value["description"]
    return clean


def _allowed_output(text, names: set[str]) -> bool:
    if not isinstance(text, str):
        return False
    for line in text.splitlines():
        line = line.strip()
        if not line or OUTPUT_LINE.fullmatch(line):
            continue
        background = re.fullmatch(r"backgrounded · [0-9a-f]{8} · (.+)", line)
        if background and background[1] in names:
            continue
        denied = re.fullmatch(r"Permission to use Bash with command (.+) has been denied\.", line)
        if denied and _allowed_command(denied[1]):
            continue
        return False
    return True


def _clean_output(content, names: set[str]):
    if isinstance(content, str):
        return content if _allowed_output(content, names) else REMOVED
    if not isinstance(content, list):
        return REMOVED
    clean = []
    for block in content:
        if (not isinstance(block, dict) or block.get("type") != "text" or
                not _allowed_output(block.get("text"), names)):
            return REMOVED
        clean.append({"type": "text", "text": block["text"]})
    return clean


def _clean_tool_result(value, names: set[str]):
    if not isinstance(value, dict):
        return REMOVED
    clean = {}
    for key, item in value.items():
        if key == "backgroundTaskId":
            if isinstance(item, str) and re.fullmatch(r"[a-z0-9]{1,32}", item):
                clean[key] = item
        elif type(item) in (bool, int):
            clean[key] = item
        elif key in ("stdout", "stderr") and isinstance(item, str):
            clean[key] = item if _allowed_output(item, names) else REMOVED
    return clean


def _clean_tool(block, names: set[str]):
    kind = block["type"]
    if kind == "tool_use":
        clean = {k: v for k, v in block.items()
                 if k in ("type", "id", "name") and isinstance(v, str)}
        clean["input"] = _clean_input(block.get("input"))
        return clean
    clean = {"type": "tool_result", "content": _clean_output(block.get("content"), names)}
    if isinstance(block.get("tool_use_id"), str):
        clean["tool_use_id"] = block["tool_use_id"]
    if isinstance(block.get("is_error"), bool):
        clean["is_error"] = block["is_error"]
    return clean


def _clean_blocks(content, prompts: set[str], names: set[str]):
    if isinstance(content, str):
        return content if _allowed_text(content, prompts) else REMOVED
    if not isinstance(content, list):
        return REMOVED
    out = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            out.append({"type": "text", "text": text if _allowed_text(text, prompts) else REMOVED})
        elif kind == "thinking":
            out.append({"type": "thinking", "thinking": ""})
        elif kind in ("tool_use", "tool_result"):
            out.append(_clean_tool(block, names))
    return out


def _clean_task_notification(content):
    if not isinstance(content, str):
        return REMOVED
    lines = content.splitlines(keepends=True)
    text = [line.removesuffix("\n").removesuffix("\r") for line in lines]
    if len(text) < 2 or text[0] != "<task-notification>" or text[-1] != "</task-notification>":
        return REMOVED
    for index in range(1, len(text) - 1):
        if re.fullmatch(r"<summary>.*</summary>", text[index]):
            ending = lines[index][len(text[index]):]
            lines[index] = f"<summary>{REMOVED}</summary>" + ending
        elif not TASK_NOTIFICATION_LINE.fullmatch(text[index]):
            return REMOVED
    return "".join(lines)


def _allowed_text(text, prompts: set[str]) -> bool:
    if not isinstance(text, str):
        return False
    t = text.strip()
    return t in prompts or t.startswith(RUNTIME_NOTES) or bool(SHORT_REPLY.match(t))


def _clean_field(key, value, prompts: set[str], names: set[str]):
    if key == "toolUseResult":
        return _clean_tool_result(value, names)
    if key == "input":
        return _clean_input(value)
    if key == "command":
        return value if _allowed_command(value) else REMOVED
    if key in ("stdout", "stderr"):
        return value if _allowed_output(value, names) else REMOVED
    if key == "content":
        return _clean_blocks(value, prompts, names)
    if key in ("lastPrompt", "text"):
        if key == "text" and value == "":
            return ""
        return value if _allowed_text(value, prompts) else REMOVED
    if key == "message":
        if not isinstance(value, dict):
            return REMOVED
        if value.get("type") in ("tool_use", "tool_result"):
            return _clean_tool(value, names)
        return {k: _clean_field(k, v, prompts, names) for k, v in value.items()
                if k in ("role", "content", "model", "stop_reason", "id", "type")}
    return _clean_nested(value, prompts, names)


def _clean_nested(value, prompts: set[str], names: set[str]):
    """Filter structured values without changing unrelated scalar metadata."""
    if isinstance(value, dict):
        if value.get("type") in ("tool_use", "tool_result"):
            return _clean_tool(value, names)
        if "command" in value:
            return _clean_input(value)
        return {k: _clean_field(k, v, prompts, names) for k, v in value.items() if k in NESTED_KEYS}
    if isinstance(value, list):
        return [_clean_nested(item, prompts, names) for item in value]
    return value


def transcript(raw: bytes, mapper: Mapper, prompts: set[str]) -> bytes:
    out = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") not in KEEP_LINE_TYPES:
            continue
        clean = {k: _clean_field(k, v, prompts, mapper.names) for k, v in obj.items()
                 if k in KEEP_LINE_KEYS}
        if (obj["type"] == "user" and isinstance(obj.get("origin"), dict)
                and obj["origin"].get("kind") == "task-notification"):
            clean["origin"] = {"kind": "task-notification"}
            if isinstance(obj.get("message"), dict):
                clean["message"]["content"] = _clean_task_notification(obj["message"].get("content"))
        out.append(json.dumps(mapper.deep(clean), separators=(",", ":"), ensure_ascii=False))
    return ("\n".join(out) + "\n").encode() if out else b""


def state_file(raw: bytes, mapper: Mapper, prompts: set[str]) -> bytes:
    obj = json.loads(raw)
    obj = {k: v for k, v in obj.items() if k in KEEP_STATE_KEYS}
    if "intent" in obj and not _allowed_text(str(obj["intent"]), prompts):
        obj["intent"] = REMOVED
    if isinstance(obj.get("output"), dict):
        if obj["output"].get("type") in ("tool_use", "tool_result"):
            obj["output"] = _clean_tool(obj["output"], mapper.names)
        else:
            obj["output"] = {k: (v if _allowed_text(str(v), prompts) else REMOVED)
                             for k, v in obj["output"].items()}
    obj = _clean_nested(obj, prompts, mapper.names)
    return json.dumps(mapper.deep(obj), indent=2, sort_keys=True).encode()


def subagent_meta(raw: bytes, mapper: Mapper) -> bytes:
    obj = json.loads(raw)
    clean = {k: v for k, v in obj.items() if k in KEEP_SUBAGENT_META_KEYS}
    return json.dumps(mapper.deep(clean), sort_keys=True).encode()


def timeline(raw: bytes, mapper: Mapper, prompts: set[str]) -> bytes:
    out = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        obj = {k: obj[k] for k in ("at", "state", "detail", "text") if k in obj}
        if obj.get("text") and not _allowed_text(obj["text"], prompts):
            obj["text"] = REMOVED
        obj = _clean_nested(obj, prompts, mapper.names)
        out.append(json.dumps(mapper.deep(obj), separators=(",", ":")))
    return ("\n".join(out) + "\n").encode() if out else b""


def listing(raw: str, mapper: Mapper) -> bytes:
    entries = json.loads(raw)
    clean = []
    for s in entries:
        s = {k: v for k, v in s.items() if k in KEEP_LISTING_KEYS}
        if isinstance(s.get("pid"), int):
            s["pid"] = mapper.pid(s["pid"])
        clean.append(mapper.deep(_clean_nested(s, set(), mapper.names)))
    return json.dumps(clean, sort_keys=True).encode()


def deny_terms() -> list[str]:
    """Generic terms plus the maintainer's private list. A missing list is an error, so fixtures are
    never built without it; point $PUBLIC_DENY_LIST at an empty file to build without one."""
    terms = list(BUILTIN_DENY)
    path = Path(os.environ.get("PUBLIC_DENY_LIST", "~/.config/public-deny-list/terms")).expanduser()
    if not path.is_file():
        raise RuntimeError(f"no deny list at {path}; set PUBLIC_DENY_LIST (an empty file means none)")
    terms += [t.strip() for t in path.read_text().splitlines()
              if t.strip() and not t.startswith("#")]
    return terms


def scan(folder: Path, terms: list[str]) -> list[str]:
    """Report each file holding a term, by the term's number only. A literal matches without regard
    to case; an entry starting with `re:` is a regular expression, used as written."""
    hits = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes().decode("utf-8", "replace")
        lowered = data.lower()
        for number, term in enumerate(terms):
            found = (re.search(term[3:], data) is not None if term.startswith("re:")
                     else term.lower() in lowered)
            if found:
                hits.append(f"{path.relative_to(folder)}: term #{number}")
    return hits


# Codex has a separate schema. Never feed its records through the Claude allowlists.
CODEX_COMMANDS = ("sh slow-step.sh", "sh quiet-build.sh", "sh hang.sh", "sh wait-slot.sh")
CODEX_REPLIES = {"DONE", "DONE.", "OK", "OK.", "Done", "Done."}
CODEX_STDIN = "Reading additional input from stdin..."
CODEX_TOKEN_KEYS = {"input_tokens", "cached_input_tokens", "output_tokens",
                    "reasoning_output_tokens", "total_tokens"}
CODEX_NUMBER_KEYS = {"exit_code", "duration_ms", "duration_seconds", "duration", "wall_time_seconds",
                     "yield_time_ms", "max_output_tokens", "timeout_ms"}
CODEX_EVENTS = {"task_started", "task_complete", "token_count", "item_completed",
                "exec_command_begin", "exec_command_end"}
CODEX_RUN_EVENTS = {"thread.started", "turn.started", "turn.completed", "turn.failed",
                    "item.started", "item.completed", "item.updated", "error"}


def _codex_number(value):
    return type(value) in (int, float) and abs(value) < 1e20


def _codex_time(value):
    return (_codex_number(value) or isinstance(value, str) and
            re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", value))


def _codex_numbers(obj, keys):
    return {k: v for k, v in obj.items() if k in keys and _codex_number(v)} \
        if isinstance(obj, dict) else {}


def _codex_text(value, prompts):
    return value if isinstance(value, str) and value.strip() in prompts | CODEX_REPLIES else REMOVED


def _codex_path(value, mapper):
    if not isinstance(value, str):
        return REMOVED
    value = mapper.text(value)
    return value if value == "/home/sfc" or value.startswith("/home/sfc/") else REMOVED


def _codex_command(value):
    if isinstance(value, str) and value.startswith(CODEX_COMMANDS):
        return value
    # exec_command_begin stores the argv, rather than the input JSON string.
    if (isinstance(value, list) and len(value) == 3 and
            value[0] in ("sh", "bash", "zsh", "/bin/sh", "/bin/bash", "/bin/zsh") and
            value[1] in ("-c", "-lc") and isinstance(value[2], str) and
            value[2].startswith(CODEX_COMMANDS)):
        return value
    return REMOVED


def _codex_arguments(value):
    encoded = isinstance(value, str)
    if encoded:
        try:
            value = json.loads(value)
        except ValueError:
            # A custom tool may accept the command directly.
            return _codex_command(value)
    clean = {}
    if isinstance(value, dict):
        for key in ("cmd", "command"):
            if key in value:
                clean[key] = _codex_command(value[key])
        clean.update(_codex_numbers(value, CODEX_NUMBER_KEYS))
    return json.dumps(clean, separators=(",", ":")) if encoded else clean


def _codex_output(value, mapper):
    if isinstance(value, dict):
        clean = _codex_numbers(value, CODEX_NUMBER_KEYS)
        for key in ("output", "stdout", "stderr", "aggregated_output"):
            if key in value:
                clean[key] = _codex_output(value[key], mapper)
        if isinstance(value.get("metadata"), dict):
            clean["metadata"] = _codex_numbers(value["metadata"], CODEX_NUMBER_KEYS)
        return clean
    if not isinstance(value, str):
        return REMOVED
    if value.lstrip().startswith("{"):
        try:
            structured = json.loads(value)
        except ValueError:
            return REMOVED
        if isinstance(structured, dict):
            return json.dumps(_codex_output(structured, mapper), separators=(",", ":"))
        return REMOVED
    # Keep only complete synthetic output lines and the runtime's fixed wrapper grammar.
    clean = []
    for line in value.splitlines():
        if (line == "" or re.fullmatch(r"tick [0-9]+|build ok|waiting for slot|slot free", line) or
                line in ("Final output:", "Output:") or
                re.fullmatch(r"Wall time: [0-9]+(?:\.[0-9]+)? seconds", line) or
                re.fullmatch(r"Process exited with code -?[0-9]{1,4}", line) or
                re.fullmatch(r"Original token count: [0-9]+", line)):
            clean.append(line)
        elif re.fullmatch(r"Chunk ID: [A-Za-z0-9_-]{1,128}", line):
            clean.append("Chunk ID: " + mapper.identifier(line[len("Chunk ID: "):]))
        elif re.fullmatch(r"Process running with session ID [0-9]+", line):
            clean.append("Process running with session ID " +
                         mapper.identifier(line.rsplit(" ", 1)[-1]))
        else:
            return REMOVED
    return "\n".join(clean) + ("\n" if value.endswith("\n") else "")


def _codex_item(obj, mapper, prompts):
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        return None
    kind = obj["type"]
    if kind not in {"message", "function_call", "function_call_output", "custom_tool_call",
                    "custom_tool_call_output", "command_execution", "agent_message"}:
        return None  # includes reasoning, even inside event_msg.item_completed
    clean = {"type": kind}
    for key in ("id", "call_id", "thread_id", "turn_id"):
        if isinstance(obj.get(key), str):
            clean[key] = mapper.identifier(obj[key])
    if isinstance(obj.get("status"), str) and obj["status"] in {"in_progress", "completed", "failed"}:
        clean["status"] = obj["status"]
    if kind in ("function_call", "custom_tool_call"):
        name = obj.get("name")
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,79}", name):
            clean["name"] = name
        for key in ("arguments", "input"):
            if key in obj:
                clean[key] = _codex_arguments(obj[key])
    elif kind in ("function_call_output", "custom_tool_call_output"):
        clean["output"] = _codex_output(obj.get("output"), mapper)
    elif kind == "command_execution":
        clean["command"] = _codex_command(obj.get("command"))
        if "aggregated_output" in obj:
            clean["aggregated_output"] = _codex_output(obj["aggregated_output"], mapper)
        clean.update(_codex_numbers(obj, {"exit_code"}))
    elif kind == "agent_message":
        clean["text"] = _codex_text(obj.get("text"), prompts)
    else:
        if isinstance(obj.get("role"), str) and obj["role"] in {"user", "assistant", "system", "developer"}:
            clean["role"] = obj["role"]
        content = obj.get("content")
        if isinstance(content, str):
            clean["content"] = _codex_text(content, prompts)
        elif isinstance(content, list):
            clean["content"] = [{"type": b["type"], "text": _codex_text(b.get("text"), prompts)}
                                for b in content if isinstance(b, dict) and
                                b.get("type") in {"text", "input_text", "output_text"}]
    return clean


def _codex_token_count(payload):
    clean = {}
    info = payload.get("info")
    if isinstance(info, dict):
        clean["info"] = _codex_numbers(info, {"model_context_window"})
        for key in ("total_token_usage", "last_token_usage"):
            if isinstance(info.get(key), dict):
                clean["info"][key] = _codex_numbers(info[key], CODEX_TOKEN_KEYS)
    limits = payload.get("rate_limits")
    if isinstance(limits, dict):
        clean["rate_limits"] = {}
        for key in ("primary", "secondary"):
            if isinstance(limits.get(key), dict):
                clean["rate_limits"][key] = _codex_numbers(
                    limits[key], {"used_percent", "window_minutes", "resets_at"})
    return clean


def _codex_record(obj, mapper, prompts, run=False):
    kind = obj.get("type")
    if run:
        if kind not in CODEX_RUN_EVENTS:
            return None
        clean = {"type": kind}
        for key in ("thread_id", "turn_id"):
            if isinstance(obj.get(key), str):
                clean[key] = mapper.identifier(obj[key])
        if "item" in obj:
            item = _codex_item(obj["item"], mapper, prompts)
            if item is None:
                return None
            clean["item"] = item
        if isinstance(obj.get("usage"), dict):
            clean["usage"] = _codex_numbers(obj["usage"], CODEX_TOKEN_KEYS)
    else:
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            return None
        clean = {"type": kind}
        if kind == "session_meta":
            kept = {}
            if isinstance(payload.get("id"), str):
                kept["id"] = mapper.identifier(payload["id"])
            if "cwd" in payload:
                kept["cwd"] = _codex_path(payload["cwd"], mapper)
            for key in ("cli_version", "version"):
                if isinstance(payload.get(key), str) and re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", payload[key]):
                    kept[key] = payload[key]
        elif kind == "turn_context":
            kept = {}
            if "cwd" in payload:
                kept["cwd"] = _codex_path(payload["cwd"], mapper)
            policy = payload.get("approval_policy")
            if isinstance(policy, str) and policy in {"never", "on-request", "on-failure", "untrusted"}:
                kept["approval_policy"] = policy
            elif isinstance(policy, dict) and isinstance(policy.get("reject"), dict):
                kept["approval_policy"] = {"reject": {
                    k: v for k, v in policy["reject"].items()
                    if k in {"sandbox_approval", "rules", "mcp_elicitations"} and type(v) is bool}}
            if isinstance(payload.get("model"), str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", payload["model"]):
                kept["model"] = payload["model"]
        elif kind == "response_item":
            kept = _codex_item(payload, mapper, prompts)
            if kept is None:
                return None
        elif kind == "event_msg" and payload.get("type") in CODEX_EVENTS:
            event = payload["type"]
            kept = {"type": event}
            for key in ("call_id", "turn_id", "thread_id"):
                if isinstance(payload.get(key), str):
                    kept[key] = mapper.identifier(payload[key])
            kept.update(_codex_numbers(payload, CODEX_NUMBER_KEYS))
            if event in ("task_started", "task_complete"):
                for key in ("started_at", "completed_at", "start_time", "end_time", "timestamp"):
                    if _codex_time(payload.get(key)):
                        kept[key] = payload[key]
            if event == "token_count":
                kept.update(_codex_token_count(payload))
            elif event == "item_completed":
                item = _codex_item(payload.get("item"), mapper, prompts)
                if item is None:
                    return None
                kept["item"] = item
            elif event == "exec_command_begin":
                kept["command"] = _codex_command(payload.get("command"))
            elif event == "exec_command_end":
                for key in ("output", "stdout", "stderr", "aggregated_output"):
                    if key in payload:
                        kept[key] = _codex_output(payload[key], mapper)
            elif event == "task_complete" and "last_agent_message" in payload:
                kept["last_agent_message"] = _codex_text(payload["last_agent_message"], prompts)
        else:
            return None
        if kind in ("session_meta", "turn_context") and payload.get("type") == kind:
            kept["type"] = kind
        clean["payload"] = kept
    timestamp = obj.get("timestamp")
    if _codex_time(timestamp):
        clean["timestamp"] = timestamp
    return clean


def codex_jsonl(raw, mapper, prompts, *, run=False, index=False):
    out = []
    lines = raw.decode("utf-8").splitlines(keepends=True)
    for number, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            if number == len(lines) - 1 and not line.endswith(("\n", "\r")):
                break  # an in-flight append can end halfway through a record
            raise ValueError("malformed complete Codex JSONL record") from None
        if not isinstance(obj, dict):
            raise ValueError("Codex JSONL record must be an object")
        if index:
            clean = {}
            if isinstance(obj.get("id"), str):
                clean["id"] = mapper.identifier(obj["id"])
            if "thread_name" in obj:
                clean["thread_name"] = (mapper.text(obj["thread_name"])
                                        if isinstance(obj["thread_name"], str) and obj["thread_name"] in mapper.names else REMOVED)
            updated = obj.get("updated_at")
            if _codex_time(updated):
                clean["updated_at"] = updated
        else:
            clean = _codex_record(obj, mapper, prompts, run)
        if clean is not None:
            out.append(json.dumps(mapper.deep(clean), separators=(",", ":"), ensure_ascii=False))
    return ("\n".join(out) + "\n").encode() if out else b""


def codex_stderr(raw):
    lines = []
    for line in raw.decode("utf-8", "replace").splitlines():
        if (line == CODEX_STDIN or re.fullmatch(r"codex-cli [0-9]+\.[0-9]+\.[0-9]+", line) or
                re.fullmatch(r"OpenAI Codex v[0-9]+\.[0-9]+\.[0-9]+(?: \(research preview\))?", line)):
            lines.append(line)
    return ("\n".join(lines) + "\n").encode() if lines else b""


def _codex_file(rel, data, mapper, prompts):
    if re.fullmatch(r"\.codex/sessions/\d{4}/\d\d/\d\d/rollout-[^/]+\.jsonl", rel):
        return codex_jsonl(data, mapper, prompts)
    if rel == ".codex/session_index.jsonl":
        return codex_jsonl(data, mapper, prompts, index=True)
    if rel == "work/run.jsonl":
        return codex_jsonl(data, mapper, prompts, run=True)
    if rel == "work/run.err":
        return codex_stderr(data)
    return None


def build(raw: Path, dest: Path, scenario: str, prompts: set[str]) -> dict:
    """raw: a Recorder folder. dest: the fixture folder to write (must not exist)."""
    stamp = raw.name.rsplit("-", 1)[-1]
    legacy_observations = (re.fullmatch(r"\d{8}T\d{6}", stamp) is not None
                           and stamp < ANCHORED_RECORDING_CUTOFF)
    ledger = json.loads((raw / "ledger.json").read_text())
    codex = ledger.get("target", {}).get("agent") == "codex"
    mapper = Mapper(ledger, scenario, seed=raw.name)
    prompts = {p.strip() for p in prompts}
    writer = fixture_mod.Writer(dest)
    frames = sorted((raw / "frames").iterdir())
    captures = []
    for folder in frames:
        meta = json.loads((folder / "frame.json").read_text())
        if meta.get("captured"):
            captures.append(meta["captured"])
        files = {}
        for path in sorted((folder / "files").rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(folder / "files").as_posix()
            data = path.read_bytes()
            mtime = meta.get("mtimes", {}).get(rel, path.stat().st_mtime)
            if codex:
                data = _codex_file(rel, data, mapper, prompts)
                if data is not None:
                    files[mapper.text(rel)] = (data, mtime)
                continue
            if rel.startswith(".claude/sessions/"):
                if not rel.endswith(".json"):
                    continue  # only `<pid>.json`; never a token file
                obj = json.loads(data)
                obj = {k: v for k, v in obj.items() if k in KEEP_SESSION_FILE_KEYS}
                fake = mapper.pid(int(obj["pid"]))
                obj["pid"] = fake
                files[f".claude/sessions/{fake}.json"] = (
                    json.dumps(mapper.deep(_clean_nested(obj, prompts, mapper.names)),
                               sort_keys=True).encode(), mtime)
                continue
            if re.fullmatch(r"\.claude/projects/[^/]+/[^/]+/subagents/agent-[A-Za-z0-9_-]+\.meta\.json", rel):
                data = subagent_meta(data, mapper)
            elif rel.endswith("state.json"):
                data = state_file(data, mapper, prompts)
            elif rel.endswith("timeline.jsonl"):
                data = timeline(data, mapper, prompts)
            elif rel.endswith(".jsonl"):
                data = transcript(data, mapper, prompts)
            else:
                continue  # nothing else is allowed into a world
            files[mapper.text(rel)] = (data, mtime)
        commands = {cmd: (listing(out, mapper), 0) for cmd, out in meta.get("commands", {}).items()}
        procs = [mapper.pid(p) for p in meta.get("procs", [])]
        t = meta["captured"][1] if meta.get("captured") else meta["t"]  # capture end
        writer.frame(t, files, commands, procs=procs, captured=meta.get("captured"))
    for line in (raw / "truth.jsonl").read_text().splitlines():
        row = json.loads(line)
        t, event = row.pop("t"), row.pop("event")
        if event in OBSERVATION_EVENTS and legacy_observations and row.get("anchored") is not True:
            completed = [capture for capture in captures if capture[1] <= t]
            if completed:
                t = max(completed, key=lambda capture: capture[1])[0]
        if codex and isinstance(row.get("role"), str):
            row["worker"] = row.pop("role")
        writer.truth(t, event, **{k: v for k, v in row.items()
                                                        if k in ("worker",)})
    writer.close(mapper.roles)
    hits = scan(dest, deny_terms())
    if hits:
        raise Leak(f"{len(hits)} deny-list hit(s) in {dest}: {hits[:5]}")
    return {"frames": len(frames), "roles": sorted(mapper.roles)}
