"""Checks and ledger rows for one configuration's eval runs."""
import json
import re
from datetime import datetime, timedelta

# Mantle's built-in decline tool; a call outside the scenarios listed in sweep.yml's
# decline_scenarios counts as a misplaced decline.
DECLINE_TOOL = 'cannot_help'

ts_ = lambda s: datetime.fromisoformat(s.replace('Z', '+00:00'))
# The judge's marker sits in modelParameters on some calls and only in the input on others.
is_judge = lambda g: 'skill-exit completion judge' in json.dumps(g.get('modelParameters')) + json.dumps(g.get('input'))
is_resume = lambda g: 'You were in the middle of' in json.dumps(g.get('modelParameters')) + json.dumps(g.get('input'))


def tool_calls(g):
    return [o.get('name') for o in g.get('output') or [] if isinstance(o, dict) and o.get('type') == 'function_call']


def read_report(path):
    """The parts of an eval run_1.txt report the sweep needs."""
    text = open(path).read()
    transcript = text.split('--- Raw Transcript ---')[1].split('--- Latency')[0] if '--- Raw Transcript ---' in text else ''
    criteria_part = text.split('--- Quality Metrics')[0]
    assertions = text.split('--- Assertion Results ---')[1].split('--- Raw')[0] if '--- Assertion Results ---' in text else ''
    err = re.search(r'^error: (.*)', text, re.M)
    return dict(
        conversation_id=re.search(r'^conversation_id: (\S+)', text, re.M).group(1),
        title=re.search(r'^scenario: (.*)', text, re.M).group(1),
        result='ERROR' if err else re.search(r'^overall_result: (\S+)', text, re.M).group(1),
        error=err.group(1)[:200] if err else '',
        user_turns=len(re.findall(r'^\[\d+\] user:', transcript, re.M)),
        failed_criteria=re.findall(r'^\[FAIL\] (.*)\n  rationale: (.*)', criteria_part, re.M),
        failed_assertions=re.findall(r'^\[FAIL\] (.*)', assertions, re.M),
    )


def completeness(reports, turns):
    """Conversations whose trace count is not user turns + 1 (the welcome is a turn of its own)."""
    have = {}
    for t in turns:
        have[t['sessionId']] = have.get(t['sessionId'], 0) + 1
    return [(name, r['user_turns'] + 1, have.get(r['conversation_id'], 0))
            for name, r in reports.items() if r['result'] != 'ERROR' and have.get(r['conversation_id'], 0) != r['user_turns'] + 1]


# The configuration settings that the traces may carry in modelParameters. rasa-pro 3.23 traces carry none of them,
# so the check skips a setting that no agent call carries, and untraced_settings names it in the run notes.
TRACED_SETTINGS = {'reasoning_effort': ('reasoning', 'reasoning_effort'), 'thinking': ('thinking',),
                   'temperature': ('temperature',), 'service_tier': ('service_tier',)}


def _agent_calls(gens):
    return [g for g in gens if not is_judge(g)]


def untraced_settings(cfg, gens):
    """The settings of the configuration that no agent call carries, so the check could not verify them."""
    agent = _agent_calls(gens)
    return [key for key, params in TRACED_SETTINGS.items()
            if key in cfg and not any(g['modelParameters'].get(p) is not None for g in agent for p in params)]


