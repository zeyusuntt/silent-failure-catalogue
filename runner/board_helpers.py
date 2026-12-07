"""Read agent ownership from saved results, including the original Claude-only format."""
from __future__ import annotations

AGENTS = (
    ('claude-code', 'Claude Code background sessions (`claude --bg`)'),
    ('codex-cli', 'Codex CLI (`codex exec`)'),
)


def legacy(data: dict) -> bool:
    return 'agents' not in data and 'rows' not in data


def rows(data: dict) -> dict:
    """Saved per-agent rows are authoritative; never recalculate recorded aggregates."""
    if 'rows' in data:
        return data['rows'] or {}
    if legacy(data) and data.get('row'):
        return {'claude-code': data['row']}
    return {}


def runs(data: dict, agent: str) -> dict:
    if agent not in rows(data):
        return {}
    return {sid: run for sid, run in data.get('runs', {}).items()
            if run.get('verdict') != 'not_applicable'
            and ('claude-code' if legacy(data) else run.get('agent')) == agent}


def not_applicable(results: list[dict]) -> str:
    names = [f"{data['detector']} {data['version']}" for data in results
             if 'claude-code' in rows(data) and 'codex-cli' not in rows(data)]
    return ('Not applicable: ' + ', '.join(names) + ' read Claude Code worlds only.') if names else ''


def scenario_table(results: list[dict], agent: str) -> list[str]:
    owned = [runs(data, agent) for data in results]
    sids = sorted({sid for group in owned for sid in group})
    lines = ['| Scenario | ' + ' | '.join(f"{d['detector']} {d['version']}" for d in results) + ' |',
             '|---|' + '---|' * len(results)]
    for sid in sids:
        cells = []
        for group in owned:
            run = group.get(sid)
            if run is None:
                cells.append('-')
            elif run['verdict'] in ('recognized', 'late'):
                cells.append(f"{run['verdict']} {run['latency_s']:g}s")
            else:
                cells.append(run['verdict'])
        lines.append(f'| {sid} | ' + ' | '.join(cells) + ' |')
    return lines
