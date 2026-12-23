#!/usr/bin/env python3
"""Run a Mantle agent's eval suite across every model configuration in sweep.yml, unattended.

For each configuration: point the orchestrator's model group at it, start the agent
on a build of the project, run the suite through the rasa-tools MCP server, check in Langfuse that the
calls really used those settings, and record pass counts, cost, tokens and timing.
The optional models: block in sweep.yml sets the simulated user, the eval judge and
Mantle's completion judge for the whole sweep. integrations.yml and eval/conftest.yml
are restored byte for byte at the end, however the sweep stops.

At the end it prints the command of the mantle-eval-sweep-publish skill, which turns the results
into a dashboard.

Run with the Python of the project's virtualenv (the one `rasa` is installed in):

  python sweep.py --project <mantle project> --dry-run
"""
import argparse
import asyncio
import datetime as dt
import glob
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ruamel.yaml import YAML

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import langfuse  # noqa: E402
import rows  # noqa: E402

PROJECT = Path.cwd()  # set from --project in main()
RASA = Path(sys.executable).with_name('rasa')
yaml = YAML()
yaml.preserve_quotes = True
yaml.indent(mapping=2, sequence=4, offset=2)  # the layout Mantle's own YAML files use
# Project files a build packages; a build is reused while these match the project.
BUILD_INPUTS = ['agent.yml', 'responses.yml', 'memory.yml', 'hooks.py', 'hooks/**/*.py', 'lib/**/*.py', 'skills/**/*']
BUILDS = {False: 'sweep-as-is', True: 'sweep-completion-judge'}  # keyed by "completion_judge is set"
# The model group the completion judge from sweep.yml's models: block gets, in the build's
# agent.yml and integrations.yml and in the project's integrations.yml while the sweep runs.
JUDGE_GROUP = 'eval_sweep_completion_judge'
# sweep.yml's models: block. Each is a model entry with at least provider and model.
ROLES = {
    'simulator': 'the simulated user (eval/conftest.yml simulation.llm)',
    'eval_judge': 'the eval judge that scores criteria and metrics (eval/conftest.yml evaluation.llm)',
}
# completion_judge is not a role here: rasa-pro 3.22 judges skill completion with the orchestrator's model and
# ignores agent.yml completion_judge, and rasa-pro 3.23.0 removed the completion judge.
NO_COMPLETION_JUDGE = ("models.completion_judge has no effect on this project's rasa-pro: the completion judge uses "
                       "the assistant's model (3.22) or no longer exists (3.23). Remove it.")
CONFTEST_SECTIONS = {'simulator': 'simulation', 'eval_judge': 'evaluation'}
# Keys of a configuration that are not model settings.
META_KEYS = {'id', 'name', 'cost_hint'}
# Model settings cleared from the entry unless a configuration sets them, so a setting left in
# integrations.yml (say temperature: 0) does not leak into configurations that don't ask for it.
DEFAULT_RESET_KEYS = ['reasoning_effort', 'thinking', 'output_config', 'temperature', 'top_p', 'service_tier', 'max_tokens']
# How the entry reaches its provider. A configuration on the project's provider keeps those of integrations.yml.
# One that changes the provider keeps only the ones it gives, so no key goes to the server of another provider.
CONNECTION_KEYS = {'provider', 'api_key', 'api_base', 'api_version', 'deployment'}
# rasa-pro 3.23.0 takes any value of these for a gateway, and then asks Anthropic for no prompt caching.
ANTHROPIC_ADDRESS_VARS = ('ANTHROPIC_BASE_URL', 'ANTHROPIC_API_BASE')
ANTHROPIC_HOST = 'api.anthropic.com'
PUBLISH_SKILL = '/mantle-eval-sweep-publish'
# evaluate_agent refuses a call with more scenarios than this: rasa-pro's MAX_SCENARIOS_PER_BATCH
# (rasa.builder.copilot.mcp_server.constants, 50 in 3.22 and 3.23). Not imported: that import loads
# rasa's package chain, which can import the langfuse package that this folder's langfuse.py hides.
MAX_SCENARIOS_PER_BATCH = 50


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def load_env():
    """Process environment, with the project's .env on top (it names the Langfuse the agent reports to).

    An Anthropic address variable with the normal address becomes empty, so that Claude models use the prompt
    cache. Empty and not removed: rasa loads .env again and sets a variable that is missing. A gateway stays.
    """
    env = dict(os.environ)
    path = PROJECT / '.env'
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for name in ANTHROPIC_ADDRESS_VARS:
        if urllib.parse.urlsplit(env.get(name, '')).hostname == ANTHROPIC_HOST:
            env[name] = ''
            log(f'{name} is the normal Anthropic address: emptied for the sweep, so that Claude models use the prompt cache')
    return env