def settings_mismatches(cfg, gens, judge_model=None):
    """Ways the model calls differ from what the configuration (and sweep.yml's completion_judge) asked for.
    A setting that no agent call carries is not checked (see untraced_settings)."""
    agent = _agent_calls(gens)
    problems = []
    judged = {g['model'] for g in gens if is_judge(g)}
    if judge_model and any(not (m or '').startswith(judge_model) for m in judged):
        problems.append(f'completion judge model {sorted(judged)} != {judge_model}')
    if not agent:
        return ["no agent model calls found in Langfuse (if the agent replied with errors, see this configuration's rasa.log)"]
    models = {g['model'] for g in agent}
    if any(not (m or '').startswith(cfg['model']) for m in models):
        problems.append(f"model {sorted(models)} != {cfg['model']}")
    untraced = untraced_settings(cfg, gens)
    if 'reasoning_effort' in cfg and 'reasoning_effort' not in untraced:
        efforts = set()
        for g in agent:
            # OpenAI calls record {"effort": ...} under reasoning; LiteLLM's Anthropic calls record reasoning_effort.
            p = _parsed(g['modelParameters'].get('reasoning') or g['modelParameters'].get('reasoning_effort'))
            if p:
                efforts.add(p.get('effort') if isinstance(p, dict) else str(p))
        if efforts != {cfg['reasoning_effort']}:
            problems.append(f"reasoning {sorted(map(str, efforts))} != {cfg['reasoning_effort']}")
    if 'thinking' in cfg and 'thinking' not in untraced:  # Anthropic's thinking setting, recorded as JSON
        seen = {json.dumps(_parsed(g['modelParameters'].get('thinking')), sort_keys=True) for g in agent}
        want = json.dumps(dict(cfg['thinking']), sort_keys=True)
        if seen != {want}:
            problems.append(f'thinking {sorted(seen)} != {want}')
    for key in ('temperature', 'service_tier'):  # checked only when the configuration sets them
        if key in cfg and key not in untraced:
            seen = {str(g['modelParameters'].get(key)) for g in agent}
            if seen != {str(cfg[key])}:
                problems.append(f'{key} {sorted(seen)} != {cfg[key]}')
    return problems


