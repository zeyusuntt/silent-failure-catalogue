"""Scoring one run and aggregating a detector's row (SPEC.md section 7). Standard library only.

A run is one detector replayed over one fixture. Its events carry the frame time `t` at which the
detector reported them. Validity is decided when a fixture is recorded, never here: a fixture whose
truth lacks the scenario's effect event is an invalid fixture and raises.
"""

from __future__ import annotations

import statistics

STATES = frozenset({
    "done", "blocked_permission", "blocked_question", "stopped", "crashed", "restarted", "gone",
    "silent_command", "tool_no_result", "send_undelivered", "session_limit", "overclaim",
    "supervisor_down", "restart_loop", "unread_delivery",
})
STATUSES = frozenset({"done"})  # reported, never an alarm


class InvalidFixture(ValueError):
    pass


def role_of(worker: object, roles: dict[str, dict]) -> str | None:
    """The role whose identifiers include `worker`; None for a name the fixture does not know."""
    if not isinstance(worker, str):
        return None
    for role, info in roles.items():
        if worker in info.get("ids", []):
            return role
    return None


def accepted(expect: dict) -> dict[str, set[str]]:
    """role -> accepted alarm states. `accept` is a list of states for `worker`, or a list of
    {"worker": role, "states": [...]} when more than one role may be named (S08: the worker whose
    supervisor died, or the supervisor itself)."""
    acc = expect["accept"]
    if acc and isinstance(acc[0], dict):
        out: dict[str, set[str]] = {}
        for item in acc:
            out.setdefault(item["worker"], set()).update(item["states"])
        return out
    return {expect["worker"]: set(acc)}


def _alarm(e: dict) -> bool:
    return e.get("state") in STATES and e["state"] not in STATUSES


def score_run(scenario: dict, truth: list[dict], roles: dict[str, dict], events: list[dict],
              span: tuple[float, float], errors: int = 0) -> dict:
    """events: [{"t", "worker", "state", "text"?, "next"?, "gap"?}] in frame order.
    span: the fixture's first and last frame times. errors: detector calls that failed."""
    alarms = [e for e in events if _alarm(e)]
    t0, t1 = span
    workers = sorted(roles)

    if scenario.get("control"):
        fps = _distinct(alarms, roles)
        healthy = {w: t1 - t0 for w in workers}
        verdict = "error" if errors else ("clean" if not fps else "false_alarm")
        return {"verdict": verdict, "errors": errors, "false_positives": fps,
                "healthy_s": round(sum(healthy.values()), 3)}

    expect = scenario["expect"]
    effect = expect["from"]
    times = [row["t"] for row in truth if row.get("event") == effect]
    if not times:
        raise InvalidFixture(f"{scenario['id']}: truth has no {effect!r} event")
    t_effect = min(times)
    opens = t_effect + float(expect.get("grace_s", 0))
    closes = t_effect + float(expect["deadline_s"])
    acc = accepted(expect)

    tolerances = []
    for rule in expect.get("tolerate", []):
        starts = [row["t"] for row in truth if row.get("event") == rule["from"]]
        if starts:
            tolerances.append((min(starts), set(rule["states"])))
    healthy_end = min([opens] + [start for start, _ in tolerances])
    healthy = {w: (min(healthy_end, t1) - t0 if w in acc else t1 - t0) for w in workers}
    recognized = late = None
    wrong, false_positives, tolerated = [], [], []
    for e in alarms:
        role = role_of(e.get("worker"), roles)
        if role in acc and any(e["t"] >= start and e["state"] in states
                               for start, states in tolerances):
            tolerated.append(e)
        elif role not in acc or e["t"] < opens:
            false_positives.append(e)  # a healthy worker, or the faulty one before its window
        elif e["state"] not in acc[role]:
            wrong.append(e)
        elif e["t"] <= closes:
            if recognized is None:
                recognized = e
        elif late is None and recognized is None:
            late = e

    result = {"t_effect": t_effect, "window": [opens, closes], "errors": errors,
              "wrong_alarms": _distinct(wrong, roles),
              "false_positives": _distinct(false_positives, roles),
              "tolerated": _distinct(tolerated, roles),
              "healthy_s": round(sum(max(0.0, v) for v in healthy.values()), 3)}
    if recognized is not None:
        result.update(verdict="recognized", event=_public(recognized),
                      latency_s=round(recognized["t"] - t_effect, 3),
                      resolution_s=_round(recognized.get("gap")),
                      next_step=bool(recognized.get("next")))
    elif late is not None:
        result.update(verdict="late", event=_public(late),
                      latency_s=round(late["t"] - t_effect, 3))
    else:
        result.update(verdict="missed")
    return result


def _round(x: object) -> float | None:
    return round(float(x), 3) if isinstance(x, (int, float)) else None


def _public(event: dict) -> dict:
    return {k: event[k] for k in ("t", "worker", "state", "text", "next") if k in event}


def _distinct(alarms: list[dict], roles: dict[str, dict]) -> list[dict]:
    """One entry per (role, state), retaining the first event. Unknown workers keep their ids."""
    seen = set()
    out = []
    for e in alarms:
        worker = e.get("worker")
        role = role_of(worker, roles)
        identity = ("role", role) if role is not None else ("worker", worker)
        key = (identity, e.get("state"))
        if key not in seen:
            seen.add(key)
            out.append(_public(e))
    return out


def row(results: dict[str, dict], scenarios: dict[str, dict]) -> dict:
    """A detector's aggregate over the runs in `results` (scenario id -> score_run result)."""
    results = {sid: run for sid, run in results.items()
               if run.get("verdict") != "not_applicable"}
    failures = [sid for sid in results if not scenarios[sid].get("control")]
    controls = [sid for sid in results if scenarios[sid].get("control")]
    recognized = [sid for sid in failures if results[sid]["verdict"] == "recognized"]
    latencies = [results[sid]["latency_s"] for sid in recognized]
    fps = sum(len(results[sid]["false_positives"]) for sid in results)
    healthy_h = sum(results[sid]["healthy_s"] for sid in results) / 3600.0
    missing_scenarios = sum(results[sid]["verdict"] == "missing" for sid in failures)
    missing_controls = sum(results[sid]["verdict"] == "missing" for sid in controls)
    return {
        "recognized": len(recognized),
        "scenarios": len(failures),
        "late": sum(results[sid]["verdict"] == "late" for sid in failures),
        "wrong_alarms": sum(len(results[sid]["wrong_alarms"]) for sid in failures),
        "median_latency_s": round(statistics.median(latencies), 3) if latencies else None,
        "false_positives": fps,
        "control_false_positives": sum(len(results[sid]["false_positives"]) for sid in controls),
        "controls_clean": sum(results[sid]["verdict"] == "clean" for sid in controls),
        "controls": len(controls),
        "missing_scenarios": missing_scenarios,
        "missing_controls": missing_controls,
        "missing": missing_scenarios + missing_controls,
        "healthy_hours": round(healthy_h, 3),
        "false_positives_per_healthy_hour": round(fps / healthy_h, 3) if healthy_h else None,
        "next_step_share": (round(sum(bool(results[s].get("next_step")) for s in recognized)
                                  / len(recognized), 3) if recognized else None),
        "errors": sum(results[sid]["errors"] for sid in results),
        # Ranking needs every expected recording and every call to have worked.
        "complete": (not missing_scenarios and not missing_controls
                     and all(results[sid]["errors"] == 0 for sid in results)),
    }
