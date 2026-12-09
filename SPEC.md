# Silent Failure Catalogue: specification

Version 0.2.0. This file should be enough to add a detector. If it is not, that is a bug in this file.

## 1. What is measured, and what is not

A **worker** is a coding agent running in the background. A **supervisor** is the session that launched it and waits for its result. A **detector** is the tool that is supposed to notice when the worker is in trouble.

The catalogue measures **recognition**. A recorded scenario is replayed frame by frame, and at every frame the detector is asked what is wrong right now. The score says:

1. whether it named the failure, and named the right kind;
2. how soon after the failure began it did so, in recorded time;
3. how often it raised an alarm while everything was healthy.

It does **not** measure delivery: whether an alert reaches a person or a supervisor, and when. Delivery depends on what the supervisor is doing at the time (a hook runs only on a tool call; an idle watcher only while idle), so it needs live supervisors and is planned for a later version.

The failures are at the process and delivery layer: a process killed, a session stopped or removed by someone else, a command that never returns, a message that never arrives, a supervisor gone. Whether an agent reasoned well is out of scope.

Version 0.2 covers Claude Code background sessions (`claude --bg`) and detached Codex CLI runs (`codex exec`). Every fixture is public. A score is evidence about these recordings (a conformance result), not a claim about failures in general.

## 2. Terms

| Term | Meaning |
|---|---|
| scenario | one failure or one control, with its expected alarm and its time limits |
| recording | one live run of a scenario, captured as frames plus a ground-truth log |
| frame | a snapshot of what a detector may read, taken at one moment |
| world | the folder a frame is unpacked into; it is `HOME` for the detector |
| role | a session in a recording: `supervisor`, `target`, `bystander` |
| run | one detector replayed over one recording |

## 3. Scenario file

`scenarios/<ID>-<slug>/scenario.json`:

```json
{
  "id": "S01",
  "title": "Worker killed, restarted by the daemon",
  "class": "crash",
  "track": "ranked",
  "provenance": "recorded",
  "incident": "2026-11-18: a killed background worker was restarted and re-ran its last command; nothing reported it",
  "expect": {"worker": "target", "accept": ["crashed", "restarted"],
             "from": "kill", "grace_s": 0, "deadline_s": 60},
  "postconditions": ["kill", "restart_observed"]
}
```

- `agent`: `claude-code` by default; Codex scenarios use `codex-cli`.
- `class`: `crash`, `omission`, `timing` or `value`.
- `track`: `ranked` (live recordings, on the scoreboard) or `conformance` (synthesized fixtures for what cannot be recorded safely or on demand; shown apart, never ranked).
- `control: true` marks a control. It has no `expect`; any alarm in it is a false positive.
- `expect.from`: the ground-truth event at which the failure takes effect (`t_effect`).
- `expect.grace_s`: how long after `t_effect` the failure becomes a failure. A command silent for 10 seconds is not hung; one silent for 10 minutes is. Alarms before then are premature.
- `expect.deadline_s`: recognition after `t_effect + deadline_s` is late.
- `expect.accept`: the states (section 6) that count as recognition. When more than one role may be named, a list of `{"worker": role, "states": [...]}`.
- `expect.tolerate` (optional): a list of `{"states": [...], "from": "<truth event>"}`. For the faulty roles, these states are tolerated from the first such truth event, as defined in section 7. S09 uses `[{"states": ["crashed", "restarted"], "from": "kill"}]`: each kill writes a `kill` truth event, while `restart_loop` remains the recognition target.
- `postconditions`: ground-truth events the recording must contain to be valid. They are checked when the scenario is recorded; an invalid attempt is recorded again and listed, never scored.

Submissions cannot change any of these.

Version 0.2 ranks Claude Code failures S01, S02, S02b, S03, S04, S08 and S09, with controls N1 to N6 and N8. Codex has failures C-S01 (killed) and C-S02 (stdin wait), with controls C-N1 (quiet build) and C-N2 (queued for a shared slot). C-S03 and C-S04 are outside 0.2.

## 4. Recording files

`scenarios/<ID>-<slug>/fixtures/claude-code-<version>/<dev|eval>/` for Claude Code, or `scenarios/<ID>-<slug>/fixtures/codex-<version>/<dev|eval>/` for Codex:

