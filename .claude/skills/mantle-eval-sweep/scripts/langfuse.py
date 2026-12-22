"""Read the agent's traces back from Langfuse, for either Langfuse Cloud (v3 API)
or a self-hosted Langfuse v4 running in events-only mode.

Both paths return the same shape:
  turns - one per agent turn: id (trace id), sessionId, timestamp, latency
  gens  - every model call in those turns: id, traceId, model, usageDetails,
          costDetails, modelParameters, input, output (a list), startTime, endTime
"""
import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

# The root observation of one agent turn on Langfuse v4. Its name depends on the rasa-pro version:
# rasa.turn (3.23), rasa.message_processing (3.22), Agent.handle_message (the version this client was first
# written for). rasa-pro 3.23 can send a rasa.turn and a rasa.message_processing root for the same turn, so the
# reader takes the first name in this order that has roots in the window, and never two names.
TURN_ROOT_NAMES = ('rasa.turn', 'rasa.message_processing', 'Agent.handle_message')
# Where a v4 turn root carries the conversation id when Langfuse gives no sessionId.
SESSION_KEYS = ('langfuse.session.id', 'attributes.langfuse.session.id', 'rasa.conversation.id',
                'attributes.rasa.conversation.id', 'sender_id', 'attributes.sender_id')


class Langfuse:
    def __init__(self, env):
        self.host = (env.get('LANGFUSE_HOST') or env.get('LANGFUSE_BASE_URL') or 'https://cloud.langfuse.com').rstrip('/')
        # LANGFUSE_SECRET_KEY is Langfuse's own name; some projects call it LANGFUSE_PRIVATE_KEY.
        secret = env.get('LANGFUSE_SECRET_KEY') or env.get('LANGFUSE_PRIVATE_KEY')
        if not env.get('LANGFUSE_PUBLIC_KEY') or not secret:
            raise SystemExit('Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in the project .env (or the environment).')
        key = f"{env['LANGFUSE_PUBLIC_KEY']}:{secret}"
        self.auth = 'Basic ' + base64.b64encode(key.encode()).decode()
        health = self._get('/api/public/health')
        self.version = health.get('version', '')
        # v4 events-only deployments no longer serve /api/public/traces.
        self.v4 = int((self.version or '0').split('.')[0] or 0) >= 4

    def _get(self, path, params=None):
        url = self.host + path + ('?' + urllib.parse.urlencode(params) if params else '')
        for attempt in range(8):
            req = urllib.request.Request(url, headers={'Authorization': self.auth})
            try:
                return json.load(urllib.request.urlopen(req, timeout=60))
            except urllib.error.HTTPError as e:
                if e.code == 429:  # rate limited: wait as told, else back off
                    try:
                        wait = json.load(e).get('details', {}).get('retryAfterSeconds', 30)
                    except ValueError:
                        wait = 30
                    time.sleep(wait + 2)
                    continue
                raise
            except urllib.error.URLError:
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f'Langfuse kept failing for {path}')

    # -- paging ---------------------------------------------------------------
    def _pages(self, path, params):
        out, page = [], 1
        while True:
            d = self._get(path, dict(params, limit=100, page=page))
            out += d['data']
            if page >= d['meta']['totalPages']:
                break
            page += 1
        return list({o['id']: o for o in out}.values())  # pages can overlap when new data arrives mid-fetch

    def _cursor(self, params):
        out, cursor = [], None
        while True:
            p = dict(params, limit=100)
            if cursor:
                p['cursor'] = cursor
            d = self._get('/api/public/v2/observations', p)
            out += d['data']
            cursor = (d.get('meta') or {}).get('cursor')
            if not cursor or not d['data']:
                break
        return list({o['id']: o for o in out}.values())

    # -- fetch one window -------------------------------------------------------
    def fetch(self, frm, to, sessions):
        """Turns and model calls between frm and to (ISO times) for the given session ids."""
        sessions = set(sessions)
        if self.v4:
            roots = []
            for name in TURN_ROOT_NAMES:
                roots = self._cursor(dict(fromStartTime=frm, toStartTime=to, name=name, fields='core,basic,metadata'))
                if roots:
                    break
            turns = [dict(id=r['traceId'], sessionId=_session_id(r), timestamp=r['startTime'], latency=_latency(r))
                     for r in roots]
            turns = [t for t in turns if t['sessionId'] in sessions]
            ids = {t['id'] for t in turns}
            raw = self._cursor(dict(fromStartTime=frm, toStartTime=to, type='GENERATION', fields='core,basic,usage,model,metadata,io'))
        else:
            roots = self._pages('/api/public/traces', dict(fromTimestamp=frm, toTimestamp=to))
            turns = [dict(id=t['id'], sessionId=t.get('sessionId'), timestamp=t['timestamp'], latency=t.get('latency') or 0)
                     for t in roots if t.get('sessionId') in sessions]
            ids = {t['id'] for t in turns}
            raw = self._pages('/api/public/observations', dict(type='GENERATION', fromStartTime=frm, toStartTime=to))
        gens = [dict(id=g['id'], traceId=g['traceId'], model=g.get('model'), usageDetails=g.get('usageDetails') or {},
                     costDetails=g.get('costDetails') or {}, modelParameters=g.get('modelParameters') or {},
                     input=g.get('input'), output=_as_list(g.get('output')), startTime=g['startTime'], endTime=g.get('endTime'))
                for g in raw if g['traceId'] in ids]
        return turns, gens

    # -- list prices ----------------------------------------------------------
    def prices(self, model, service_tier):
        """Per-token list prices Langfuse uses for this model and tier (Standard tier if none matches)."""
        models = self._pages('/api/public/models', {})
        for m in models:
            if re.match(m.get('matchPattern') or '^$', model):
                tiers = m.get('pricingTiers') or []
                for t in sorted(tiers, key=lambda t: -t.get('priority', 0)):
                    conds = t.get('conditions') or []
                    tier_cond = [c for c in conds if c.get('key') == 'service_tier']
                    size_cond = [c for c in conds if c.get('usageDetailPattern')]
                    if size_cond:
                        continue  # large-context tiers do not apply to these short prompts
                    if not tier_cond and service_tier in (None, 'standard', 'default'):
                        return t['prices']
                    if tier_cond and service_tier in tier_cond[0].get('values', []):
                        return t['prices']
                return {k: v.get('price') for k, v in (m.get('prices') or {}).items()}
        return {}


def _session_id(root):
    """The conversation id of a v4 turn root: Langfuse's sessionId, else the first of SESSION_KEYS in the metadata."""
    metadata = root.get('metadata') or {}
    return root.get('sessionId') or next((metadata[k] for k in SESSION_KEYS if metadata.get(k)), None)


def _latency(root):
    """Seconds from start to end. v4 observations carry startTime and endTime, but no latency field."""
    if root.get('latency') is not None:
        return root['latency']
    if not root.get('endTime'):
        return 0
    start, end = (datetime.fromisoformat(root[k].replace('Z', '+00:00')) for k in ('startTime', 'endTime'))
    return (end - start).total_seconds()


def _as_list(out):
    """Langfuse v4 returns output as a JSON string; Cloud returned a list of messages / tool calls."""
    if isinstance(out, str):
        try:
            parsed = json.loads(out)
        except ValueError:
            parsed = None
        return parsed if isinstance(parsed, list) else [{'role': 'assistant', 'content': out}]
    return out if isinstance(out, list) else []
