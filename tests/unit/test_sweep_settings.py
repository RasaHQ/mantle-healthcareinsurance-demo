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