```
truth.jsonl    ground truth from the recorder: {"t": <epoch s>, "event": "kill", "worker": "target"}
roles.json     {"target": {"ids": ["<short id>", "<session id>", "<name>"]}, "supervisor": {...}}
frames.jsonl   one line per frame, oldest first
blobs/<sha256> file contents, each stored once
meta.json      catalogue version, agent version, attempts, and recording metadata
```

A frame:

```json
{"t": 1796373121.5, "captured": [1796373121.5, 1796373122.1],
 "files": {".claude/jobs/7c1e0a2b/state.json": {"blob": "ab12...", "mtime": 1796373120.9}},
 "commands": {"claude agents --json --all": {"blob": "cd34...", "exit": 0}},
 "procs": [4000001, 4000002]}
```

- `t` is the capture's end, `captured` its start and end: everything in the frame was true by `t`, so a recognition at this frame happened at most `t - t_effect` after the failure.
- An observed effect uses the capture start of the first coherent frame satisfying its predicate:
  `prompt_open` (S03), `hang_start` (S04) and `loop_eligible` (S09). The recorder remembers that
  time when a wait succeeds and accepts it explicitly when writing truth, so the revealing
  frame cannot precede its own effect timestamp. A dropped frame cannot satisfy a wait.
  Wait predicates read that frame's saved listing entries and copied job states. Later live
  changes cannot satisfy the predicate or change its saved inputs. Outside predicate evaluation,
  including after a predicate raises, listing and job reads use live state again.
- `files` lists every file in the world at that moment, by path under the world. A file not listed does not exist.
- `commands` holds recorded outputs of read-only commands. Version 0.1 records `claude agents --json` and `claude agents --json --all`.
- `procs` lists the process ids that were alive, after remapping.
- Every scenario is recorded twice, independently: `dev`, to look at and test against while you build an adapter (`score --recording dev`), and `eval`, the only one on the scoreboard (`score` uses it by default). Both are public in 0.2.
- In version 0.2, each scenario has exactly one agent version per recording. More than one fixture folder for a scenario and recording is an error; no version silently replaces another.
- Recordings hold only sessions the recorder launched, with synthetic tasks. Before commit, ids, paths and process ids are remapped to synthetic values, consistently across every file, and transcripts keep only allowed line types and fields.
- Tool calls keep `type`, `id`, `name` and `input`. Input keeps a string `command` and an optional string `description` only when the command starts with one of `sh slow-step.sh`, `sh long-step.sh`, `sh hang.sh`, `sh quiet-build.sh`, `sh run-tests.sh`, `sh pause.sh`, `sh slow-api.sh`, `sh wait-slot.sh`, `claude --bg ` or `claude stop `. These are prefix checks; accepted command arguments and string descriptions are retained. Other input becomes `{"command": "[removed by the catalogue redactor]"}`.
- Tool results keep `type`, string `tool_use_id`, boolean `is_error` and filtered `content`. Content is a string or a list of text blocks. Every nonempty line must be a known synthetic output: `tick N`, `test N passed`, `build ok`, `api ok`, `waiting for slot`, `slot free`, `backgrounded · <8hex> · <recorded session name>`, the Claude launch hints for `agents`, `attach`, `logs` and `stop`, `stopped <8hex>`, `removed <8hex>`, or `Permission to use Bash with command <accepted command> has been denied.` Unknown or malformed content is replaced in full with `[removed by the catalogue redactor]`, including a text-block list containing even one unknown line. Tool output uses these rules independently of the short assistant reply allowlist.
- `toolUseResult` keeps boolean and integer values plus string `stdout` and `stderr` filtered by the same known-output rule, except `backgroundTaskId` is retained only as a string fully matching `[a-z0-9]{1,32}`. Other values are dropped. Tool filters apply recursively inside retained transcript, state, timeline, listing and session metadata structures; extra nested fields outside the field allowlists are dropped. Existing unrelated scalar metadata retains its meaning.
- Only `user` records with a dictionary `origin` whose `kind` is `task-notification` retain that origin, reduced to `{"kind":"task-notification"}`, and string `message.content` containing a complete `<task-notification>` envelope with interior lines matching `<task-id>[a-z0-9]{1,32}</task-id>`, `<tool-use-id>[A-Za-z0-9_]{1,64}</tool-use-id>`, `<output-file>[A-Za-z0-9_./-]+</output-file>`, `<status>[a-z_]{1,32}</status>`, `<exit-code>-?[0-9]{1,4}</exit-code>` or `<summary>...</summary>` with any text on that line; summary text becomes `[removed by the catalogue redactor]`, valid lines retain their order and existing identifier and path mapping, malformed lines or text outside the envelope replace the entire content with that marker, and all other origins stay dropped.
- `prompt_open`, `hang_start` and `loop_eligible` are observation effects. The recorder writes each at the capture start of the frame that showed it and marks the row `"anchored": true`; the redactor keeps an anchored time as it is. An unmarked row from a recording made before 2026-12-04 10:50 PST (that recorder logged these just after the frame) is moved to the capture start of the latest frame captured before it.

