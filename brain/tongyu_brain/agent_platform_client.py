"""Authenticated catalog discovery and explicitly published agent invocation."""
from datetime import datetime, timezone
import time
from urllib.parse import urlsplit
import uuid

import httpx

from .redaction import redact


def origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
            parsed.username or parsed.password or parsed.query or parsed.fragment or
            parsed.path not in ('', '/')):
        raise ValueError('Use an HTTP(S) origin without credentials, paths, or query parameters')
    return parsed.scheme + '://' + parsed.netloc


class AgentPlatformClient:
    def __init__(self, base_url, catalog_key, published_origin=None, client=None):
        if not catalog_key:
            raise ValueError('CATALOG_KEY is required for catalog discovery')
        self.origin = origin(base_url)
        self.published_origin = origin(published_origin or base_url)
        self.catalog_key = catalog_key
        self.client = client or httpx.Client(timeout=httpx.Timeout(165, connect=10),
                                             follow_redirects=False, trust_env=False)

    def invoke(self, account_id, agent_id, message, session_id=None, purpose="integration_smoke_test"):
        agent_id = str(uuid.UUID(agent_id))
        if not account_id or not message.strip():
            raise ValueError('An account ID and nonempty message are required')
        session_id = session_id or 'tongyu-bridge-' + uuid.uuid4().hex
        if not 1 <= len(session_id) <= 128:
            raise ValueError('session_id must have 1 to 128 characters')
        catalog = self.client.get(self.origin + '/api/discovery/v1/agents',
                                  headers={'X-Catalog-Key': self.catalog_key})
        catalog.raise_for_status()
        agent = next((a for a in catalog.json()['items'] if a.get('id') == agent_id), None)
        if not agent or agent.get('require_auth') is not False:
            raise ValueError('Select an explicitly unauthenticated agent with a published invocation contract')
        path = '/api/v1/agents/' + agent_id + '/invoke'
        if (agent.get('call_url') != self.published_origin + path or
                agent.get('method', '').upper() != 'POST' or
                not isinstance(agent.get('request_example'), dict) or
                agent.get('result_path') not in ('data.text', 'data.result')):
            raise ValueError('The catalog does not provide a supported invocation contract on the approved origin')
        request = {'session_id': session_id, 'input': {'message': message, 'data': {}}}
        started_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        start = time.monotonic()
        # The directory credential is deliberately absent from this request.
        response = self.client.post(self.origin + path, json=request,
                                     headers={'Content-Type': 'application/json'})
        elapsed_ms = round((time.monotonic() - start) * 1000)
        finished_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        response.raise_for_status()
        result = response.json()
        if (result.get('success') is not True or result.get('code') != 200 or
                result.get('session_id') != session_id or not isinstance(result.get('data'), dict)):
            raise ValueError('Agent did not return a successful response for the requested session')
        value = result['data'].get(agent['result_path'].split('.')[1])
        if (agent['result_path'] == 'data.text' and (not isinstance(value, str) or not value.strip()) or
                agent['result_path'] == 'data.result' and not isinstance(value, dict)):
            raise ValueError('Agent response does not contain its declared result')
        return redact({'schema_version': 'agent-platform-invocation-v1',
                       'account_id': account_id, 'agent_id': agent_id, 'agent_name': agent.get('name'),
                       'session_id': session_id, 'trace_id': 'agent-platform:' + agent_id + ':' + session_id,
                       'started_at': started_at, 'finished_at': finished_at, 'latency_ms': elapsed_ms,
                       'http_status': response.status_code, 'success': True,
                       'request': request, 'response': result, 'result_path': agent['result_path'],
                       'event_granularity': 'agent_invocation', 'model_usage': None, 'cost': None,
                       'purpose': purpose, 'training_eligible': False})

    def agents(self, allowed_ids):
        response = self.client.get(self.origin + '/api/discovery/v1/agents',
                                   headers={'X-Catalog-Key': self.catalog_key})
        response.raise_for_status()
        result = []
        for agent in response.json()['items']:
            aid = agent.get('id')
            if (aid in allowed_ids and agent.get('require_auth') is False and
                    agent.get('call_url') == self.published_origin + '/api/v1/agents/' + aid + '/invoke' and
                    agent.get('method', '').upper() == 'POST' and
                    agent.get('result_path') in ('data.text', 'data.result') and
                    isinstance(agent.get('request_example'), dict)):
                result.append({'id': aid, 'name': str(agent.get('name') or aid)[:200]})
        return result

    def close(self):
        self.client.close()