def _parsed(value):
    """A model parameter Langfuse stored as a JSON string, parsed when it is one."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _use_engine_tokens(row, snapshot, langfuse_calls):
    """Tokens and cost of a scenario row from rasa's token store, which splits the cache reads and writes out of the
    prompt and prices each call with LiteLLM. rasa-pro 3.23 traces carry no cache split. Returns run notes."""
    notes = []
    row.update(input_tokens=snapshot['prompt'] - snapshot['cached'] - snapshot['cache_write'],
               cached_tokens=snapshot['cached'], cache_write_tokens=snapshot['cache_write'],
               output_tokens=snapshot['completion'], total_tokens=snapshot['total'], token_source='engine')
    if snapshot.get('cost') is None:  # a model without a LiteLLM price: no partial sum
        notes.append(f"{row['scenario']}: no list price for every model call, cost 0")
    row.update(cost_usd=round(snapshot.get('cost') or 0, 9), list_price_cost_usd=round(snapshot.get('cost') or 0, 9))
    if snapshot['generations'] != langfuse_calls:
        notes.append(f"{row['scenario']}: {snapshot['generations']} model calls in rasa's token store, "
                     f"{langfuse_calls} in Langfuse")
    return notes


def _timing(ts):
    ts = sorted(ts, key=lambda t: ts_(t['timestamp']))
    start = ts_(ts[0]['timestamp'])
    end = max(ts_(t['timestamp']) + timedelta(seconds=t['latency'] or 0) for t in ts)
    return start, end, sum(t['latency'] or 0 for t in ts), [t['latency'] or 0 for t in ts[1:]]


def _refused(g):
    try:
        verdict = json.loads(g['output'][0]['content'])
        if 'criteria' not in verdict:  # Langfuse v4 wraps the reply in one more message
            verdict = json.loads(verdict['content'])
        return any(not c['passed'] for c in verdict['criteria'])
    except Exception:
        return False


def build(cfg, experiment, started_at, label, reports, turns, gens, prices, sweep_id, build_name, project, decline_scenarios,
          role_models, engine=None):
    """One run row and its scenario rows. engine maps a conversation id to rasa's token store snapshot (or None)."""
    by_trace = {t['id']: t for t in turns}
    rows, all_turns, latencies, notes = [], [], [], []
    for name, r in sorted(reports.items()):
        sid = r['conversation_id']
        ts = [t for t in turns if t['sessionId'] == sid]
        gs = [g for g in gens if by_trace.get(g['traceId'], {}).get('sessionId') == sid]
        usage = lambda k: sum(g['usageDetails'].get(k, 0) for g in gs)
        if ts:
            start, end, agent_s, tl = _timing(ts)
            all_turns += ts
            latencies += tl
        else:
            start = end = None
            agent_s, tl = 0, []
        declines = sum(tool_calls(g).count(DECLINE_TOOL) for g in gs)
        misplaced = declines if name not in decline_scenarios else 0
        resumes = sum(is_resume(g) for g in gs)
        if r['result'] == 'ERROR':
            notes.append(f"{name} errored: {r['error']}")
        elif r['result'] != 'PASS':
            why = '; '.join(f"{c[1][:160]}" for c in r['failed_criteria']) or '; '.join(a[:120] for a in r['failed_assertions'])
            notes.append(f'{name} failed: {why}')
        if misplaced:
            notes.append(f'{name}: {DECLINE_TOOL} called {misplaced}x where no decline was needed')
        if resumes:
            notes.append(f'{name}: {resumes} resume prompt(s)')
        rows.append(dict(
            sweep=sweep_id, experiment=experiment, scenario=name, title=r['title'],
            runs_total=1, runs_passed=int(r['result'] == 'PASS'), runs_errored=int(r['result'] == 'ERROR'), result=r['result'],
            criteria_failed=len(r['failed_criteria']), assertions_failed=len(r['failed_assertions']),
            user_turns=len(ts), llm_calls=len(gs),
            input_tokens=usage('input'), cached_tokens=usage('input_cached_tokens'),
            cache_write_tokens=usage('input_cache_creation'),
            output_tokens=usage('output'), reasoning_tokens=usage('output_reasoning_tokens'),
            total_tokens=(usage('input') + usage('input_cached_tokens') + usage('input_cache_creation')
                          + usage('output') + usage('output_reasoning_tokens')),
            cost_usd=round(sum(g['costDetails'].get('total', 0) or 0 for g in gs), 9),
            list_price_cost_usd=round(sum((prices.get(k) or 0) * v for g in gs for k, v in g['usageDetails'].items() if k != 'total'), 9),
            conversation_seconds=round((end - start).total_seconds(), 1) if start else None, agent_seconds=round(agent_s, 2),
            avg_turn_latency_seconds=round(sum(tl) / len(tl), 2) if tl else None,
            max_turn_latency_seconds=round(max(tl), 2) if tl else None,
            resume_prompts=resumes, misplaced_declines=misplaced,
            completion_checks=sum(is_judge(g) for g in gs), completion_refusals=sum(is_judge(g) and _refused(g) for g in gs),
            token_source='langfuse'))
        snapshot = (engine or {}).get(sid)
        if snapshot:
            notes += _use_engine_tokens(rows[-1], snapshot, len(gs))
    untraced = untraced_settings(cfg, gens)
    if untraced:
        notes.append(f"not in the traces, so not checked: {', '.join(untraced)}")
    total = lambda k: sum(x[k] or 0 for x in rows)
    start, end, agent_s, _ = _timing(all_turns) if all_turns else (None, None, 0, [])
    run = dict(
        sweep=sweep_id, project=project, experiment=experiment, started_at=started_at, label=label,
        notes=' · '.join(notes) if notes else 'All scenarios passed; nothing else stood out.',
        config=cfg['id'], config_name=cfg['name'], model=cfg['model'], reasoning=cfg.get('reasoning_effort', 'default'),
        temperature=str(cfg['temperature']) if 'temperature' in cfg else 'default',
        service_tier=cfg.get('service_tier', 'standard'), agent_build=build_name,
        simulator_model=role_models['simulator'], eval_judge_model=role_models['eval_judge'],
        completion_judge_model=role_models['completion_judge'] or cfg['model'],
        scenarios=len(rows), runs_total=total('runs_total'), runs_passed=total('runs_passed'), runs_errored=total('runs_errored'),
        llm_calls=total('llm_calls'), input_tokens=total('input_tokens'), cached_tokens=total('cached_tokens'),
        cache_write_tokens=total('cache_write_tokens'), output_tokens=total('output_tokens'), reasoning_tokens=total('reasoning_tokens'), total_tokens=total('total_tokens'),
        cost_usd=round(total('cost_usd'), 9), list_price_cost_usd=round(total('list_price_cost_usd'), 6),
        duration_seconds=round((end - start).total_seconds(), 1) if start else None, agent_seconds=round(agent_s, 1),
        avg_turn_latency_seconds=round(sum(latencies) / len(latencies), 2) if latencies else None,
        max_turn_latency_seconds=round(max(latencies), 2) if latencies else None,
        user_turns=len(latencies), resume_prompts=total('resume_prompts'), misplaced_declines=total('misplaced_declines'),
        completion_checks=total('completion_checks'), completion_refusals=total('completion_refusals'))
    return run, rows
