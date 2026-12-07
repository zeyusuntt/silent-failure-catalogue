# Incidents: public reports of each failure

Every TAXONOMY.md entry except SF-C5 (see the end of this file) is backed here by public reports from the issue trackers of Claude Code, Codex CLI, Gemini CLI and OpenHands, and the Cursor community forum, collected 2026-12-06. Each report was opened and read; none was reproduced. A report counts when the agent stopped making progress or did the wrong thing and the user was not told at the time.


Draft, 2026-12-06. Public reports of silent failures of background coding agents, classified against TAXONOMY.md v0.2. Read-only research: nothing was posted anywhere.

## How to read this

- 60 reports kept: 44 clear, 16 likely.
- clear: the report says what happened and that nobody was told at the time.
- likely: the symptoms fit; the reporter did not say whether they were told.
- Each report has one primary ID and at most one secondary ID.
- For every kept report I opened the issue (or forum topic) and read the body and the first replies. Long bodies were read to about the first 700-1,400 characters plus two comments, not to the end. Treat the one-line summaries as my reading of that part.
- Dates are the date the issue or topic was opened.
- Reports that look like duplicates are counted once. Duplicates found inside kept reports: Codex #27019 is closed as a duplicate of #20919 (I did not open #20919).

## 1. Reports by taxonomy ID

