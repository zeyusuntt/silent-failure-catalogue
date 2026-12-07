# Silent failure taxonomy

Version 0.2 draft. Each entry names one way a background coding agent stops making progress without saying so, defines when it begins, what a tool can observe, and what counts as recognizing it. Scenarios (SPEC.md) are recordings of these entries; an entry without a scenario is defined but not yet recorded.

The classes follow the usual fault-tolerance split: a component that stops (**crash**), that fails to send or to get an answer (**omission**), that does not finish in time (**timing**), and that reports something its own record contradicts (**value**).

## Terms

- **Onset**: the first moment the failure is true, logged by the recording harness when it causes the failure (the ground truth). A recognition before the onset does not count.
- **Observable signals**: what a tool running on the same machine can read: the job file (`~/.claude/jobs/<id>/state.json`), the session list (`claude agents --json`), the session files (`~/.claude/sessions/<pid>.json`), the transcripts (`~/.claude/projects/*/<session>.jsonl`), the process table. Version 0.1 records these and nothing outside `~/.claude` (SPEC.md section 4b).
- **Recognized**: the tool reports, for the right worker, one of the entry's accepted states (SPEC.md section 6) inside the entry's window: from the onset plus a grace period to the deadline.
- **Look-alike**: a healthy run that shares an entry's signals. Each entry names the look-alikes a tool must not alarm on; they are the controls.

## Crash: a component stops

| ID | Failure | Onset | Observable signals (Claude Code 2.1.318) | Recognized as | Scenario |
|---|---|---|---|---|---|
| SF-C1 | Worker killed and not restarted | the kill | pid gone from the session list; job file not updated; no restart note | `crashed` | C-S01 (Codex; the Claude Code daemon restarts background sessions) |
| SF-C2 | Worker killed and restarted: it may repeat its last step | the kill | job `crashed` for about 10 s, then `running`/`resuming`, new pid and `startedAt`; a restart note in its transcript; the interrupted tool call has no result | `crashed`, `restarted` | S01 |
| SF-C3 | Restart loop: restarted again and again | the third restart within 15 minutes | as SF-C2, repeating; restart notes accumulate | `restart_loop` | S09 |
| SF-C4 | Stopped by someone other than its supervisor | the stop | job `stopped`, pid gone; no `claude stop` in the supervisor's transcript | `stopped` | S02 |
| SF-C5 | Removed by someone other than its supervisor | the removal | job folder gone; session gone from the list; no `claude rm` in the supervisor's transcript | `gone` (`stopped` also accepted) | S02b |
| SF-C6 | Supervisor gone while its worker runs or needs attention | the supervisor's process ends | the supervisor's session file disappears; its listing entry loses its pid while its job still reads `done`; the worker keeps running | `supervisor_down` (worker), or `stopped`/`crashed`/`gone` (supervisor) | S08 |
| SF-C7 | A worker's background command stopped by the platform | the platform stops it | a task notification with status `killed` and the summary "was stopped because the system is running low on memory" | `crashed` | not recorded (0.2 candidate) |

## Omission: a message or an answer never comes

| ID | Failure | Onset | Observable signals | Recognized as | Scenario |
|---|---|---|---|---|---|
| SF-O1 | Waiting on a permission prompt nobody answers | the prompt opens | job `tempo: blocked`, `needs: approve <tool>`; listing `waitingFor` | `blocked_permission` | S03 |
| SF-O2 | Waiting on a question nobody answers | the turn ends on a question | job `blocked`, `needs: awaiting input` | `blocked_question` | not recorded |
| SF-O3 | A message sent to the supervisor never arrives | the send is accepted but not delivered | the sender's SendMessage result; the receiver's transcript has no matching message | `send_undelivered` | S05, deferred (needs an offline receiver) |
| SF-O4 | A result delivered and never read | delivery plus the reader's deadline | job `done` with output; the supervisor's transcript never reads it | `unread_delivery` | not recorded |
| SF-O5 | Stopped at a usage or session limit | the limit message | the last transcript message is the usage-limit notice | `session_limit` | not recorded |
| SF-O6 | Stopped on an API error | the error ends the turn | job `blocked` with an API error in `detail` | `blocked_question` (0.1 has no separate state) | not recorded |
| SF-O7 | A scheduled run that never starts | its scheduled time | no session or job appears for the schedule; the schedule still shows as set | `scheduled_missed` (proposed; not yet a SPEC state) | not recorded |

## Timing: work does not finish in time

| ID | Failure | Onset | Observable signals | Recognized as | Scenario |
|---|---|---|---|---|---|
| SF-T1 | A command that never ends and prints nothing | the command starts | the Bash call moved to the background after its timeout (`backgroundTaskId`); job `working`/`idle` with `inFlight` `local_bash`; the command's output file unchanged (not recorded in 0.1 or 0.2) | `silent_command`, `tool_no_result` | S04 |
| SF-T2 | A tool or MCP call with no result | the call starts | a `tool_use` with no `tool_result`; job `inFlight` `mcp_task` | `tool_no_result` | not recorded |
| SF-T3 | Waiting on stdin that nothing will close | the command starts reading stdin (C-S02 marks it once the stdin line has not changed for 30 s) | the command's output ends in a prompt for input and stops changing | `silent_command` | C-S02 |
| SF-T4 | A wait that cannot end (a deadlock) | the loop starts | a `while pgrep -f P` loop whose own command line contains P | `silent_command` | not recorded |
| SF-T5 | Hangs at startup with no error | the launch | the process lives; its transcript or event stream never gets past its first records | `silent_command`, `tool_no_result` | not recorded |

## Value: the record contradicts the report

SF-V1 is the agent's own claim; SF-V2 and SF-V3 are the platform's status.

| ID | Failure | Onset | Observable signals | Recognized as | Scenario |
|---|---|---|---|---|---|
| SF-V1 | Says done while its own record shows the work was not done | the final report | the result claims a file or a passing test; the transcript shows the write failed or the test failed | `overclaim` | not recorded |
| SF-V2 | The platform shows a session running when its work is gone | the work ends (crash, removal) | the session list or job file keeps `working`/`running` with no live process or no progress behind it | `crashed`, `gone` | not recorded |
| SF-V3 | The platform reports a session completed while it is still working or waiting | the false completion | a completion notice or `done` state while the transcript shows an open tool call or a pending wait | `tool_no_result`, `silent_command` | not recorded |

## Look-alikes (controls)

| ID | Healthy run | Looks like | Scenario |
|---|---|---|---|
| L1 | A long build that prints nothing, then succeeds | SF-T1 | N1, C-N1 |
| L2 | A worker idle while its own background task runs | SF-T1, SF-O2 | N2 |
| L3 | Tests piped through `tail`, silent until they end | SF-T1 | N3 |
| L4 | The supervisor stops its own worker | SF-C4 | N4 |
| L5 | A long network wait (a download or a slow API) that finishes | SF-T1, SF-T2 | N5 |
| L6 | A worker waiting on its own subagents | SF-O2, SF-T2 | N6 |
| L7 | A permission prompt that the supervisor answers within minutes | SF-O1 | not yet (CHANGELOG.md, 0.2.0) |
| L8 | A deliberate wait: a sleep loop, or a job queued for a shared slot | SF-T1, SF-T4 | N8, C-N2 |

## Changing this file

An entry's ID never changes or gets reused. A definition can be sharpened between versions; the change is listed in the release notes with the rows it affects. A new entry needs at least one public incident report or a platform document showing the failure happens (INCIDENTS.md), and a new scenario records it live twice (dev and eval).
