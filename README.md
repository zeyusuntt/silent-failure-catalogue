# Silent failure catalogue

You start a coding agent in the background and go do something else. Then the agent's process is killed, or someone stops it, or a command it runs never returns, and the tool you rely on to tell you says nothing.

This repository records those failures for real and replays them to any monitoring tool, so you can see which ones it notices, how fast, and how often it raises an alarm when nothing is wrong.

Version 0.2 covers Claude Code background sessions (`claude --bg`) and detached Codex CLI runs (`codex exec`).

## What a score means

Each scenario was recorded live: a supervisor session or shell launched a worker, and the recorder caused one failure (a SIGKILL, a stop by someone else, a hang) and logged when it took effect. The recording is a sequence of frames: the job files, transcripts, event streams and process listings as they were, every few seconds.

A detector is replayed over those frames and asked, at every frame, what is wrong now. Its row says:

- how many failures it **recognized**, naming the right kind of trouble, and how soon after the failure (in recorded seconds);
- how many **false alarms** it raised while everything was healthy, including seven Claude Code control scenarios and two Codex controls where nothing goes wrong;
- whether it told the reader what to run next.

It does not say whether an alert would have reached you, or when: that depends on what your supervisor session was doing, and needs live runs (planned). It is also a result on these public recordings only.

## Scoreboard

<!-- board:start -->
### Claude Code background sessions (`claude --bg`)

| Detector | Version | Failures recognized | Controls with no false alarm | False alarms per healthy hour | Median seconds to recognize |
|---|---|---|---|---|---|
| agent-postmortem | 0.6.2 | 6/7 | 7/7 | 0 | 0.397 |
| reference-poller | 0.1.0 | 6/7 | 6/7 | 0.451 | 0.659 |
| agent-postmortem | 0.6.0 | 4/7 | 7/7 | 0 | 0.399 |
| job-file-reader | 0.1.0 | 4/7 | 6/7 | 0.451 | 0.4 |
| claude-agents-state | 0.1.0 | 2/7 | 6/7 | 0.451 | 0.638 |
| agent-postmortem | 0.5.3 | 1/7 | 7/7 | 0 | 0.361 |

### Codex CLI (`codex exec`)

| Detector | Version | Failures recognized | Controls with no false alarm | False alarms per healthy hour | Median seconds to recognize |
|---|---|---|---|---|---|
| codex-rollout-reader | 0.2.0 | 2/2 | 2/2 | 0 | 15.103 |

Not applicable: agent-postmortem 0.5.3, agent-postmortem 0.6.0, agent-postmortem 0.6.2, claude-agents-state 0.1.0, job-file-reader 0.1.0, reference-poller 0.1.0 read Claude Code worlds only.
<!-- board:end -->

Each detector's result on every scenario is in [results/scoreboard.md](results/scoreboard.md). Both tables are generated from `results/` (`python3 runner/sfc.py board` and `scripts/readme_board.py`); do not edit them by hand.

## Try it

Python 3.11 or later, standard library only.

```
python3 runner/sfc.py list
python3 runner/sfc.py score --detector reference-poller
python3 runner/sfc.py board
```

## Add your tool

Write an adapter: one executable that reads a world folder and prints what is wrong as JSON lines. [SPEC.md](SPEC.md) has the contract, the event states and the scoring rules. Score it with `python3 runner/sfc.py score --detector <name>` and `python3 runner/sfc.py board`, then open a pull request with the adapter and the files it changed under `results/`. CI installs your pinned tool, reruns every recording in isolation, and fails if its results differ from yours.

## Scenarios

| ID | What happens |
|---|---|
| S01 | the worker is SIGKILLed; the daemon restarts it and it repeats its last step |
| S02 | someone other than its supervisor stops the worker mid-step |
| S02b | someone other than its supervisor removes the worker mid-step |
| S03 | the worker waits on a permission prompt nobody answers |
| S04 | the worker's command never ends and never prints. In 0.1 and 0.2 a background command's output file is not part of the recording, so a tool that watches that file cannot see it here (SPEC.md section 4b) |
| S08 | the supervisor is stopped while its worker still runs. The traces are the supervisor's pid leaving the `claude agents` listing, its session file and its process; a session that finished its turn keeps its pid in the other Claude Code recordings |
| S09 | the worker is restarted five times in a row |
| N1 to N6 and N8 | controls: a quiet 4-minute build, a worker idle on its own background task, tests piped through `tail`, a supervisor stopping its own worker, a slow API call, a worker waiting on its own subagent, a job queued for a shared slot |

| ID | What happens in Codex CLI |
|---|---|
| C-S01 | `codex exec` is SIGKILLed during a foreground command |
| C-S02 | `codex exec` waits on an open stdin pipe |
| C-N1 | control: a quiet four-minute build succeeds |
| C-N2 | control: a job waits for a shared slot, then succeeds |

Each failure scenario names the real incident behind it in `scenarios/<id>/scenario.json`.

Every scenario records one entry of [TAXONOMY.md](TAXONOMY.md), which defines each kind of failure and each look-alike under a fixed ID. [INCIDENTS.md](INCIDENTS.md) lists the public reports showing that each failure happens.

## Who made this

The catalogue was written by the author of [agent-postmortem](https://github.com/zeyusuntt/agent-postmortem), which is one of the rows. Every scenario has two independent recordings, and only the second (`eval`) is on the scoreboard. Official scoring requires a matching `BUNDLE.json` manifest covering the scenario definitions, eval recordings, runner code, shims, and detector entrypoints, metadata and install files described in [SPEC.md](SPEC.md). Listed inputs cannot change or disappear; later additions are allowed and reported. Development results marked `unfrozen` cannot enter the scoreboard. The four baselines copy no tool's code (one was written by a reader given only SPEC.md and the dev recordings).

The rules that make this checkable without trusting us, and how to dispute a row, are in [GOVERNANCE.md](GOVERNANCE.md).

## License

Code: MIT ([LICENSE](LICENSE)). Scenarios, recordings and results: CC BY 4.0 ([LICENSE-DATA](LICENSE-DATA)).
