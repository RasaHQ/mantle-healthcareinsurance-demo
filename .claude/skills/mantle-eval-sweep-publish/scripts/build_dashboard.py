"""Build one self-contained dashboard.html from a sweep folder of the mantle-eval-sweep skill.

  python build_dashboard.py <sweep folder> --figures   # print the figures to write findings.json from
  python build_dashboard.py <sweep folder>             # check findings.json and write dashboard.html

Needs only the Python standard library, and sends nothing anywhere. findings.json names the figures as references,
for example {{c01.cost_usd}}, and this script fills them in from runs.json and scenarios.json.
"""
import argparse
import json
import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / 'dashboard' / 'page.html'
DATA_MARK = '__SWEEP_DATA__'
# The sweep notes this once per scenario; the page says it once, in the cost.
NO_PRICE_NOTE = 'no list price for every model call, cost 0'
SECTIONS = {'headline': (1, 1), 'takeaway': (3, 6), 'config_note': None, 'next_step': (1, 3), 'method': (1, None)}

usd = lambda v: f'${v:.3f}' if v >= 0.1 else f'${v:.4f}'
one = lambda v: f'{v:.1f}'.removesuffix('.0')
whole = lambda v: f'{v:,.0f}'
seconds = lambda v: f'{v:.2f} s'
# The figures of a configuration, each the mean of its runs, with how a reference shows it.
FIGURES = {
    'runs_passed': one, 'runs_errored': one, 'pass_rate': lambda v: f'{v:.1%}', 'cost_usd': usd,
    'avg_turn_latency_seconds': seconds, 'max_turn_latency_seconds': seconds, 'duration_minutes': lambda v: f'{v:.0f} min',
    'llm_calls': one, 'total_tokens': whole, 'input_tokens': whole, 'cached_tokens': whole, 'cache_write_tokens': whole,
    'output_tokens': whole, 'cached_share': lambda v: f'{v:.1%}', 'resume_prompts': one, 'misplaced_declines': one,
}
# Shown as they are, not averaged.
FACTS = ('config_name', 'model', 'runs', 'scenarios')


def mean(values):
    """The mean, or None when a run has no value: an average over fewer runs would mislead."""
    values = list(values)
    return sum(values) / len(values) if values and None not in values else None


def missing_price(scenario_rows):
    """Why a run has no cost ('' when it has one). The sweep records a cost of 0 for calls without a list price."""
    called = [s for s in scenario_rows if s['llm_calls']]
    unpriced = [s for s in called if not s['cost_usd']]
    if not unpriced:
        return ''
    return 'no list price' if len(unpriced) == len(called) else f'no price for {len(unpriced)} of {len(called)} scenarios'


def run_view(run, scenario_rows):
    """The fields of a run that the page shows. Output includes the reasoning tokens for both token sources."""
    why = missing_price(scenario_rows)
    prompt = run['input_tokens'] + run['cached_tokens'] + run['cache_write_tokens']
    keep = ('experiment', 'label', 'config', 'config_name', 'model', 'reasoning', 'temperature', 'service_tier', 'scenarios',
            'runs_total', 'runs_passed', 'runs_errored', 'llm_calls', 'input_tokens', 'cached_tokens', 'cache_write_tokens',
            'total_tokens', 'avg_turn_latency_seconds', 'max_turn_latency_seconds', 'resume_prompts', 'misplaced_declines')
    notes = ' · '.join(n for n in run['notes'].split(' · ') if not n.endswith(NO_PRICE_NOTE))
    return dict({k: run[k] for k in keep}, notes=notes,
                output_tokens=run['total_tokens'] - prompt,
                cached_share=run['cached_tokens'] / prompt if prompt else None,
                pass_rate=run['runs_passed'] / run['runs_total'] if run['runs_total'] else None,
                duration_minutes=run['duration_seconds'] / 60 if run['duration_seconds'] is not None else None,
                cost_usd=None if why else run['cost_usd'], cost_missing=why)


