"""Unit tests of the eval sweep's settings check (.claude/skills/mantle-eval-sweep/scripts/sweep.py).

Run from the repository root: python -m pytest tests/unit -q
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip('ruamel.yaml')

SKILL = Path(__file__).resolve().parents[2] / '.claude' / 'skills' / 'mantle-eval-sweep'


def _load_sweep():
    """Load sweep.py by its path. It puts its own folder first on sys.path and imports its client as `langfuse`,
    which would hide the langfuse package from the other tests: put both back afterwards."""
    path, modules = list(sys.path), {k: sys.modules.get(k) for k in ('langfuse', 'rows')}
    try:
        spec = importlib.util.spec_from_file_location('sweep_runner', SKILL / 'scripts' / 'sweep.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = path
        for name, old in modules.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


sweep = _load_sweep()


def test_example_settings_load():
    settings = sweep.load_settings(SKILL / 'sweep.example.yml')
    assert 'completion_judge' not in settings['models']
    assert settings['configs']


def test_completion_judge_is_refused(tmp_path):
    settings = tmp_path / 'sweep.yml'
    settings.write_text(
        'models:\n'
        '  completion_judge: {provider: openai, model: gpt-example}\n'
        'configs:\n'
        '  - {id: c01, model: gpt-example}\n'
    )
    with pytest.raises(SystemExit) as refused:
        sweep.load_settings(settings)
    assert sweep.NO_COMPLETION_JUDGE in str(refused.value)


ANTHROPIC = 'https://api.anthropic.com'
GATEWAY = 'https://gateway.example.com'


@pytest.fixture
def project(tmp_path, monkeypatch):
    """An empty project folder, and a shell without the Anthropic address variables."""
    monkeypatch.setattr(sweep, 'PROJECT', tmp_path)
    for name in sweep.ANTHROPIC_ADDRESS_VARS:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.mark.parametrize('name', ['ANTHROPIC_BASE_URL', 'ANTHROPIC_API_BASE'])
@pytest.mark.parametrize('value, expected', [
    (ANTHROPIC, ''), (ANTHROPIC + '/', ''), (ANTHROPIC + '/v1', ''),
    (GATEWAY, GATEWAY), ('https://api.anthropic.com.example.com', 'https://api.anthropic.com.example.com'),
])
def test_normal_anthropic_address_is_emptied_and_a_gateway_stays(project, monkeypatch, name, value, expected):
    monkeypatch.setenv(name, value)
    assert sweep.load_env()[name] == expected


def test_normal_anthropic_address_in_dotenv_is_emptied(project):
    """The variable must stay in the environment, empty: rasa loads .env again and sets a variable that is missing."""
    (project / '.env').write_text(f'ANTHROPIC_BASE_URL={ANTHROPIC}\n')
    assert sweep.load_env()['ANTHROPIC_BASE_URL'] == ''


def test_unset_anthropic_address_stays_unset(project):
    assert not set(sweep.ANTHROPIC_ADDRESS_VARS) & set(sweep.load_env())


def _entry(project, committed, cfg):
    """The model entry of configuration cfg on top of the committed entry of integrations.yml."""
    (project / 'agent.yml').write_text('orchestrator: {model_group: assistant_llm}\n')
    data = {'model_groups': [{'id': 'assistant_llm', 'models': [dict(committed)]}]}
    managed = sorted(set(cfg) - sweep.META_KEYS | set(sweep.DEFAULT_RESET_KEYS))
    return sweep.configured_entry(data, cfg, managed)[1]


COMMITTED = {'provider': 'openai', 'model': 'gpt-example', 'api_key': '${OPENAI_API_KEY}', 'api_base': 'https://openai.example.com',
             'api_version': 'v1', 'deployment': 'd1', 'temperature': 0, 'timeout': 20}


def test_another_provider_inherits_no_connection_key(project):
    cfg = {'id': 'c', 'provider': 'self-hosted', 'model': 'm', 'api_base': 'http://localhost:8000/v1'}
    assert _entry(project, COMMITTED, cfg) == {
        'provider': 'self-hosted', 'model': 'm', 'api_base': 'http://localhost:8000/v1', 'timeout': 20}


def test_another_provider_keeps_its_own_key(project):
    cfg = {'id': 'c', 'provider': 'anthropic', 'model': 'm', 'api_key': '${ANTHROPIC_API_KEY}'}
    assert _entry(project, COMMITTED, cfg) == {
        'provider': 'anthropic', 'model': 'm', 'api_key': '${ANTHROPIC_API_KEY}', 'timeout': 20}


@pytest.mark.parametrize('provider', [{}, {'provider': 'openai'}])
def test_the_same_provider_keeps_the_connection_keys(project, provider):
    entry = _entry(project, COMMITTED, {'id': 'c', 'model': 'm', **provider})
    assert {k: entry[k] for k in sweep.CONNECTION_KEYS} == {k: COMMITTED[k] for k in sweep.CONNECTION_KEYS}


def test_shown_names_the_key_variable_and_hides_a_value():
    assert sweep.shown({'model': 'm', 'api_key': '${OPENAI_API_KEY}'}) == 'model: m, api_key: ${OPENAI_API_KEY}'
    for value in ('invented-value', '${NAME}invented-value', '${NAME:-invented-value}'):
        assert sweep.shown({'api_key': value, 'client_secret': value}) == 'api_key: (hidden), client_secret: (hidden)'
