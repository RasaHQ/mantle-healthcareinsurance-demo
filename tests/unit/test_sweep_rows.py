"""Unit tests of the eval sweep's rows (.claude/skills/mantle-eval-sweep/scripts/rows.py): the settings check when the
traces carry no model parameters, and the tokens and cost from rasa's token store.

Run from the repository root: python -m pytest tests/unit -q
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'mantle-eval-sweep' / 'scripts' / 'rows.py'
_spec = importlib.util.spec_from_file_location('sweep_rows', _PATH)
rows = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rows)

CFG = dict(id='c01', name='example', model='gpt-example', temperature=0, reasoning_effort='none')


def _gen(trace_id='t1', params=None, usage=None, cost=0.002):
    return dict(id=f'g-{trace_id}', traceId=trace_id, model='gpt-example', modelParameters=params or {},
                usageDetails=usage or {'input': 100, 'output': 10, 'total': 110}, costDetails={'total': cost},
                input='[]', output=[], startTime='2026-01-01T10:00:01Z', endTime='2026-01-01T10:00:02Z')


def test_settings_that_no_call_carries_are_not_a_mismatch():
    gens = [_gen()]

    assert rows.settings_mismatches(CFG, gens) == []
    assert rows.untraced_settings(CFG, gens) == ['reasoning_effort', 'temperature']


def test_settings_that_the_calls_carry_are_still_checked():
    gens = [_gen(params={'temperature': '0.7', 'reasoning_effort': 'low'})]

    assert rows.settings_mismatches(CFG, gens) == ['reasoning [\'low\'] != none', 'temperature [\'0.7\'] != 0']
    assert rows.untraced_settings(CFG, gens) == []


def test_the_model_name_is_checked_without_parameters():
    gens = [dict(_gen(), model='other-model')]

    assert rows.settings_mismatches(CFG, gens) == ["model ['other-model'] != gpt-example"]


def _build(engine):
    reports = {'s1': dict(conversation_id='conv-a', title='one', result='PASS', error='', user_turns=1,
                          failed_criteria=[], failed_assertions=[])}
    turns = [dict(id='t1', sessionId='conv-a', timestamp='2026-01-01T10:00:00Z', latency=2.0)]
    return rows.build(CFG, 'exp', '2026-01-01T10:00:00Z', 'run 1', reports, turns, [_gen()], {}, 'sweep', 'build',
                      'project', [], dict(simulator='sim', eval_judge='judge', completion_judge=None), engine)


def test_tokens_and_cost_come_from_the_token_store():
    snapshot = dict(status='complete', prompt=100, completion=10, cached=60, cache_write=5, total=110, generations=1,
                    cost=0.0004, cost_status='complete')

    run, (row,) = _build({'conv-a': snapshot})

    assert (row['input_tokens'], row['cached_tokens'], row['cache_write_tokens']) == (35, 60, 5)
    assert (row['output_tokens'], row['total_tokens'], row['cost_usd']) == (10, 110, 0.0004)
    assert row['token_source'] == 'engine'
    assert run['cost_usd'] == 0.0004
    assert 'not in the traces, so not checked: reasoning_effort, temperature' in run['notes']


def test_without_a_snapshot_the_row_keeps_the_langfuse_figures():
    run, (row,) = _build({'conv-a': None})

    assert (row['input_tokens'], row['cost_usd'], row['token_source']) == (100, 0.002, 'langfuse')


def test_an_unpriced_call_gives_cost_zero_and_a_note():
    snapshot = dict(status='complete', prompt=100, completion=10, cached=0, cache_write=0, total=110, generations=2,
                    cost=None, cost_status='incomplete')

    run, (row,) = _build({'conv-a': snapshot})

    assert row['cost_usd'] == 0
    assert 's1: no list price for every model call, cost 0' in run['notes']
    assert "s1: 2 model calls in rasa's token store, 1 in Langfuse" in run['notes']
