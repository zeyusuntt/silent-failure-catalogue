# Changelog

## [0.2.0]

0.2 records a second agent, Codex CLI, and adds three Claude Code controls. The 0.1 recordings and scenario definitions are unchanged, and no 0.1 scenario changed its result for any detector.

### Added

- Codex CLI 0.166 (`codex exec` run detached from a shell): C-S01 (killed during a command), C-S02 (waiting on an open stdin pipe), and the controls C-N1 (a quiet four-minute build) and C-N2 (a job queued for a shared slot). The baseline `codex-rollout-reader` reads them.
- Claude Code controls N5 (a slow API call that answers), N6 (a worker waiting on its own subagent) and N8 (a job queued for a shared slot). Each agent now has as many controls as failure scenarios: 7 and 7 for Claude Code, 2 and 2 for Codex.
- Recordings keep each recorded session's subagent transcripts and their metadata.
- A row per agent: a detector is scored only on the agents it declares in `adapter.json` (`agents`), and the board has one table per agent. A detector that does not read an agent's worlds is listed as not applicable there.
- TAXONOMY.md (failure kinds and look-alikes under fixed IDs), INCIDENTS.md (the public reports behind each kind), GOVERNANCE.md (rules for a maintainer who also wrote a scored tool). Every adapter says who wrote it.
- A pinned row for agent-postmortem 0.6.2.

### Not in 0.2

- L7, a permission prompt the supervisor answers: Claude Code 2.1.318 can answer a prompt only through interactive `claude attach`.
- Background command output files are still not part of a recording, which limits S04 (SPEC.md section 4b).
- Codex C-S03 (a command that never ends) and C-S04 (a usage limit).

### Rows

Computed once on the eval recordings after the freeze. "Controls" counts the controls with no false alarm.

| Row | 0.1 | 0.2 | Why |
|---|---|---|---|
| agent-postmortem 0.5.3 | 1/7 recognized, 4/4 controls | 1/7, 7/7 | three new controls, all clean |
| agent-postmortem 0.6.0 | 4/7, 4/4 | 4/7, 7/7 | three new controls, all clean |
| agent-postmortem 0.6.2 | none | 6/7, 7/7 | new row; recognizes S08 and S09, misses S04 (no output files, SPEC.md section 4b) |
| claude-agents-state 0.1.0 | 2/7, 3/4 | 2/7, 6/7 | three new controls, all clean; the N4 false alarm is unchanged |
| job-file-reader 0.1.0 | 4/7, 3/4 | 4/7, 6/7 | three new controls, all clean; the N4 false alarm is unchanged |
| reference-poller 0.1.0 | 6/7, 3/4 | 6/7, 6/7 | three new controls, all clean; the N4 false alarm is unchanged |
| codex-rollout-reader 0.2.0 | none | Codex 2/2, 2/2 | new row |

For the three Claude Code baselines, false alarms per healthy hour fell from 0.569 to 0.451: the same single false alarm over more healthy time (2.218 hours instead of 1.756). Median latencies did not change.

## [0.1.0-dev]

Seven Claude Code failure scenarios and four controls, recorded live twice each; the replay runner and scoring; three baselines. Not published.
