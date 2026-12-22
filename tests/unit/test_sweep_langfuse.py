"""Unit tests of the eval sweep's Langfuse client (.claude/skills/mantle-eval-sweep/scripts/langfuse.py).

Run from the repository root: python -m pytest tests/unit -q
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

# Load the client by its path: `import langfuse` would load the langfuse package that Rasa uses.
_PATH = Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'mantle-eval-sweep' / 'scripts' / 'langfuse.py'
_spec = importlib.util.spec_from_file_location('sweep_langfuse', _PATH)
sweep_langfuse = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_langfuse)


def _root(trace_id, name, session, start, end, metadata_key='sender_id', session_field=True):
    """A turn root as Langfuse v4 returns it with fields='core,basic,metadata': no latency field."""
    root = dict(id=f'obs-{trace_id}', traceId=trace_id, name=name, type='AGENT', startTime=start, endTime=end,
                metadata={metadata_key: session})
    if session_field:
        root['sessionId'] = session
    return root


def _generation(gen_id, trace_id):
    return dict(id=gen_id, traceId=trace_id, model='gpt-example', usageDetails={'input': 10, 'output': 5, 'total': 15},
                costDetails={'total': 0.001}, modelParameters={'temperature': '0'}, input='[]', output='[]',
                startTime='2026-01-01T10:00:01.000Z', endTime='2026-01-01T10:00:02.000Z')


class FakeLangfuse(sweep_langfuse.Langfuse):
    """The v4 client with the HTTP calls replaced by canned observations."""

    def __init__(self, roots, generations):
        self.v4 = True
        self.roots, self.generations, self.queries = roots, generations, []

    def _cursor(self, params):
        self.queries.append(params)
        if params.get('type') == 'GENERATION':
            return self.generations
        return [r for r in self.roots if r['name'] == params['name']]


WINDOW = ('2026-01-01T09:59:00Z', '2026-01-01T10:10:00Z')


def test_reads_message_processing_roots_with_sender_id():
    roots = [_root('t1', 'rasa.message_processing', 'conv-a', '2026-01-01T10:00:00.000Z', '2026-01-01T10:00:02.500Z',
                   session_field=False),
             _root('t2', 'rasa.message_processing', 'conv-other', '2026-01-01T10:00:00.000Z', '2026-01-01T10:00:01.000Z',
                   session_field=False)]
    lf = FakeLangfuse(roots, [_generation('g1', 't1'), _generation('g2', 't2'), _generation('g3', 'not-a-turn')])

    turns, gens = lf.fetch(*WINDOW, ['conv-a'])

    assert turns == [dict(id='t1', sessionId='conv-a', timestamp='2026-01-01T10:00:00.000Z', latency=2.5)]
    assert [g['id'] for g in gens] == ['g1']


def test_reads_turn_roots_and_ignores_the_older_root_of_the_same_turn():
    roots = [_root('t1', 'rasa.turn', 'conv-a', '2026-01-01T10:00:00Z', '2026-01-01T10:00:01Z',
                   metadata_key='langfuse.session.id', session_field=False),
             _root('t9', 'rasa.message_processing', 'conv-a', '2026-01-01T10:00:00Z', '2026-01-01T10:00:01Z')]
    lf = FakeLangfuse(roots, [_generation('g1', 't1'), _generation('g9', 't9')])

    turns, gens = lf.fetch(*WINDOW, ['conv-a'])

    assert [t['id'] for t in turns] == ['t1']
    assert [g['id'] for g in gens] == ['g1']
    assert [q['name'] for q in lf.queries if 'name' in q] == ['rasa.turn']


def test_falls_back_to_the_next_root_name():
    roots = [_root('t2', 'Agent.handle_message', 'conv-a', '2026-01-01T10:00:03Z', '2026-01-01T10:00:04Z',
                   metadata_key='attributes.sender_id', session_field=False)]
    lf = FakeLangfuse(roots, [])

    turns, _ = lf.fetch(*WINDOW, ['conv-a'])

    assert [t['id'] for t in turns] == ['t2']
    assert [q['name'] for q in lf.queries if 'name' in q] == list(sweep_langfuse.TURN_ROOT_NAMES)


@pytest.mark.parametrize('root, expected', [
    (dict(sessionId='from-field', metadata={'sender_id': 'from-metadata'}), 'from-field'),
    (dict(metadata={'sender_id': 'from-metadata'}), 'from-metadata'),
    (dict(metadata={'attributes.sender_id': 'from-attributes'}), 'from-attributes'),
    (dict(metadata={'langfuse.session.id': 'from-langfuse'}), 'from-langfuse'),
    (dict(metadata={'attributes.langfuse.session.id': 'from-langfuse-attributes'}), 'from-langfuse-attributes'),
    (dict(metadata=None), None),
])
def test_session_id(root, expected):
    assert sweep_langfuse._session_id(root) == expected


@pytest.mark.parametrize('root, expected', [
    (dict(latency=1.25, startTime='2026-01-01T10:00:00Z', endTime='2026-01-01T10:00:09Z'), 1.25),
    (dict(startTime='2026-01-01T10:00:00.250Z', endTime='2026-01-01T10:00:07.375Z'), 7.125),
    (dict(startTime='2026-01-01T10:00:00Z', endTime=None), 0),
])
def test_latency_in_seconds(root, expected):
    assert sweep_langfuse._latency(root) == pytest.approx(expected)