def model_settings(c):
    return {k: v for k, v in c.items() if k not in META_KEYS}


def config_name(c):
    if c.get('name'):
        return c['name']
    effort = c.get('reasoning_effort')
    parts = [c['model'], 'default reasoning' if effort is None else 'no reasoning' if effort == 'none' else f'{effort} reasoning']
    if 'temperature' in c:
        parts.append(f"temperature {c['temperature']}")
    parts.append(f"{c['service_tier']} tier" if c.get('service_tier') else 'standard tier')
    parts += [f'{k} {v}' for k, v in model_settings(c).items()
              if k not in ('model', 'reasoning_effort', 'temperature', 'service_tier') and k not in CONNECTION_KEYS]
    return ', '.join(parts)


# -- builds -------------------------------------------------------------------
def project_build_files():
    out = set()
    for pattern in BUILD_INPUTS:
        for f in glob.glob(str(PROJECT / pattern), recursive=True):
            p = Path(f)
            if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc':
                out.add(os.path.relpath(f, PROJECT))
    return out


def dumps(data):
    buf = io.StringIO()
    yaml.dump(data, buf)
    return buf.getvalue()


def build_agent_yml(judge):
    """agent.yml as the build packs it: the project's, pointed at JUDGE_GROUP when a completion judge is set."""
    text = (PROJECT / 'agent.yml').read_bytes()
    if not judge:
        return text
    data = yaml.load(text)
    data['completion_judge'] = {'model_group': JUDGE_GROUP}
    return dumps(data).encode()


def with_judge_group(data, judge):
    """integrations.yml data with JUDGE_GROUP holding the completion judge's model (no change without one)."""
    if judge:
        groups = [g for g in data['model_groups'] if g['id'] != JUDGE_GROUP]
        data['model_groups'] = groups + [{'id': JUDGE_GROUP, 'models': [dict(judge)]}]
    return data


def build_is_current(path, judge):
    if not path.exists():
        return False
    with tarfile.open(path) as tar:
        packed = {m.name.removeprefix('mantle_snapshot/'): m for m in tar.getmembers()
                  if m.isfile() and m.name.startswith('mantle_snapshot/')}
        for rel in project_build_files():
            want = build_agent_yml(judge) if rel == 'agent.yml' else (PROJECT / rel).read_bytes()
            if rel not in packed or tar.extractfile(packed[rel]).read() != want:
                return False
    return True


def ensure_build(env, judge):
    name = BUILDS[bool(judge)]
    path = PROJECT / 'models' / f'{name}.tar.gz'
    if build_is_current(path, judge):
        log(f'build {name}: up to date')
        return name
    log(f'build {name}: training' + (f' (completion judge in model group {JUDGE_GROUP})' if judge else ''))
    with tempfile.TemporaryDirectory(prefix='sweep-train-') as tmp:
        ignore = shutil.ignore_patterns('models', 'builds', 'results', '.git', '__pycache__', '*.log', '.venv', 'venv', 'node_modules')
        shutil.copytree(PROJECT, tmp, dirs_exist_ok=True, ignore=ignore)
        if judge:  # the group must exist for rasa train to accept agent.yml naming it
            (Path(tmp) / 'agent.yml').write_bytes(build_agent_yml(judge))
            integrations = Path(tmp) / 'integrations.yml'
            integrations.write_text(dumps(with_judge_group(yaml.load(integrations.read_text()), judge)))
        out = subprocess.run([str(RASA), 'train', '--fixed-model-name', name, '--out', str(PROJECT / 'models')],
                             cwd=tmp, env=env, capture_output=True, text=True)
        if out.returncode != 0 or not path.exists():
            raise RuntimeError(f'rasa train failed for {name}:\n{out.stdout[-2000:]}\n{out.stderr[-2000:]}')
    return name