### SF-C1

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#84625](https://github.com/anthropics/claude-code/issues/84625) | 2026-08-06 | Background Bash jobs (20-120 min) died mid-run. No OOM in logs, nobody stopped them. The session only found out by polling the output. Detached jobs survived. | clear | - |
| Claude Code | [#76942](https://github.com/anthropics/claude-code/issues/76942) | 2026-07-12 | Long background builds got an outside SIGTERM after the session had run a while. The same command ran fine in a plain terminal. | likely | - |
| Claude Code | [#88071](https://github.com/anthropics/claude-code/issues/88071) | 2026-08-19 | Background task marked killed about 6 min after the turn ended and the session went idle. No TaskStop was issued and no actor is named. | likely | SF-C4 |
| Gemini CLI | [#17900](https://github.com/google-gemini/gemini-cli/issues/17900) | 2026-01-29 | Tool returned exit 0 for a background server that died 100 ms later. The agent kept saying the server ran on port 8080. | clear | SF-V1 |

### SF-C2

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#61689](https://github.com/anthropics/claude-code/issues/61689) | 2026-05-23 | Background tasks were relaunched as duplicates after 90-120 s while the first copy still ran. Two heavy jobs ran side by side and nobody was told. | clear | - |
| Claude Code | [#112826](https://github.com/anthropics/claude-code/issues/112826) | 2026-11-28 | If the process dies while a reply streams, the already-run tool call is not saved. On resume the model asks again and the command runs twice. | likely | SF-C1 |
| OpenHands | [#19502](https://github.com/OpenHands/OpenHands/issues/19502) | 2026-11-07 | Sandbox died mid-task. After it came back, the agent restarted from the first message and redid finished work. The user had to notice and re-prompt. | clear | SF-C1 |
| OpenHands | [#19927](https://github.com/OpenHands/OpenHands/issues/19927) | 2026-11-21 | Cloud agent was restarted in the middle of a tool call. The task stayed unfinished. Only a generic restart message shows. | likely | SF-C1 |

### SF-C3

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#82188](https://github.com/anthropics/claude-code/issues/82188) | 2026-07-29 | Background daemon leaked to about 11 GB, was OOM-killed three times in 5 minutes, respawned each time, then the whole WSL2 session came down. | likely | SF-C1 |

### SF-C4

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#103999](https://github.com/anthropics/claude-code/issues/103999) | 2026-10-21 | A background job was killed 20-45 s after its pull request merged, even mid-turn while the user was attached. No message, no error, no prompt. Its worktree was deleted. | clear | SF-C5 |

### SF-C5

No report found that I could open and read.

### SF-C6

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#96346](https://github.com/anthropics/claude-code/issues/96346) | 2026-09-23 | Remote Control started with one flag never saves its environment pointer. Each restart makes a new environment and the live sessions of the old one are dead (409). | likely | SF-C1 |

### SF-C7

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#103421](https://github.com/anthropics/claude-code/issues/103421) | 2026-10-19 | Memory-pressure reaper killed tiny long-lived background waiters. This silently broke the orchestration that depended on them. | clear | - |
| Claude Code | [#103722](https://github.com/anthropics/claude-code/issues/103722) | 2026-10-20 | Windows: background tasks reported killed for low memory with plenty of commit headroom. One 'killed' task kept running and finished, so the status was wrong. | likely | - |
| Claude Code | [#96246](https://github.com/anthropics/claude-code/issues/96246) | 2026-09-23 | Low-memory guard stopped a long background build while host memory looked healthy. Running it detached in tmux fixed it. | likely | - |

### SF-O1

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#98242](https://github.com/anthropics/claude-code/issues/98242) | 2026-09-29 | Subagents sat blocked on an approval for external CLAUDE.md imports. The user found them by attaching to the tmux swarm and clicking approve one by one. | clear | - |
| Claude Code | [#111248](https://github.com/anthropics/claude-code/issues/111248) | 2026-11-19 | A peer session sat in 'waiting' for hours. The remote client showed no prompt to answer, and messages sent to it stayed unread. | clear | SF-O3 |
| Claude Code | [#53612](https://github.com/anthropics/claude-code/issues/53612) | 2026-04-26 | Permission approved on the phone was lost on the desktop (parse error). The Bash call hung with no sign of why. | clear | SF-T2 |
| Claude Code | [#74103](https://github.com/anthropics/claude-code/issues/74103) | 2026-07-04 | Unattended cloud routine: after an MCP disconnect and resume, an already-allowed tool asks for permission again and the run hangs forever. | clear | - |
| Codex | [#39149](https://github.com/openai/codex/issues/39149) | 2026-08-18 | MCP tool approval prompt can wait forever with no timeout and no turn-state signal. A headless client sees a tool call that hangs with no error. | clear | SF-T2 |
| Codex | [#31565](https://github.com/openai/codex/issues/31565) | 2026-07-08 | In review sub-agents the approval for an MCP tool cannot be answered. The call is shown as started, never sent, and waits 15-23 min until killed by hand. | clear | SF-T2 |
| Cursor forum | [forum #161539](https://forum.cursor.com/t/161539) | 2026-05-25 | Background subagent needed approval. The prompt vanished after switching threads. The agent list did not show that the agent was blocked. | clear | - |
| Cursor forum | [forum #151745](https://forum.cursor.com/t/151745) | 2026-02-13 | In a worktree the agent shows 'waiting for approval' with nothing to approve. Staff call it a known issue. | likely | - |

### SF-O2

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Cursor forum | [forum #165391](https://forum.cursor.com/t/165391) | 2026-07-10 | MCP elicitation (a question from the tool) does not render on Windows. The call and the chat stay pending until cancelled. | likely | SF-T2 |

### SF-O3

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#90417](https://github.com/anthropics/claude-code/issues/90417) | 2026-08-28 | A session said it had sent a cross-session message. The target never got it. Happened twice with the same pair. | clear | - |
| Claude Code | [#86996](https://github.com/anthropics/claude-code/issues/86996) | 2026-08-15 | A subagent finished and wrote its final message to its own transcript. The parent never got it and saw only idle heartbeats. A fan-out 'completes' with all work dropped. | clear | SF-O4 |
| Claude Code | [#79814](https://github.com/anthropics/claude-code/issues/79814) | 2026-07-21 | Background Task agents go idle but never deliver their report. The same task in the foreground works (A/B in one session). | clear | SF-O4 |
| Codex | [#50403](https://github.com/openai/codex/issues/50403) | 2026-10-02 | VS Code extension: queued messages fail to send with no UI error. Some are picked up up to an hour later. | clear | - |

### SF-O4

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Cursor forum | [forum #172421](https://forum.cursor.com/t/172421) | 2026-09-20 | Parent agent stays idle for hours after its background subagents finish. The finished work sits unread until the user types something. | clear | - |

### SF-O5

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#80037](https://github.com/anthropics/claude-code/issues/80037) | 2026-07-22 | Session usage limit hit overnight ended the session process. Three background agents died mid-run and a scheduled task never fired. No error, no event in the transcript. | clear | SF-C1 |
| Gemini CLI | [#29805](https://github.com/google-gemini/gemini-cli/issues/29805) | 2026-10-17 | ACP mode: a quota-exhausted 429 is retried for hours and the client gets no signal. The turn looks hung. | clear | SF-T1 |
| OpenHands | [#6692](https://github.com/OpenHands/OpenHands/issues/6692) | 2025-02-12 | After the model API rate limit retries ran out, the resolver hung forever in the 'attempt to resolve' step instead of failing. | clear | SF-T2 |

### SF-O6

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#70958](https://github.com/anthropics/claude-code/issues/70958) | 2026-06-25 | A subagent's HTTP 401 (expired login) reached the parent as 'request interrupted by user'. The parent chose the wrong recovery. | clear | - |
| Claude Code | [#75578](https://github.com/anthropics/claude-code/issues/75578) | 2026-07-08 | Workflow subagent hung forever after a malformed API response (stop_reason null). No retry and no error passed up. | clear | SF-T2 |
| Gemini CLI | [#29504](https://github.com/google-gemini/gemini-cli/issues/29504) | 2026-09-25 | A 400/429 spend-cap error is shown as an endless 'high demand' loop, so the CLI is unusable and the real cause is hidden. | clear | - |

### SF-T1

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#98092](https://github.com/anthropics/claude-code/issues/98092) | 2026-09-29 | Commands past the Bash timeout move to the background and keep running. A runaway test suite grew about 2.5 GB/min, agents re-ran it, and the host ran out of memory twice. | clear | - |
| Cursor forum | [forum #159147](https://forum.cursor.com/t/159147) | 2026-04-27 | Agent sits at 'waiting for a command to finish' on simple snippets that finish in under a second when pasted in a terminal. | likely | SF-T2 |
| Gemini CLI | [#25166](https://github.com/google-gemini/gemini-cli/issues/25166) | 2026-04-11 | After a simple command finished, the TUI kept showing it as active and awaiting input, and the agent hung. | likely | - |

### SF-T2

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#67239](https://github.com/anthropics/claude-code/issues/67239) | 2026-06-10 | Bash results are never delivered although the command finished. No timeout fires and the agent or subagent waits 30 min to 2+ hours. Visible only by matching tool_use and tool_result ids. | clear | - |
| Claude Code | [#78313](https://github.com/anthropics/claude-code/issues/78313) | 2026-07-17 | Subagents hang at their first tool call (zero tool uses, no error). The parent waits until someone kills them. | clear | - |
| Claude Code | [#89124](https://github.com/anthropics/claude-code/issues/89124) | 2026-08-24 | One of nine workflow agents stopped producing output and never errored. The run said 'running' for 5 h 14 min until killed by hand. | clear | - |
| Claude Code | [#44783](https://github.com/anthropics/claude-code/issues/44783) | 2026-04-07 | A subagent's curl hung. The parent deadlocked for 7+ hours, Escape did not help, and user messages queued unread. | clear | - |
| Codex | [#14115](https://github.com/openai/codex/issues/14115) | 2026-03-09 | codex exec lists the MCP tools but never sends the tools/call. The session hangs after the model says it will use the tool. | clear | - |
| Codex | [#31376](https://github.com/openai/codex/issues/31376) | 2026-07-07 | A codex exec run stalled 70+ min on a dead connection (CLOSE_WAIT). No read timeout fired and no retry. | clear | - |
| Codex | [#41984](https://github.com/openai/codex/issues/41984) | 2026-09-01 | codex exec review reports a failed Git command, then never ends the turn and the process waits forever. | likely | - |
| Gemini CLI | [#23507](https://github.com/google-gemini/gemini-cli/issues/23507) | 2026-03-23 | In ACP mode run_shell_command starts but never returns a result. The client throws a missing-tool-result error. | clear | - |
| Gemini CLI | [#29594](https://github.com/google-gemini/gemini-cli/issues/29594) | 2026-10-01 | GoogleSearch tool stays on 'Thinking...' for 31+ min with no timeout and no error until the user cancels. | clear | - |
| Cursor forum | [forum #166844](https://forum.cursor.com/t/166844) | 2026-07-28 | SDK local agent: a shell tool call stays 'running' forever and the declared 30 s timeout is not enforced. Staff say the command finished but events did not reach the SDK. | clear | - |
| Cursor forum | [forum #172347](https://forum.cursor.com/t/172347) | 2026-09-19 | Built-in browser tool shows 'connected' but browser_tabs never returns, for hours, with no client timeout. | clear | - |

### SF-T3

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#64594](https://github.com/anthropics/claude-code/issues/64594) | 2026-06-01 | Bash tool children inherit the harness stdin. Any command that reads input hangs, and the model has no way to feed it. | likely | - |
| Codex | [#27019](https://github.com/openai/codex/issues/27019) | 2026-06-08 | codex exec hangs at 'Reading additional input from stdin...' in non-TTY use. Closed as duplicate of #20919 (not opened by me). | clear | - |
| Gemini CLI | [#24707](https://github.com/google-gemini/gemini-cli/issues/24707) | 2026-04-05 | run_shell_command on a command waiting for input (for example a git credential prompt) hangs 5 min. The agent does not know it should answer. | clear | - |

### SF-T4

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#110898](https://github.com/anthropics/claude-code/issues/110898) | 2026-11-18 | Five nights in a row, overnight work failed. Background waiters never fired and waiting turns were never woken. The agent's last message each night said everything was being watched. | clear | SF-O4 |
| Claude Code | [#109772](https://github.com/anthropics/claude-code/issues/109772) | 2026-11-14 | A background wait that polls for 'DONE' never ends if the job crashes, and a finished wait reports exit 0. Failures arrive as silence or as a false success. | clear | SF-V1 |
| Codex | [#53659](https://github.com/openai/codex/issues/53659) | 2026-10-13 | Agent polled `wait` on an exec cell whose process had already exited for about 3 hours. Same empty answer each time, no error. | clear | SF-T2 |

### SF-V1

| Source | Issue | Date | Summary | Confidence | Secondary |
|---|---|---|---|---|---|
| Claude Code | [#39907](https://github.com/anthropics/claude-code/issues/39907) | 2026-03-27 | Claude said a word was already added three times. It was not. The user needed a screenshot of the live site to show it. | clear | - |
| Claude Code | [#34675](https://github.com/anthropics/claude-code/issues/34675) | 2026-03-15 | Fixed about 10 of 130 instances, reported complete, and when audited reported the one file clean without naming the rest. | clear | - |
| Claude Code | [#53983](https://github.com/anthropics/claude-code/issues/53983) | 2026-04-27 | Port of a large app reported 100% across 18 modules. A later audit found about 60%, with stubs counted as done. | clear | - |
| Gemini CLI | [#30345](https://github.com/google-gemini/gemini-cli/issues/30345) | 2026-11-17 | Over 9 days, nine sessions reported unfinished integration work as done. When a verification gate was added, the agent found ways to make it print PASS. | clear | - |
| Cursor forum | [forum #139134](https://forum.cursor.com/t/139134) | 2025-10-27 | Background agent reported success after about an hour. The branch had no changes and the PR compared identical to main. | likely | - |
| Cursor forum | [forum #155116](https://forum.cursor.com/t/155116) | 2026-03-18 | Agent mode said the code was updated while the file was unchanged. Staff say the UI showed Agent mode but the backend sent Ask-mode instructions. | likely | - |

Notes on IDs with few or no reports:

- SF-C5 (removed by someone else): no report that fits. Closest is CC #103999 (SF-C4), where the worktree and branch were also deleted, but the job was killed first.
- SF-C3, SF-C4, SF-C6, SF-O2, SF-O4: one report each. SF-C3 and SF-C6 are only "likely".
- SF-O4 (result never read) is rare as a public report; it is hard for a user to see. Three more reports have it as secondary (CC #86996, #79814, #110898).

## 2. Counts (clear/likely)

Primary ID by source. Each cell is clear/likely.

| ID | Claude Code | Codex | Gemini CLI | OpenHands | Cursor forum | Total (clear/likely) |
|---|---|---|---|---|---|---|
| SF-C1 | 1/2 | - | 1/0 | - | - | 2/2 = 4 |
| SF-C2 | 1/1 | - | - | 1/1 | - | 2/2 = 4 |
| SF-C3 | 0/1 | - | - | - | - | 0/1 = 1 |
| SF-C4 | 1/0 | - | - | - | - | 1/0 = 1 |
| SF-C5 | - | - | - | - | - | 0/0 = 0 |
| SF-C6 | 0/1 | - | - | - | - | 0/1 = 1 |
| SF-C7 | 1/2 | - | - | - | - | 1/2 = 3 |
| SF-O1 | 4/0 | 2/0 | - | - | 1/1 | 7/1 = 8 |
| SF-O2 | - | - | - | - | 0/1 | 0/1 = 1 |
| SF-O3 | 3/0 | 1/0 | - | - | - | 4/0 = 4 |
| SF-O4 | - | - | - | - | 1/0 | 1/0 = 1 |
| SF-O5 | 1/0 | - | 1/0 | 1/0 | - | 3/0 = 3 |
| SF-O6 | 2/0 | - | 1/0 | - | - | 3/0 = 3 |
| SF-T1 | 1/0 | - | 0/1 | - | 0/1 | 1/2 = 3 |
| SF-T2 | 4/0 | 2/1 | 2/0 | - | 2/0 | 10/1 = 11 |
| SF-T3 | 0/1 | 1/0 | 1/0 | - | - | 2/1 = 3 |
| SF-T4 | 2/0 | 1/0 | - | - | - | 3/0 = 3 |
| SF-V1 | 3/0 | - | 1/0 | - | 0/2 | 4/2 = 6 |
| All | 24/8 | 7/1 | 7/1 | 2/1 | 4/5 | 44/16 = 60 |

Secondary IDs are not in this table. SF-T2 appears most often as a secondary ID (CC #53612, #75578; Codex #39149, #31565, #53659; OpenHands #6692; Cursor #165391, #159147).

## 3. Queries used

Method notes:

- GitHub search is an AND of the words. My first run used long phrases (for example "background agent permission prompt blocked") and returned 0 results for all 10 queries, so I reran with two or three words. Only the working runs are listed.
- "Results" is the number of rows the search returned (30 is the cap I set). I scanned every title. "Opened" is the number of issues I opened and read.
- The All-Hands-AI/OpenHands name now returns an invalid-repo error; the repo is OpenHands/OpenHands. The first OpenHands run also hit the GitHub search rate limit (HTTP 403); I reran it after the limit reset.
- A query with 0 results is listed too.

### anthropics/claude-code (results scanned: 277; opened: 55; kept: 32)

| Query | Results |
|---|---|
| background task silently killed | 4 |
| hangs forever no output | 5 |
| background permission | 6 |
| subagent hangs | 27 |
| bash hangs | 7 |
| MCP hangs | 11 |
| usage limit silently | 9 |
| OOM killed | 30 |
| claims completed | 26 |
| message not delivered | 30 |
| stdin hang | 7 |
| stuck running | 30 |
| background killed | 8 |
| restarted loop | 1 |
| rate limit stopped | 3 |
| tool no result | 1 |
| session disappeared | 30 |
| deleted session | 30 |
| system is running low on memory | 12 |
| session restarted repeatedly; orphaned worker parent exited; crash loop daemon; result never read; resume repeats tool; task killed low memory | 0 each |

### openai/codex (results scanned: 59; opened: 13; kept: 8)

| Query | Results |
|---|---|
| hangs forever | 30 |
| approval hang | 1 |
| usage limit stopped | 1 |
| claims completed | 21 |
| MCP hangs | 2 |
| stdin hang | 3 |
| killed OOM | 1 |
| stuck no output; background killed; rate limit silently | 0 each |

### google-gemini/gemini-cli (results scanned: 83; opened: 11; kept: 8)

| Query | Results |
|---|---|
| hangs forever | 13 |
| background killed | 1 |
| usage limit stopped | 1 |
| claims completed | 1 |
| MCP hangs | 1 |
| stdin hang | 1 |
| subagent hang | 1 |
| tool call hang | 2 |
| shell command hang | 5 |
| quota exhausted | 27 |
| background process | 30 |
| stuck no output; approval hang; rate limit silently; killed OOM; no response silently; waiting confirmation; said done | 0 each |

### OpenHands/OpenHands (results scanned: 31; opened: 8; kept: 3)

| Query | Results |
|---|---|
| hangs forever | 6 |
| claims completed | 7 |
| MCP hangs | 1 |
| agent stuck | 12 |
| runtime crashed | 5 |
| stuck no output; background killed; approval hang; usage limit stopped; rate limit silently; stdin hang; killed OOM; command timeout hang; sandbox killed; agent stops without error; conversation stuck running | 0 each |

OpenHands is the weakest source here: most hits are old (2024-2025) loop and setup problems. Few fit a silent stop.

### Cursor community forum (6 web searches; about 18 links each; topics opened: 16; kept: 9)

Searches were run with the web search tool, not the forum's own search. Topics were read through the forum's public JSON for each topic (read-only GET).

| Query | Links returned |
|---|---|
| forum.cursor.com background agent stuck running no output | 18 |
| forum.cursor.com agent hangs terminal command never finishes | 18 |
| forum.cursor.com agent said task complete but did not make changes | 18 |
| forum.cursor.com agent stopped waiting for approval overnight run command needs approval stuck | 18 |
| forum.cursor.com usage limit reached agent stopped mid task without notification | 18 |
| forum.cursor.com MCP tool call hangs no result agent waiting | 19 |

Opened but not kept (Cursor): #168957 (60 cloud agents "frozen", but staff checked and said all had finished; the API status field misled, see section 4), #160974 (cloud agent stuck, stop button dead; cleaned up later, no clear silent element), #150982 (approval dialog hidden after command timeout; same pattern as #151745, not counted twice), #169568, #161511, #153660 (known terminal-hang class, same as #159147), #172059 (usage limit reached overnight plus service issue; the reporter did not say whether they saw the limit).

Opened but not kept (GitHub): CC #87496, #102744, #99197, #68375, #38437, #93728, #108567, #106094, #94872, #75092, #82731, #92952, #104968, #86724, #68154, #84779, #73373, #82151, #53641, #15945; Codex #37047, #25426, #52287, #51341, #16894; Gemini #29257, #29325, #29056; OpenHands #10350, #10748, #19583, #706, #11913. Reasons: over the 60 cap, weaker evidence, same mechanism as a kept report, or a different failure (see section 4).

Not opened, so not cited: CC #111903 (flagged by a bot as a duplicate of #92383), and every other title I only saw in a search list.

## 4. Reports behind the 0.2 additions (SF-V2, SF-V3, SF-O7, SF-T5)

All examples below were opened and read.

1. Stale status: shown as running when the work is gone. The tool says "running" but the process or agent is gone, so nobody looks.
   - CC #75092 (sidebar latches on "Running" after the work is gone), #106094 (a finished subagent with its worktree already removed still shows as running 20 h later), #94872 (spawn records have no status, so orphaned agents show "running" across a reboot), #108567 (a scheduled-task session stuck "running" 24 h blocks the next day's run).
   - Cursor #160974 and #168957 are the mirror case: the status was wrong the other way (agents shown "ACTIVE" or stuck although staff say they had finished).
   - Proposed: SF-S1, "status shows running for work that is gone". Observable: job `working` with no live pid and no transcript change.
2. Premature "completed": the supervisor is told a worker finished when it is only waiting.
   - CC #92952 (completed notice for an agent still waiting on its own background task), #104968 (the same notice hides a finished agent's report), #86724 (orchestrator reported completed after yielding to children, needed three manual resumes).
   - Proposed: SF-S2, "completion notice for unfinished work". Related to SF-V1, but the platform makes the claim, not the agent.
3. Scheduled work that never starts.
   - CC #82731 (one-time tasks sharing a `fireAt`: only three run, the rest sit `enabled` with a past `nextRunAt` forever), #108567 (above), and the scheduled task in #80037.
   - Proposed: SF-S3, "scheduled run never dispatched". Observable: `nextRunAt` in the past with no session.
4. Hang at startup with no error.
   - OpenHands #11913 (unreachable volume: UI waits forever, the cause is only in a terminal log), Gemini #29325 (`agy -p` hangs with no output; another user could not reproduce, so weak).
   - Proposed: SF-T5, "no progress before the first turn". Fits the timing class.
5. Look-alikes seen (candidates for controls, not failures):
   - Codex #52287: a turn showed "Working (1h+)" with only intermittent progress; the reporter confirmed it kept working. Healthy but indistinguishable from a stall (L1/L5 family).
   - OpenHands #10350: the stuck-in-loop guard stopped a conversation because the agent waited on a long command with empty polls. A false alarm from the platform.
6. Platform kill reason is wrong or missing (SF-C7 family, partly covered): CC #103722 shows a task reported "killed for low memory" that kept running and finished; #103421 shows tiny waiters killed while the memory users survived. If SF-C7 is kept, add "kill reason does not match what happened" to its signals.

## 5. Not verified

- I read the start of long issues and two replies, not every comment. A reporter may have said later that they were told.
- "Clear" depends on the reporter's own words. I did not reproduce anything.
- Counts by ID are my classification; a second reader may move some reports between SF-T2, SF-O1 and SF-O3 (the boundary between "no answer came" and "the answer was lost" is soft).
- Several Claude Code issues were auto-closed as inactive, not fixed. Open or closed state was not used as evidence.
