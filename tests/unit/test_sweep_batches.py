"""Unit tests of the eval sweep's scenario batches (.claude/skills/mantle-eval-sweep/scripts/sweep.py).

A fake MCP session stands in for the rasa-tools server: no server, no LLM call.
Run from the repository root: python -m pytest tests/unit -q
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_sweep_settings import sweep

ROOT = Path(__file__).resolve().parents[2]


class FakeSession:
    """Answers each evaluate_agent call with the next reply, or with one passed entry per scenario."""

    def __init__(self, replies=None):
        self.calls, self.replies = [], list(replies or [])

    async def call_tool(self, name, arguments, read_timeout_seconds=None):
        self.calls.append((name, arguments))
        reply = self.replies.pop(0) if self.replies else dict(
            success=True, experiment_timestamp=arguments['experiment_timestamp'],
            scenario_results=[dict(scenario_name=p, runs_total=1, runs_passed=1, runs_errored=0)
                              for p in arguments['scenario_paths']])
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(reply))])


def run(session, paths, experiment='2026-01-01_00-00-00'):
    return asyncio.run(sweep._evaluate_batches(session, paths, experiment, 7321))


def test_batches_share_one_experiment():
    paths = [f'eval/scenarios/area/s{i:03}.yml' for i in range(121)]
    session = FakeSession()
    result = run(session, paths)
    assert [len(args['scenario_paths']) for _, args in session.calls] == [50, 50, 21]
    assert {args['experiment_timestamp'] for _, args in session.calls} == {'2026-01-01_00-00-00'}
    assert {name for name, _ in session.calls} == {'evaluate_agent'}
    assert result['success'] is True
    assert [r['scenario_name'] for r in result['scenario_results']] == paths


def test_refusal_raises_with_the_tools_error():
    refusal = dict(success=False, scenario_results=None, message='Scenario validation failed.',
                   error='Too many scenarios in one call: got 121, maximum is 50.')
    with pytest.raises(RuntimeError) as failed:
        run(FakeSession([refusal]), ['eval/scenarios/area/a.yml'])
    assert 'Too many scenarios in one call' in str(failed.value)
    assert 'Scenario validation failed.' in str(failed.value)


def test_batch_where_nothing_ran_keeps_its_results():
    errored = dict(success=False, error='Every requested run timed out or errored; nothing was evaluated.',
                   scenario_results=[dict(scenario_name='a', runs_total=1, runs_passed=0, runs_errored=1)])
    result = run(FakeSession([errored]), ['eval/scenarios/area/a.yml'])
    assert result['success'] is False
    assert result['scenario_results'] == errored['scenario_results']


def test_duplicate_stems():
    assert sweep.duplicate_stems(['eval/scenarios/a/x.yml', 'eval/scenarios/b/X.yml', 'eval/scenarios/b/y.yml']) == [
        ('eval/scenarios/a/x.yml', 'eval/scenarios/b/X.yml')]
    suite = [str(p.relative_to(ROOT)) for p in (ROOT / 'eval' / 'scenarios').glob('*/*.yml')]
    assert suite
    assert sweep.duplicate_stems(suite) == []
