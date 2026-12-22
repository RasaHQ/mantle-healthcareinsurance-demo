"""Unit tests of the sweep dashboard (.claude/skills/mantle-eval-sweep-publish/scripts/build_dashboard.py). All figures
are invented.

Run from the repository root: python -m pytest tests/unit -q
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

_PATH = (Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'mantle-eval-sweep-publish' / 'scripts'
         / 'build_dashboard.py')
_spec = importlib.util.spec_from_file_location('build_dashboard', _PATH)
dash = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dash)


def _run(config, n, passed, cost, **extra):
    return dict(dict(
        project='Example assistant', started_at='2026-01-01T10:00:00Z', experiment=f'{config}-{n}', label=f'{config} · run {n}',
        notes='example </script> note', config=config, config_name=f'Model {config}', model='gpt-example', reasoning='none',
        temperature='0', service_tier='standard', simulator_model='openai/sim', eval_judge_model='openai/judge',
        completion_judge_model='hidden-judge', scenarios=2, runs_total=2, runs_passed=passed, runs_errored=0, llm_calls=10,
        input_tokens=100, cached_tokens=300, cache_write_tokens=0, output_tokens=50, reasoning_tokens=20, total_tokens=450,
        cost_usd=cost, duration_seconds=600, avg_turn_latency_seconds=2.0, max_turn_latency_seconds=5.0,
        resume_prompts=0, misplaced_declines=0), **extra)


def _scenario(run, name, passed, cost):
    return dict(experiment=run, scenario=name, runs_passed=passed, llm_calls=5, cost_usd=cost)


@pytest.fixture
def folder(tmp_path):
    """c01 has two priced runs, c02 has no list price, c03 failed before its first run."""
    runs = [_run('c01', 1, 2, 0.2), _run('c01', 2, 1, 0.4), _run('c02', 1, 1, 0, avg_turn_latency_seconds=1.0)]
    scenarios = [_scenario('c01-1', 'one', 1, 0.1), _scenario('c01-1', 'two', 1, 0.1),
                 _scenario('c01-2', 'one', 1, 0.2), _scenario('c01-2', 'two', 0, 0.2),
                 _scenario('c02-1', 'one', 1, 0), _scenario('c02-1', 'two', 0, 0)]
    state = {'c01': 'ok', 'c02': 'ok', 'c03': 'failed: example'}
    for name, data in dict(runs=runs, scenarios=scenarios, state=state).items():
        (tmp_path / f'{name}.json').write_text(json.dumps(data))
    return tmp_path


def _findings(**bodies):
    rows = [('headline', ''), ('takeaway', ''), ('takeaway', ''), ('takeaway', ''), ('config_note', 'c01'),
            ('config_note', 'c02'), ('next_step', ''), ('method', '')]
    return [dict(id=f'f{i}', section=s, order=i, heading='Heading', body=bodies.get(s, 'Text.'), config=c)
            for i, (s, c) in enumerate(rows)]


def test_averages_and_scenario_counts(folder):
    data = dash.load(folder)
    c01, c02 = data['configs']

    assert (c01['runs'], c01['runs_passed'], c01['output_tokens'], c01['cached_share']) == (2, 1.5, 50, 0.75)
    assert c01['cost_usd'] == pytest.approx(0.3)
    assert data['matrix'][1] == dict(scenario='two', cells={'c01': [1, 2], 'c02': [0, 1]})
    assert data['failed'] == [dict(config='c03', status='failed: example')]


def test_a_model_without_a_list_price_has_no_cost(folder):
    data = dash.load(folder)

    assert (data['configs'][1]['cost_usd'], data['configs'][1]['cost_missing']) == (None, 'no list price')
    with pytest.raises(ValueError, match='no list price'):
        dash.resolve('c02.cost_usd', data)


def test_the_price_note_of_each_scenario_is_not_repeated():
    run = _run('c01', 1, 1, 0, notes='one failed: why · one: no list price for every model call, cost 0')

    assert dash.run_view(run, [])['notes'] == 'one failed: why'


def test_a_partly_priced_run_has_no_cost():
    rows = [_scenario('r', 'one', 1, 0.1), _scenario('r', 'two', 1, 0)]

    assert dash.missing_price(rows) == 'no price for 1 of 2 scenarios'


@pytest.mark.parametrize('expression, text', [
    ('c01.cost_usd', '$0.300'), ('c01.config_name', 'Model c01'), ('c01.scenario.two', '1 of 2'), ('sweep.runs', '3'),
    ('c02.runs_passed - c01.runs_passed', '0.5'), ('c01.avg_turn_latency_seconds / c02.avg_turn_latency_seconds', '2.0×'),
])
def test_references(folder, expression, text):
    assert dash.resolve(expression, dash.load(folder)) == text


@pytest.mark.parametrize('expression', ['c09.cost_usd', 'c01.typo', 'c01.scenario.nine', 'c01.cost_usd / c01.runs_passed', ''])
def test_unknown_references_are_refused(folder, expression):
    with pytest.raises(ValueError):
        dash.resolve(expression, dash.load(folder))


def test_findings_are_filled_in_and_typed_numbers_are_listed(folder):
    findings, by_hand = dash.check_findings(_findings(headline='Passed {{c01.runs_passed}}, not 1.7, for Model c01.'), dash.load(folder))

    assert findings[0]['body'] == 'Passed 1.5, not 1.7, for Model c01.'
    assert by_hand == ['headline f0: 1.7']


def test_findings_problems_stop_the_build(folder):
    rows = [f for f in _findings(method='{{c01.typo}}') if f['config'] != 'c02']

    with pytest.raises(SystemExit) as e:
        dash.check_findings(rows, dash.load(folder))

    assert 'c01.typo is not a figure' in str(e.value)
    assert 'c02: 0 config_note rows, expected 1' in str(e.value)


def test_the_page_holds_the_data_and_loads_nothing(folder, monkeypatch):
    (folder / 'findings.json').write_text(json.dumps(_findings()))
    monkeypatch.setattr(sys, 'argv', ['build_dashboard.py', str(folder)])
    dash.main()
    page = (folder / 'dashboard.html').read_text()
    embedded = re.search(r'<script type="application/json" id="sweep-data">(.*?)</script>', page, re.S).group(1)

    assert json.loads(embedded)['runs'][0]['notes'] == 'example </script> note'
    assert not re.search(r'https?://|src=|@import|url\(', page)
    assert 'hidden-judge' not in page
