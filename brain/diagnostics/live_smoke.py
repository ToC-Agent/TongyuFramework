"""Live API verification. Uses two Qwen calls; optional multi-agent task costs more."""
import argparse
from getpass import getpass
import json
import time
import uuid
import httpx


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--multi-agent', action='store_true')
    p.add_argument('--username', required=True)
    args = p.parse_args()
    with httpx.Client(base_url='http://127.0.0.1:18760', trust_env=False, timeout=150) as c:
        account = c.post('/api/auth/login', json={'username': args.username, 'password': getpass('Tongyu account password: ')}).raise_for_status().json()
        c.headers['Authorization'] = 'Bearer ' + account['access_token']
        print('Authenticated account:', account['username'])
        health = c.get('/api/health').raise_for_status().json()
        assert health['version'] == '0.5.0' and health['model'] == 'qwen4-max'
        assert c.post('/api/chat', headers={'Authorization': 'Bearer invalid'}, json={'message':'hello'}).status_code == 401
        sid = c.post('/api/sessions', json={'title':'Live smoke test'}).raise_for_status().json()['session_id']
        code = 'TEST-' + uuid.uuid4().hex[:10]
        first = c.post('/api/chat', json={'session_id':sid,'message':f'Remember project code {code}. Reply only OK.','max_tokens':64}).raise_for_status().json()
        assert first['history_saved']
        chunks=[]
        done=None
        with c.stream('POST','/api/chat/stream',json={'session_id':sid,'message':'What was the project code? Reply with the code only.','max_tokens':128}) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line.startswith('data:'):
                    e=json.loads(line[5:])
                    if e['type']=='delta':
                        chunks.append(e['text'])
                        print(e['text'],end='',flush=True)
                    elif e['type']=='error':
                        raise RuntimeError(e['message'])
                    elif e['type']=='done':
                        done=e
        print()
        assert code in ''.join(chunks) and done and done['history_saved']
        history=c.get('/api/sessions/'+sid).raise_for_status().json()
        assert history['turns']==2
        events=c.get('/api/traces',params={'session_id':sid}).raise_for_status().json()['items']
        assert sum(e['kind']=='chat.completed' for e in events)==2
        print('Health / auth / normal-to-stream context / DB / traces: PASS')
        print('Session ID:',sid,'(kept for persistence check)')
        if args.multi_agent:
            tid=c.post('/api/workbench/jobs',json={'instruction':'Use a planning employee and a review employee to propose and review a concise test plan for a Python calculator. Text only. Keep each answer under 400 words.','team_id':'coding-team'}).raise_for_status().json()['task_id']
            print('Task ID:',tid)
            deadline=time.monotonic()+300
            while time.monotonic()<deadline:
                t=c.get('/api/tasks/'+tid).raise_for_status().json()
                print('Progress:',t['status'],', '.join(s['agent_id']+':'+s['status'] for s in t.get('steps',[])),flush=True)
                if t['status'] in ('succeeded','failed','cancelled','interrupted'):
                    if t['status'] != 'succeeded':
                        events = c.get('/api/traces', params={'task_id': tid, 'limit': 1000}).raise_for_status().json()['items']
                        for e in events:
                            if e['kind'] in ('model.failed', 'model.retry', 'task.failure_details', 'agent.failed'):
                                print('Failure:', e['kind'], e['agent_id'], json.dumps(e['details'], ensure_ascii=False))
                        raise AssertionError(t['error'])
                    print('Task plan:',json.dumps(t['plan'],ensure_ascii=False))
                    print('Final result:',t['result'])
                    print('Multi-agent live task: PASS (inspect node count and plan)')
                    break
                time.sleep(2)
            else:
                raise TimeoutError('Task still running; inspect /studio or task '+tid)
        c.post('/api/auth/logout').raise_for_status()


if __name__=='__main__':
    main()