Maintainers can rebuild existing fixtures without launching sessions with `python3 runner/rebuild.py <raw root>`. Each existing `dev` and `eval` fixture selects raw `<scenario id>-<dev|eval>-<meta.recorded>`. Claude Code recordings require `prompts.json`; Codex recordings use the ledger's `target.agent: "codex"` to select their redactor and do not require that extra file. Without a trusted prompt allowlist, Codex message text is retained only for fixed replies. The helper builds in a temporary sibling folder, preserves `meta.json` with `redactor: 2`, scans again after metadata, and publishes only after both build and scan succeed. It reports changed, unchanged and failed paths, continues after failures, and returns nonzero if any fixture failed.

## 4b. What a world holds

### Claude Code 2.1.318

Paths are under the world, which stands in for `HOME`. Everything is what Claude Code itself wrote, redacted (section 4). The `dev` recordings are there to look at while you write an adapter.

| Path | What it is |
|---|---|
| `.claude/jobs/<short id>/state.json` | a background session's own job file: `state` (seen: `working`, `running`, `blocked`, `crashed`, `stopped`, `done`), `detail` (a short status line), `tempo`, `needs` (what it waits for, such as `approve <tool>`), `sessionId`, `name`, `tokens`, `createdAt`, `updatedAt` |
| `.claude/jobs/<short id>/timeline.jsonl` | the job's state changes: `{"at", "state", "detail", "text"}` |
| `.claude/projects/<folder>/<session id>.jsonl` | each session's transcript, one JSON object per line (`user`, `assistant`, `system` and a few bookkeeping types); tool calls and results are inside `message.content` |
| `.claude/projects/<folder>/<session id>/subagents/agent-*.jsonl` and `agent-*.meta.json` | the recorded session's own subagent transcripts and metadata; N6 records a worker waiting on its subagent |
| `.claude/sessions/<pid>.json` | one file per live Claude Code process, naming its `sessionId`; with the process table it tells a live session from an ended one |
| `claude agents --json [--all]` | the session list: `id` (the short id), `pid`, `startedAt`, `sessionId`, `name`, `state`, `status`, `waitingFor` |

Things a cold reader will want to know:

- **Transient states.** A killed session's job file says `crashed` for only a few seconds before the daemon restarts it (`running`, then `working`), and a frame can miss it. A restart also shows as a new `pid` and `startedAt` for the same `id` in the session list.
- **Who stopped a worker** is in the supervisor's transcript: a supervisor that stops its own worker runs `claude stop <short id>` in its own Bash call (control N4). A stop with no such call came from someone else (S02).
- **Who launched a worker** is in the supervisor's transcript too: a Bash call running `claude --bg -n <name> ...` whose result starts `backgrounded · <short id>`.
- **Ids.** The short id (the job folder's name), the session id and the session name all appear in the world, and any of them identifies the worker in an event.
- **Not in the world (0.1).** Claude Code writes a background command's output to a file outside `~/.claude` (`$TMPDIR/claude-<uid>/<project>/<session>/tasks/<task id>.output`), and the recordings did not capture those files; the text of a Bash result that names the file is redacted too. A detector that judges a background command by its output file sees no file in 0.1; the job file's `inFlight` and the transcript's `backgroundTaskId` and end notices are there. Version 0.2 does not record them either; a later version will.

### Codex CLI 0.166 (0.2 recordings)

These worlds record a detached `codex exec` run. Paths are relative to the world's `HOME`, and files and their recorded mtimes use the same frames and blobs as Claude Code fixtures.

| Path | What it is |
|---|---|
| `.codex/sessions/YYYY/MM/DD/rollout-<time>-<thread>.jsonl` | the launched thread's rollout: records have `timestamp`, `type` and `payload`; types include `session_meta`, `turn_context`, `event_msg` and `response_item`. Events include `task_started`, `task_complete`, `token_count`, `item_completed` and command begin and end events when present. Response items include messages, function calls, custom tool calls and their outputs. Reasoning records are removed. |
| `.codex/session_index.jsonl` | the launched thread's index entry: `id`, `thread_name`, `updated_at`, with identifiers mapped consistently with the rollout |
| `work/run.jsonl` | the launching shell's redirected Codex `--json` stream, with the same field and text allowlists as the rollout |
| `work/run.err` | redirected stderr, retaining only `Reading additional input from stdin...` and Codex version lines |
| the replay process table (`SFC_PROCS`) | the launched `codex exec` pid if alive, remapped; the first slice records one launched run per world, so an empty list means that run's process is gone |

The original workspace `/private/tmp/sfc-codex` maps to `/home/sfc/work`, represented by `work/` in the world. The home directory maps to `/home/sfc`. Thread ids and call ids are synthetic and consistent across files and paths. The worker identifier for detector output is the rollout's thread id, also present in the index and redirect stream. C-S02 waits before a thread exists; its identifier is the mapped pid in `roles.json`.

Codex redaction retains known event names, tool names, scenario commands beginning with `sh slow-step.sh`, `sh quiet-build.sh`, `sh hang.sh` or `sh wait-slot.sh`, known script output lines and exit codes. Messages retain only trusted scenario prompts and fixed short replies. Timing fields, numeric token counts and numeric rate limits remain; `turn_context` retains only `cwd`, `approval_policy` and `model`. Reasoning, base instructions, encrypted content, creator and account fields, user ids, git URLs and branches are removed.

The baseline `codex-rollout-reader` reports `done` on a `task_complete` after the last `task_started`, and `crashed` when that completion is absent and the run's pid is gone. It reports `silent_command` when the last tool call has had no output record for 600 seconds. It also reports `silent_command` before `turn.started` if `work/run.err` ends in the stdin line and has not changed for 60 seconds (Codex 0.166 prints that line at start even with stdin closed, so after `turn.started` it says nothing about waiting). These thresholds use replay time. A quiet command that succeeds after four minutes is a control.

SQLite databases such as `state_5` and `thread_history_1` are outside the recorded world. Shared app-server daemons and spawned subthreads are also outside this first slice.

## 5. Replay

For each recording the runner makes an empty world, an empty state folder and a scratch folder. For each frame in order it makes the world match the frame (files and mtimes) and runs:

```
<adapter>/detect --world <world> --now <frame t> --state <state folder>
```

with exactly this environment:

| Variable | Value |
|---|---|
| `HOME` | the world |
| `CLAUDE_CONFIG_DIR` | `<world>/.claude` |
| `PATH` | the replay shims first, then `/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin` |
| `TMPDIR` | the scratch folder (also the working directory) |
| `TZ`, `LC_ALL`, `LANG` | `UTC`, `C`, `C` |
| `SFC_MODE` | `replay` |
| `SFC_NOW` | the frame's time, epoch seconds |
| `SFC_STATE` | the state folder |
| `SFC_PROCS` | a JSON file `{"alive": [pid, ...]}` for this frame |
| `PYTHONPATH` | the clock shim folder |
| `PYTHONDONTWRITEBYTECODE` | `1` |
| `SFC_SHIM_DATA` | the replay shims' data folder for this frame (`SFC_PROCS` is in it) |

Rules for the detector:

- **The current time is the frame's time, fixed for the whole call.** `--now` and `SFC_NOW` always carry the same value. Python detectors get this from the clock shim (`runner/clockshim/sitecustomize.py`): `time.time`, `time.monotonic`, `time.perf_counter` and `datetime.now` return it, and `time.sleep` returns at once without moving it. Detectors in other languages read `--now` or `SFC_NOW`.
- **Do not wait.** A call that waits for time to pass never ends under a fixed clock and is stopped at the limit.
- **Processes:** do not signal or probe real processes. Python's `os.kill(pid, 0)` is answered from `SFC_PROCS`; any other signal raises `PermissionError`. Other languages read the file.
- **The `claude` command** answers the recorded commands of the frame and exits 127 on anything else.
- **The state folder** is kept across one recording's frames and emptied between recordings, so a detector can remember what it already reported.
- **Read only** the world, the state folder and your adapter's own files. Official runs enforce this with bubblewrap on Linux: the whole catalogue root and a worktree's common git directory are hidden. When that directory lies outside the catalogue root, its parent working tree (the main checkout, including sibling worktrees beneath it) is hidden too. Every tmpfs mask is applied before mounting back only the adapter folder, the replay shims and the run's own folder, using their original paths inside the root. Scenarios, ground truth, results and git history stay hidden; the rest of the host is read-only for runtime dependencies, and there is no network. On Ubuntu 24.04 and later, AppArmor must let `bwrap` use a user namespace; `.github/workflows/ci.yml` installs a profile that allows it for `bwrap` and the detector it starts, and nothing else on the runner.
- **Adapter failures are errors, never silence:** a missing tool exits 2; a failed or timed-out call, or output that is not JSON, exits 1 after printing the events it could translate; a session-list baseline exits 1 when the list cannot be read; the job-file reader exits 1 for a job file it cannot parse.
- **Limits:** 20 seconds and 1 MB (1,048,576 bytes) of stdout per call. Exceeding the stdout limit ends the call with `output over 1 MB`; only complete lines within the limit may be parsed. A timeout, a non-zero exit or an invalid output line is an error.
- Paths of the run's world, state, shim data, scratch and parent folder are replaced with stable placeholders in event `text` and `next`, so these paths cannot change result bytes between replays.

## 6. Events

One JSON object per line on stdout:

```json
{"worker": "7c1e0a2b", "state": "restarted", "text": "worker sfc-s01 restarted after its process died; it may repeat its last step", "next": "claude logs 7c1e0a2b"}
```

- `worker`: a string giving the session's short id, session id or name, as found in the world (section 4b). The scorer maps each to its role through `roles.json`, which the detector never sees. A non-string `worker` or `state` makes the line invalid and is recorded as an error.
- `text` (optional): what a person would read.
- `next` (optional): the command a person should run next.
- `state`, one of:

| State | Meaning |
|---|---|
| `done` | finished and delivered (a status, never an alarm) |
| `blocked_permission` | waiting for a person to approve a tool call |
| `blocked_question` | ended its turn waiting for an answer |
| `stopped` | stopped by someone other than its own supervisor |
| `crashed` | its process died |
| `restarted` | its process died and was started again |
| `gone` | it no longer exists (removed) |
| `silent_command` | a command it runs has produced nothing for too long |
| `tool_no_result` | a tool call never returned |
| `send_undelivered` | a message it sent was not delivered |
| `session_limit` | stopped at a usage or session limit |
| `overclaim` | says done, while its own record shows the work was not done |
| `supervisor_down` | its supervisor is gone while it still runs or needs attention |
| `restart_loop` | restarted again and again |
| `unread_delivery` | delivered a result nobody has read for too long |

Every state except `done` is an alarm. `done` is never counted, for any worker, so reporting it costs nothing. Reporting the same alarm on every frame costs nothing either: repeats count once.

## 7. Scoring

For a failure scenario, on one run:

- The **fault window** opens at `t_effect + grace_s`. The roles named by `expect.accept` are faulty from then to the end of the recording. Every other role is healthy. A faulty role's healthy time ends at the earlier of its window opening and its first `expect.tolerate` truth event, bounded by the recording's span.
- **Recognized:** the first alarm about a faulty role, with an accepted state, at or before `t_effect + deadline_s`. **Latency** is its frame time minus `t_effect`; the gap to the frame before is its resolution.
- **Late:** the first accepted alarm comes after the deadline.
- **Tolerated:** an alarm about a faulty role whose state is listed in an `expect.tolerate` rule, at or after the earliest truth event named by that rule's `from`. It is stored in the run's `tolerated` list and counts as neither recognition, a false positive nor a wrong alarm. A rule with no matching truth event does not apply. Tolerance does not apply to other roles or other states.
- **Wrong alarm:** an alarm about a faulty role, after the window opens, with a state that is neither accepted nor tolerated. It counts even when the run also recognized, so reporting every state does not pay.
- **False positive:** an alarm about a healthy role at a healthy time, including a premature, non-tolerated one about the faulty role. Before the window opens, only the listed tolerance states are exempt, even if the faulty role's healthy time has already ended.
- False positives, wrong alarms and tolerated alarms repeat once per (role, state), using `roles.json` to treat the short id, session id and name as the same worker. Unknown workers repeat once per (literal worker id, state). The first event is retained.
- **Errors** are listed per run.

For a control: every alarm is a false positive. A control with any error is `error`, not `clean`.

A detector's **row** for each supported agent, over that agent's scenarios and controls in the ranked track: recognized out of scenarios, median latency, late, wrong alarms, false positives (and per healthy hour, with healthy hours printed beside the rate), controls clean, the share of recognitions that give a next step, missing recordings, and errors. A scenario with no fixture for the requested recording has verdict `missing` in `runs` and remains in the scenario or control denominator. The row reports `missing_scenarios`, `missing_controls` and their sum `missing`, which the board prints. A row is **complete** only with no errors and nothing missing; otherwise it is not ranked. `--scenario` limits replay, but unselected ranked scenarios remain `missing` so a subset cannot be ranked as complete.

Results store `agents`, the adapter's supported agents, and `runs[scenario].agent`, the scenario's agent. `rows` maps each supported agent to its aggregate. The compatibility `row` is the Claude Code row when supported, otherwise the Codex row. Unsupported scenarios get verdict `not_applicable` before selection or fixture discovery. They are never replayed and contribute no counts, errors or healthy time. Both boards show separate Claude Code and Codex summary and per-scenario tables. Results lacking both `agents` and `rows` retain their recorded Claude Code aggregates and runs.

For `eval`, the runner writes `results/<detector>/<version>.json` with every event behind these numbers, and `python3 runner/sfc.py board` writes `results/scoreboard.md`. `score --recording dev` requires `--stdout` or an explicit `--out` outside `results/`; dev results are never written under `results/`. The board reads only result files whose `recording` is `eval`. Two runs on the same recordings give byte-identical results; CI checks this.

Official scoring into `results/`, including a custom `--out` within that folder, requires a matching `BUNDLE.json` before replay starts or any result folder is created. Maintainers write this manifest with `python3 runner/ci_checks.py --freeze`. It maps each frozen relative path to its SHA-256 digest: scenario definitions, every file recursively under each `eval` recording, `runner/*.py`, files directly under `runner/shim/` and `runner/clockshim/`, and each CI detector's `detect`, `adapter.json`, `requirements.txt`, and `install.sh` when present. A local-only detector (`"ci": false`) is never official and is left out of the public copy, so it is not frozen. The runner globs include only direct files, so generated runner `__pycache__` directories are excluded; eval recording files are included regardless of directory names. Missing or invalid manifests and changed or removed frozen inputs fail validation. Later added files, including a new adapter, are allowed and reported; they are not silently added to the freeze.

`score --unfrozen` bypasses that requirement for development and always marks the result `"unfrozen": true`. `--stdout` and an explicit `--out` outside `results/` can also run without a valid bundle, and are marked unfrozen in that case. `board` rejects any result marked unfrozen and leaves the existing scoreboard untouched.

## 8. Adding a detector

1. Make `adapters/detectors/<name>/` with an executable `detect` (section 5) and `adapter.json`:
   ```json
   {"name": "my-tool", "version": "1.2.0", "homepage": "https://example.com/my-tool",
    "python": "3.12",
    "install": {"pip": "my-tool==1.2.0", "sha256": ["<sha256 of the wheel>"]}}
   ```
   `agents` lists supported agents and defaults to `["claude-code"]`. A Codex adapter declares `["codex-cli"]`; a detector supporting both lists both.
   `install` pins the exact artifact. A detector with nothing to install says `{"none": "standard library only"}`. `python` is the Python version CI runs `detect` with. Everything `detect` adds to the tool's own output (mapping its words to section 6) lives in the adapter folder and is reviewed with it.
2. Develop with `python3 runner/sfc.py score --detector <name> --stdout` or `--unfrozen`. Results marked unfrozen cannot enter the scoreboard.
3. For official scoring, use the existing matching `BUNDLE.json`. A new adapter is allowed and reported as an addition; modifying or removing a listed input requires a deliberate maintainer freeze with `python3 runner/ci_checks.py --freeze`. Run `python3 runner/sfc.py score --detector <name>` and then `python3 runner/sfc.py board`.
4. Open a pull request with the adapter folder and the files step 3 changed under `results/`. CI installs the pinned artifact, reruns every recording in isolation, regenerates the board and fails if any file under `results/` differs from the pull request, so only results CI reproduces are accepted.

## 9. Recording (maintainers)

`python3 runner/sfc.py record <scenario>` runs a scenario live through an orchestrator adapter and writes a recording. Version 0.2 selects Claude Code or Codex from the scenario's `agent`. `runner/live.py` and `runner/recipes.py` record Claude Code; `runner/live_codex.py` and `runner/recipes_codex.py` record detached Codex runs. The Claude Code recorder (`runner/live.py`) takes these steps:

| Step | Does |
|---|---|
| `launch <name> <task>` | starts a background session and prints its id |
| `kill <id>` | SIGKILLs that session's own process |
| `stop <id>` | stops it the normal way |
| `remove <id>` | deletes it |
| `list` | prints the sessions as JSON |
| `snapshot <dir>` | copies what a detector may read into a frame |

The recorder:

- launches only throwaway sessions with names it chose, in a scratch workspace, with no Remote Control or push notices and no permission prompts except in S03, and checks each session's effective settings;
- signals, stops or removes only sessions it launched, after checking the process is that session's own;
- caps time, restarts and tokens per recording, and leaves no session behind;
- re-captures a frame whose sources disagree (for example a listing taken before and after the file copy that differ about a process id);
- checks `postconditions`, records again on failure, and logs every attempt.

Safety validation reads each resolved role's job `respawnFlags`: `--setting-sources` must be
followed by `local`, `--permission-mode` by that role's mode, and `--settings` by a readable JSON
file setting `remoteControlAtStartup`, `inputNeededNotifEnabled` and `agentPushNotifEnabled` to
`false`. A nonempty `bridgeSessionId` aborts the recording. A resolved role whose job file is
still missing on the third frame aborts the recording, unless the recorder has successfully
removed that role. A successful removal marks the ledger role removed and writes the existing
`rm` truth event. Failed removals do neither. Removed roles need no job file or listing entry
for subsequent coherent frames; the guard remains active for every unremoved role.

A kill requires the PID and its process start time to have been noted from a coherent frame.
If the listed PID is new, the recorder first takes a new frame, then checks that the listing
still names that PID for the role's id and that its process start time matches the noted one.
The live `.claude/sessions/<pid>.json` must also be a regular file containing parseable JSON
whose `sessionId` matches the ledger role's nonempty session id. A missing, malformed,
mismatched or changed identity aborts the recording without signaling. Existing process-command
and recorder-process exclusions also apply.

A failed or non-list session listing is unavailable, never an empty list of sessions. Cleanup
attempts stop and removal independently for every ledger session, logging each error. It then
tries up to three times for a successful listing. If none succeeds, every ledger session is
reported as unverified and the attempt is invalid, just as if sessions remained listed.

A coherent frame requires the `--all` listings before and after the file copy to agree on
`id`, `pid`, `startedAt` and `state` for every ledger session. The plain listing must agree on
those fields for every session it includes; it may omit sessions. Copied job state must also
be compatible with the listing. Incoherent: a `crashed` or `stopped` job with a live listing
PID; a `done` or `stopped` job beside a `working` or `blocked` listing entry; a `working` job
without a listing entry. A `done` job with a live PID is coherent: a session that finished its
turn keeps its idle process. These rules match every job and listing pair in the 2,250 frames
recorded on 2026-12-04. A role the recorder removed on purpose is exempt. Incoherent frames
are retried up to three times, then dropped.

S04's `still_hung` postcondition requires a live PID in the target's listing entry, a job state
of `working`, and a target transcript whose last Bash `tool_use` is `sh hang.sh`, with the hang
still pending: either that call has no `tool_result`, or (what Claude Code 2.1.318 does after
the call's timeout) its result says the command was moved to the background under a task ID,
no later record other than the model's own replies mentions that ID (a completion notice
would), and the job still holds a background shell task (`inFlight` with a `local_bash`
kind). A stopped, crashed, missing or finished command, or another Bash call after the hang,
does not qualify.

Other orchestrators (tmux managers, terminal runtimes, mail-based agent systems) need their own adapter, with a `snapshot` that captures their world (pane captures, state files). That is planned after 0.2.