def load(folder):
    """The page's data, without the findings."""
    runs, scenarios, state = (json.loads((folder / f'{n}.json').read_text()) for n in ('runs', 'scenarios', 'state'))
    if not runs:
        raise SystemExit(f'{folder}/runs.json has no runs')
    by_run = {}
    for s in scenarios:
        by_run.setdefault(s['experiment'], []).append(s)
    views = [run_view(r, by_run.get(r['experiment'], [])) for r in runs]
    configs = []
    for cid in dict.fromkeys(v['config'] for v in views):
        rs = [v for v in views if v['config'] == cid]
        configs.append(dict({k: rs[0][k] for k in ('config', 'config_name', 'model', 'reasoning', 'temperature', 'service_tier',
                                                   'scenarios')},
                            runs=len(rs), status=state.get(cid, 'no status in state.json'),
                            cost_missing=next((r['cost_missing'] for r in rs if r['cost_missing']), ''),
                            **{k: mean(r[k] for r in rs) for k in FIGURES}))
    ran = {c['config'] for c in configs}
    config_of = {v['experiment']: v['config'] for v in views}
    matrix = {}
    for s in scenarios:
        cell = matrix.setdefault(s['scenario'], {}).setdefault(config_of[s['experiment']], [0, 0])
        cell[0] += s['runs_passed']
        cell[1] += 1
    roles = {k: sorted({r[k] for r in runs}) for k in ('simulator_model', 'eval_judge_model')}
    return dict(name=runs[0]['project'], started_at=min(r['started_at'] for r in runs), runs=views, configs=configs,
                failed=[dict(config=c, status=s) for c, s in state.items() if c not in ran], roles=roles,
                matrix=[dict(scenario=name, cells=cells) for name, cells in sorted(matrix.items())])


REFERENCE = re.compile(r'\{\{(.*?)\}\}')


def resolve(expression, data):
    """The text of one reference: c01.cost_usd, c01.runs_passed - c02.runs_passed, c02.cost_usd / c01.cost_usd,
    c01.scenario.<name> or sweep.configs / sweep.runs. Raises ValueError when the data has no such figure."""
    configs = {c['config']: c for c in data['configs']}

    def figure(term):
        cid, _, field = term.partition('.')
        if cid not in configs or field not in FIGURES:
            raise ValueError(f'{term} is not a figure of a configuration')
        if configs[cid][field] is None:
            raise ValueError(f'{term} has no value ({configs[cid]["cost_missing"] or "not measured"})')
        return field, configs[cid][field]

    expression = expression.strip()
    for op in (' - ', ' / '):
        if op in expression:
            (field, a), (other, b) = map(figure, map(str.strip, expression.split(op, 1)))
            if field != other:
                raise ValueError(f'{expression} compares two different figures')
            if op == ' / ':
                if not b:
                    raise ValueError(f'{expression} divides by 0')
                return f'{a / b:.1f}×'
            if field == 'pass_rate' or field == 'cached_share':
                return f'{abs(a - b) * 100:.1f} percentage points'
            return FIGURES[field](abs(a - b))
    if expression in ('sweep.configs', 'sweep.runs'):
        return str(len(data[expression.split('.')[1]]))
    cid, _, field = expression.partition('.')
    if cid in configs and field in FACTS:
        return str(configs[cid][field])
    if cid in configs and field.startswith('scenario.'):
        name = field.removeprefix('scenario.')
        cells = next((m['cells'] for m in data['matrix'] if m['scenario'] == name), {})
        if cid not in cells:
            raise ValueError(f'{expression}: no such scenario in the runs of {cid}')
        return '{} of {}'.format(*cells[cid])
    field, value = figure(expression)
    return FIGURES[field](value)


def typed_numbers(text, data):
    """Numbers written by hand, outside the references and the names of the sweep."""
    text = REFERENCE.sub(' ', text)
    names = {c[k] for c in data['configs'] for k in ('config', 'config_name', 'model')} | {m['scenario'] for m in data['matrix']}
    names |= {f['config'] for f in data['failed']} | {n for ns in data['roles'].values() for n in ns}
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, ' ')
    return re.findall(r'\$?\d+(?:[.,]\d+)*%?', text)