# -- integrations.yml -----------------------------------------------------------
def model_group_id():
    agent = yaml.load((PROJECT / 'agent.yml').read_text())
    return agent['orchestrator']['model_group']


def configured_entry(data, cfg, managed_keys):
    """The orchestrator's first model entry in integrations.yml data, changed to this configuration.

    Managed keys (any key a configuration sets, plus the reset keys) are removed when this
    configuration leaves them out, so each one runs with exactly the settings it lists on top
    of the entry's other keys. Connection keys (provider, api_key and the like) stay, except when
    this configuration changes the provider: then the ones it leaves out are removed.
    """
    group = next(g for g in data['model_groups'] if g['id'] == model_group_id())
    entry = group['models'][0]
    settings = model_settings(cfg)
    if settings.get('provider', entry.get('provider')) != entry.get('provider'):
        for key in CONNECTION_KEYS - settings.keys():
            entry.pop(key, None)
    for key in managed_keys:
        if key in settings:
            entry[key] = settings[key]
        elif key in entry and key not in CONNECTION_KEYS:
            del entry[key]
    return group, entry


def apply_config(cfg, managed_keys, original, judge):
    """Point the orchestrator's model group at this configuration and add the completion judge's group, if any;
    everything else in the file stays.

    Starts from the file as it was before the sweep, so nothing carries over from the previous configuration.
    """
    path = PROJECT / 'integrations.yml'
    data = with_judge_group(yaml.load(original), judge)
    group, entry = configured_entry(data, cfg, managed_keys)
    if len(group['models']) > 1:
        log(f"model group {group['id']} has {len(group['models'])} models; only the first is changed")
    log(f"{cfg['id']}: model entry {shown(entry)}")
    with path.open('w') as f:
        yaml.dump(data, f)


def apply_eval_models(models):
    """Write the simulator and eval judge from sweep.yml into eval/conftest.yml; other keys stay."""
    if not any(r in models for r in CONFTEST_SECTIONS):
        return
    path = PROJECT / 'eval' / 'conftest.yml'
    data = yaml.load(path.read_text())
    for role, section in CONFTEST_SECTIONS.items():
        if role in models:
            if data.get(section) is None:
                data[section] = {}
            data[section]['llm'] = dict(models[role])
            log(f'{role}: {shown(models[role])}')
    path.write_text(dumps(data))


def effective_models(models, original_integrations):
    """The model each role runs with, as provider/model: from sweep.yml, else from the project."""
    name = lambda e: f"{e.get('provider', '?')}/{e.get('model', '?')}" if e else None
    conftest = yaml.load((PROJECT / 'eval' / 'conftest.yml').read_text()) or {}
    out = {role: name(models.get(role) or (conftest.get(section) or {}).get('llm'))
           for role, section in CONFTEST_SECTIONS.items()}
    if 'completion_judge' in models:
        out['completion_judge'] = name(models['completion_judge'])
    else:  # the project's own completion_judge group; None means it uses the agent's model
        group_id = (yaml.load((PROJECT / 'agent.yml').read_text()).get('completion_judge') or {}).get('model_group')
        groups = {g['id']: g for g in yaml.load(original_integrations)['model_groups']}
        out['completion_judge'] = name(groups[group_id]['models'][0]) if group_id in groups else None
    return out


def shown(entry):
    """A model entry as text, without secrets: of a key, only the name of its ${NAME} reference."""
    def text(k, v):
        secret = 'key' in k.lower() or 'secret' in k.lower()
        return '(hidden)' if secret and not re.fullmatch(r'\$\{\w+\}', str(v)) else v
    return ', '.join(f'{k}: {text(k, v)}' for k, v in entry.items())


# -- the agent server -----------------------------------------------------------
def port_in_use(port):
    with socket.socket() as s:
        return s.connect_ex(('127.0.0.1', port)) == 0