def check_findings(findings, data):
    """The findings with their references filled in, and the numbers to check by hand. Stops on any problem."""
    problems, by_hand, out = [], [], []
    configs = [c['config'] for c in data['configs']]
    for f in findings:
        name = f"{f.get('section')} {f.get('id')}"
        if f.get('section') not in SECTIONS:
            problems.append(f'{name}: unknown section')
        if f.get('config') and f['config'] not in configs:
            problems.append(f"{name}: configuration {f['config']} has no runs")
        done = dict(section=f.get('section'), config=f.get('config') or '', order=f.get('order', 0))
        for part in ('heading', 'body'):
            text = f.get(part) or ''

            def fill(m):
                try:
                    return resolve(m.group(1), data)
                except ValueError as e:
                    problems.append(f'{name}: {e}')
                    return m.group(0)
            done[part] = REFERENCE.sub(fill, text)
            by_hand += [f'{name}: {n}' for n in typed_numbers(text, data)]
        if not done['body'].strip():
            problems.append(f'{name}: no body')
        out.append(done)
    for section, limits in SECTIONS.items():
        n = sum(f['section'] == section for f in out)
        if limits and (n < limits[0] or (limits[1] and n > limits[1])):
            problems.append(f"{section}: {n} rows, expected {limits[0]} to {limits[1] or 'any number'}")
    notes = [f['config'] for f in out if f['section'] == 'config_note']
    problems += [f'{c}: {notes.count(c)} config_note rows, expected 1' for c in configs if notes.count(c) != 1]
    if problems:
        raise SystemExit('findings.json has problems:\n' + '\n'.join(f'- {p}' for p in problems))
    return sorted(out, key=lambda f: f['order']), by_hand


def print_figures(data):
    for c in data['configs']:
        print(f"\n{c['config']}: {c['config_name']} ({c['runs']} run(s) of {c['scenarios']} scenarios, status: {c['status']})")
        for k, show in FIGURES.items():
            print(f"  {k}: {show(c[k]) if c[k] is not None else (c['cost_missing'] if k == 'cost_usd' else '') or 'not measured'}")
        lost = [f'{m["scenario"]} {m["cells"][c["config"]][0]}/{m["cells"][c["config"]][1]}' for m in data['matrix']
                if c['config'] in m['cells'] and m['cells'][c['config']][0] < m['cells'][c['config']][1]]
        print(f"  not passed in every run: {', '.join(lost) or 'none'}")
    print(f"\nPassed in no run of any configuration: {', '.join(m['scenario'] for m in data['matrix'] if not any(p for p, _ in m['cells'].values())) or 'none'}")
    for f in data['failed']:
        print(f"\n{f['config']}: no runs, {f['status']}")
    print('\nSimulator: {simulator_model}. Eval judge: {eval_judge_model}.'.format(**{k: ', '.join(v) for k, v in data['roles'].items()}))


def render(data):
    # "<" is escaped, so that no text of the sweep can close the script element that holds the data.
    return TEMPLATE.read_text().replace(DATA_MARK, json.dumps(data, ensure_ascii=False).replace('<', '\\u003c'))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('folder', type=Path, help='the sweep folder, with runs.json, scenarios.json and state.json')
    ap.add_argument('--figures', action='store_true', help='print the figures and stop')
    args = ap.parse_args()
    data = load(args.folder)
    if args.figures:
        print_figures(data)
        return
    path = args.folder / 'findings.json'
    if not path.exists():
        raise SystemExit(f'No {path}. Write it first (see SKILL.md).')
    data['findings'], by_hand = check_findings(json.loads(path.read_text()), data)
    out = args.folder / 'dashboard.html'
    out.write_text(render(data))
    if by_hand:
        print('Numbers typed by hand, check each one or make it a reference:')
        print('\n'.join(f'- {n}' for n in by_hand))
    print(f'Wrote {out}')


if __name__ == '__main__':
    main()