def http(url, data=None, timeout=10):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data else None,
                                 headers={'Content-Type': 'application/json'} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


# Turns on rasa's per-conversation token store and its /conversations/<id>/engine_tokens endpoint (rasa-pro 3.23).
TOKEN_FLAG = 'RASA_FEATURE_FLAG_SIM_EVAL_EXTENDED'


class Agent:
    def __init__(self, build, port, env, log_path):
        self.port, self.build = port, build
        self.log = open(log_path, 'w')
        self.proc = subprocess.Popen(
            [str(RASA), 'run', '--enable-api', '--inspect', '-m', str(PROJECT / 'models' / f'{build}.tar.gz'), '-p', str(port)],
            cwd=PROJECT, env=dict(env, **{TOKEN_FLAG: 'true'}), stdout=self.log, stderr=subprocess.STDOUT,
            start_new_session=True)

    def engine_tokens(self, conversation_id):
        """rasa's token and cost totals of one conversation's agent model calls, or None when the server has none."""
        try:
            snapshot = json.loads(http(f'http://localhost:{self.port}/conversations/{conversation_id}/engine_tokens')[1])
        except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError) as e:
            log(f'engine_tokens for {conversation_id}: {e}')
            return None
        return snapshot if snapshot.get('status') == 'complete' else None

    def wait_ready(self, timeout=300):
        """Up means /status names this build AND the eval's REST address accepts a message."""
        deadline = time.time() + timeout
        base = f'http://localhost:{self.port}'
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f'agent exited with code {self.proc.returncode}; see {self.log.name}')
            try:
                status = json.loads(http(base + '/status')[1])
                if status.get('model_file') == f'{self.build}.tar.gz':
                    code, _ = http(base + '/webhooks/rest/webhook?stream=true', {'sender': 'sweep-probe', 'message': 'hi'}, timeout=60)
                    if code == 200:
                        return
            except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError):
                pass
            time.sleep(3)
        raise RuntimeError(f'agent not ready after {timeout}s; see {self.log.name}')

    def stop(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        self.log.close()


# -- the eval, through the rasa-tools MCP server ----------------------------------------
def mcp_command():
    path = PROJECT / '.mcp.json'
    try:
        spec = json.loads(path.read_text())['mcpServers']['rasa-tools']
    except (OSError, KeyError, ValueError):
        raise SystemExit(f'No rasa-tools server in {path}. Run `rasa tools init` in the project first.')
    return spec['command'], spec.get('args', [])


async def _evaluate(env, scenarios, experiment, port, errlog):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    command, args = mcp_command()
    # The server's stdout carries JSON-RPC only. LiteLLM writes its records below WARNING to stdout,
    # which the MCP client logs as "Failed to parse JSONRPC message". Warnings and errors go to stderr.
    server_env = dict(env, LITELLM_LOG=env.get('LITELLM_LOG') or 'WARNING')
    params = StdioServerParameters(command=command, args=args, env=server_env, cwd=str(PROJECT))
    async with stdio_client(params, errlog=errlog) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await _evaluate_batches(session, scenarios, experiment, port)


async def _evaluate_batches(session, scenarios, experiment, port):
    """One evaluate_agent call per batch of at most MAX_SCENARIOS_PER_BATCH scenarios. All batches share the
    experiment, so the tool writes them into one results folder. Returns the result of all batches together."""
    success, scenario_results = True, []
    for start in range(0, len(scenarios), MAX_SCENARIOS_PER_BATCH):
        reply = await session.call_tool('evaluate_agent', {
            'scenario_paths': scenarios[start:start + MAX_SCENARIOS_PER_BATCH], 'experiment_timestamp': experiment,
            'run_count': 1, 'show_tracker_events': True, 'rasa_server_url': f'http://localhost:{port}'},
            read_timeout_seconds=dt.timedelta(minutes=30))
        result = json.loads(reply.content[0].text)
        if result.get('scenario_results') is None:  # nothing ran: a set-up error
            raise RuntimeError(f"evaluate_agent: {result.get('message')} {result.get('error')}")
        if not result.get('success'):  # every run of the batch timed out or errored; their run files exist
            log(f"evaluate_agent: {result.get('error')}")
            success = False
        scenario_results += result['scenario_results']
    return dict(success=success, experiment_timestamp=experiment, scenario_results=scenario_results)


def evaluate(env, scenarios, experiment, port, log_path):
    with open(log_path, 'a') as errlog:  # the eval server's own output, kept out of the sweep's
        return asyncio.run(_evaluate(env, scenarios, experiment, port, errlog))


def duplicate_stems(paths):
    """Pairs of scenario paths with the same file stem, case ignored: their results folders would collide."""
    seen, same = {}, []
    for p in paths:
        key = Path(p).stem.casefold()
        if key in seen:
            same.append((seen[key], p))
        seen.setdefault(key, p)
    return same


def read_reports(experiment):
    out = {}
    for f in sorted(glob.glob(str(PROJECT / 'eval' / 'results' / experiment / '*' / 'run_1.txt'))):
        out[Path(f).parent.name] = rows.read_report(f)
    return out


# -- one configuration -------------------------------------------------------------
def run_config(cfg, settings, env, lf, sweep_dir, sweep_id):
    cfg = dict(cfg, name=config_name(cfg))
    cdir = sweep_dir / cfg['id']
    cdir.mkdir(parents=True, exist_ok=True)
    judge = settings['models'].get('completion_judge')
    build = ensure_build(env, judge)
    apply_config(cfg, settings['managed_keys'], settings['original_integrations'], judge)
    log(f"{cfg['id']}: starting the agent ({cfg['name']}, build {build})")
    agent = Agent(build, settings['port'], env, cdir / 'rasa.log')
    runs_out, scen_out, status = [], [], 'ok'
    try:
        agent.wait_ready()
        prices = lf.prices(cfg['model'], cfg.get('service_tier'))
        window_start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        experiments = []
        for i in range(settings['runs_per_config']):
            experiment = dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
            started = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            log(f"{cfg['id']}: run {i + 1} of {settings['runs_per_config']} ({experiment})")
            result = evaluate(env, settings['scenario_paths'], experiment, settings['port'], cdir / 'mcp.log')
            passed = sum(r['runs_passed'] for r in result.get('scenario_results', []))
            errored = sum(r['runs_errored'] for r in result.get('scenario_results', []))
            log(f"{cfg['id']}: run {i + 1} passed {passed}/{len(settings['scenario_paths'])}, errored {errored}")
            experiments.append((experiment, started, read_reports(experiment)))
            if i == 0:  # check the first run used the requested settings before spending more
                turns, gens = fetch_complete(lf, window_start, experiments, log_prefix=cfg['id'])
                problems = rows.settings_mismatches(cfg, gens, judge['model'] if judge else None)
                if problems:
                    status = 'settings mismatch: ' + '; '.join(problems)
                    log(f"{cfg['id']}: STOPPING, {status}")
                    break
        turns, gens = fetch_complete(lf, window_start, experiments, log_prefix=cfg['id'])
        engine = {r['conversation_id']: agent.engine_tokens(r['conversation_id'])
                  for _, _, reports in experiments for r in reports.values()}
        json.dump(engine, open(cdir / 'engine_tokens.json', 'w'))
        for n, (experiment, started, reports) in enumerate(experiments, 1):
            run, scen = rows.build(cfg, experiment, started, f"{cfg['name']} · run {n}", reports, turns, gens, prices,
                                   sweep_id, build, settings['name'], settings['decline_scenarios'], settings['role_models'],
                                   engine)
            if status != 'ok':
                run['notes'] = f'{status} · ' + run['notes']
            runs_out.append(run)
            scen_out += scen
        json.dump(dict(turns=turns, gens=gens), open(cdir / 'langfuse.json', 'w'))
    finally:
        agent.stop()
    return runs_out, scen_out, status


def fetch_complete(lf, window_start, experiments, log_prefix, attempts=6):
    """Fetch until every conversation has all its turns (Langfuse can lag a few seconds)."""
    sessions = {r['conversation_id'] for _, _, reps in experiments for r in reps.values()}
    reports = {f'{e}/{n}': r for e, _, reps in experiments for n, r in reps.items()}
    for attempt in range(attempts):
        to = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        turns, gens = lf.fetch(window_start, to, sessions)
        missing = rows.completeness(reports, turns)
        if not missing:
            return turns, gens
        log(f'{log_prefix}: {len(missing)} conversation(s) not complete in Langfuse yet; waiting')
        time.sleep(20)
    log(f'{log_prefix}: still incomplete after {attempts} tries: {missing[:3]}')
    return turns, gens


# -- reporting ---------------------------------------------------------------------------
def write_report(sweep_dir, runs_all, statuses):
    by = {}
    for r in runs_all:
        by.setdefault(r['config'], []).append(r)
    mean = lambda xs: sum(xs) / len(xs) if xs else 0
    lines = ['| Configuration | Runs | Passed (avg) | Cost / run | Response time | Status |', '|---|---:|---:|---:|---:|---|']
    for cid, rs in by.items():
        lines.append(f"| {rs[0]['config_name']} | {len(rs)} | {mean([r['runs_passed'] for r in rs]):.1f} | "
                     f"${mean([r['cost_usd'] for r in rs]):.3f} | {mean([r['avg_turn_latency_seconds'] or 0 for r in rs]):.2f} s | {statuses.get(cid, 'ok')} |")
    (sweep_dir / 'report.md').write_text('# Sweep report\n\n' + '\n'.join(lines) + '\n')


def load_settings(path):
    if not path.exists():
        raise SystemExit(f'No sweep settings at {path}. Start from sweep.example.yml next to this script.')
    settings = yaml.load(path.read_text())
    settings['name'] = settings.get('name') or PROJECT.name
    settings.setdefault('runs_per_config', 2)
    settings.setdefault('scenarios', 'eval/scenarios/*.yml')
    settings.setdefault('port', 5005)
    settings.setdefault('results_dir', 'eval/sweep/results')
    settings['decline_scenarios'] = set(settings.get('decline_scenarios') or [])
    ids = [c['id'] for c in settings['configs']]
    if len(ids) != len(set(ids)):
        raise SystemExit(f'{path}: configuration ids must be unique')
    for c in settings['configs']:
        if 'model' not in c:
            raise SystemExit(f"{path}: configuration {c['id']} has no model")
    models = settings.get('models') or {}
    for role, entry in models.items():
        if role == 'completion_judge':
            raise SystemExit(f'{path}: {NO_COMPLETION_JUDGE}')
        if role not in ROLES:
            raise SystemExit(f"{path}: models.{role} is not one of {', '.join(ROLES)}")
        if not isinstance(entry, dict) or not entry.get('provider') or not entry.get('model'):
            raise SystemExit(f'{path}: models.{role} needs at least provider and model')
    settings['models'] = models
    reset = settings.get('reset_keys', DEFAULT_RESET_KEYS)
    settings['managed_keys'] = sorted({k for c in settings['configs'] for k in model_settings(c)} | set(reset))
    return settings


def main():
    global PROJECT, RASA
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--project', default='.', help='the Mantle project folder (default: the current folder)')
    ap.add_argument('--config', help='the sweep settings (default: <project>/eval/sweep/sweep.yml)')
    ap.add_argument('--only', nargs='+', help='run only configurations whose id starts with one of these')
    ap.add_argument('--resume', help='an existing sweep folder to finish; configurations already in it are skipped')
    ap.add_argument('--dry-run', action='store_true', help='print the plan, then stop')
    args = ap.parse_args()

    PROJECT = Path(args.project).resolve()
    if not (PROJECT / 'agent.yml').exists():
        raise SystemExit(f'{PROJECT} has no agent.yml: point --project at a Mantle project.')
    if not RASA.exists():
        RASA = Path(shutil.which('rasa') or 'rasa')
    settings = load_settings(Path(args.config).resolve() if args.config else PROJECT / 'eval' / 'sweep' / 'sweep.yml')
    configs = [c for c in settings['configs'] if not args.only or any(c['id'].startswith(o) for o in args.only)]
    settings['scenario_paths'] = sorted(os.path.relpath(p, PROJECT) for p in glob.glob(str(PROJECT / settings['scenarios'])))
    if not settings['scenario_paths']:
        raise SystemExit(f"No scenarios match {settings['scenarios']} in {PROJECT}.")
    if same := duplicate_stems(settings['scenario_paths']):
        raise SystemExit(f'These scenarios have the same file name and would overwrite each other\'s results '
                         f'(evaluate_agent checks this only inside one batch): {same}. Rename one.')
    n = settings['runs_per_config']

    if args.dry_run:
        for role, what in ROLES.items():
            entry = settings['models'].get(role)
            print(f"{role:17} {shown(entry) if entry else 'as the project sets it'}  # {what}")
        print()
        total, known = 0, True
        for c in configs:
            hint = c.get('cost_hint')
            known = known and hint is not None
            total += (hint or 0) * n
            print(f"{c['id']:32} {config_name(c):70} {f'~${hint * n:.2f}' if hint is not None else ''}")
            _, entry = configured_entry(yaml.load((PROJECT / 'integrations.yml').read_text()), c, settings['managed_keys'])
            print(f"{'':32} model entry: {shown(entry)}")
        cost = f'; estimated agent cost ~${total:.2f} (simulator and judge extra)' if known else ''
        print(f"\n{len(configs)} configurations × {n} runs × {len(settings['scenario_paths'])} scenarios{cost}; "
              f"~{len(configs) * (1 + 1.5 * n):.0f} min")
        return

    if port_in_use(settings['port']):
        raise SystemExit(f"Port {settings['port']} is in use. Stop the Rasa server you started; the sweep runs its own.")

    env = load_env()
    lf = langfuse.Langfuse(env)
    log(f'Langfuse {lf.host} (version {lf.version}, {"v4 events API" if lf.v4 else "v3 API"})')

    sweep_dir = Path(args.resume).resolve() if args.resume else PROJECT / settings['results_dir'] / dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    sweep_dir.mkdir(parents=True, exist_ok=True)
    sweep_id = sweep_dir.name
    runs_path, scen_path, state_path = sweep_dir / 'runs.json', sweep_dir / 'scenarios.json', sweep_dir / 'state.json'
    runs_all = json.loads(runs_path.read_text()) if runs_path.exists() else []
    scen_all = json.loads(scen_path.read_text()) if scen_path.exists() else []
    state = json.loads(state_path.read_text()) if state_path.exists() else {}

    original = (PROJECT / 'integrations.yml').read_bytes()
    settings['original_integrations'] = original.decode()
    (sweep_dir / 'integrations.yml.orig').write_bytes(original)
    conftest_path = PROJECT / 'eval' / 'conftest.yml'
    original_conftest = conftest_path.read_bytes()
    (sweep_dir / 'conftest.yml.orig').write_bytes(original_conftest)
    try:
        apply_eval_models(settings['models'])
        settings['role_models'] = effective_models(settings['models'], settings['original_integrations'])
        for cfg in configs:
            if cfg['id'] in state:
                log(f"{cfg['id']}: already done ({state[cfg['id']]}), skipping")
                continue
            try:
                runs_new, scen_new, status = run_config(cfg, settings, env, lf, sweep_dir, sweep_id)
            except Exception as e:  # one failed configuration does not stop the sweep
                runs_new, scen_new, status = [], [], f'failed: {e}'
                log(f"{cfg['id']}: {status}")
            runs_all += runs_new
            scen_all += scen_new
            state[cfg['id']] = status
            runs_path.write_text(json.dumps(runs_all, indent=1))
            scen_path.write_text(json.dumps(scen_all, indent=1))
            state_path.write_text(json.dumps(state, indent=1))
    finally:
        (PROJECT / 'integrations.yml').write_bytes(original)
        conftest_path.write_bytes(original_conftest)
        log('integrations.yml and eval/conftest.yml restored')

    write_report(sweep_dir, runs_all, state)
    log(f'results in {sweep_dir}')
    if runs_all:
        where = sweep_dir.relative_to(PROJECT) if sweep_dir.is_relative_to(PROJECT) else sweep_dir
        print(f'Make a dashboard from Claude Code with: {PUBLISH_SKILL} {where}')


if __name__ == '__main__':
    main()
