"""Local-only Nginx + mock Brain protocol check; never touches SCNet or real data."""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

os.environ['TONGYU_ENV_FILE'] = os.devnull
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def serve(root, port):
    import asyncio
    import uvicorn
    from tongyu_brain.main import create_app
    from tongyu_brain.gateway import create_gateway
    from tongyu_brain.dev_server import MockModel
    class SlowStream(MockModel):
        async def stream_chat(self, messages, *args):
            yield {'type': 'delta', 'text': 'STREAM-BEGIN '}
            await asyncio.sleep(.5)
            yield {'type': 'delta', 'text': messages[-1]['content']}
            yield {'type': 'done', 'finish_reason': 'stop'}
    uvicorn.run(create_gateway(create_app, root, SlowStream()), host='127.0.0.1', port=port,
                access_log=False, log_level='error', ws_max_size=1048576)


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def check():
    import httpx
    from websockets.sync.client import connect
    from websockets.exceptions import InvalidStatus
    upstream, ingress = free_port(), free_port()
    while ingress == upstream:
        ingress = free_port()
    processes = []
    with tempfile.TemporaryDirectory(prefix='tongyu-proxy-smoke-') as folder:
        root = Path(folder)
        (root / 'logs').mkdir()
        template = Path(__file__).resolve().parents[2] / 'deploy/https/nginx.conf'
        configuration = template.read_text().replace('listen 18762;', f'listen 127.0.0.1:{ingress};').replace('127.0.0.1:18760', f'127.0.0.1:{upstream}')
        config = root / 'nginx.conf'
        config.write_text(configuration)
        command = ['/usr/sbin/nginx', '-p', str(root) + '/', '-c', str(config)]
        tested = subprocess.run([*command, '-t'], capture_output=True, text=True)
        if tested.returncode:
            raise RuntimeError('Local Nginx configuration check failed: ' + tested.stderr)
        try:
            processes.append(subprocess.Popen([sys.executable, '-B', __file__, '--serve', str(root/'accounts'), str(upstream)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            processes.append(subprocess.Popen([*command, '-g', 'daemon off;'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            with httpx.Client(base_url=f'http://127.0.0.1:{ingress}', trust_env=False, timeout=10) as c:
                deadline = time.monotonic() + 10
                while True:
                    try:
                        if c.get('/api/health').status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Temporary proxy/Brain did not become ready')
                    time.sleep(.05)
                assert c.get('/api/auth/me').status_code == 401
                assert c.get('/studio').status_code == 404
                users = []
                for name in ('smoke_alice', 'smoke_bob'):
                    body = {'username': name, 'password': secrets.token_urlsafe(24)}
                    assert c.post('/api/auth/register', json=body).status_code == 201
                    login = c.post('/api/auth/login', json=body)
                    login.raise_for_status()
                    users.append(login.json())
                a, b = ({'Authorization': 'Bearer ' + u['access_token']} for u in users)
                sid = c.post('/api/sessions', headers=a, json={'title':'proxy body test'}).json()['session_id']
                assert c.get('/api/sessions/'+sid, headers=b).status_code == 404
                assert c.post('/api/admin/publish', headers=a).status_code == 403
                first_delta = completed = None
                output = []
                with c.stream('POST', '/api/chat/stream', headers=a, json={'session_id':sid,'message':'BODY-PRESERVED'}) as r:
                    r.raise_for_status()
                    for line in r.iter_lines():
                        if not line.startswith('data:'):
                            continue
                        event = json.loads(line[5:])
                        assert event['session_id'] == sid
                        if event['type'] == 'delta':
                            first_delta = first_delta or time.monotonic()
                            output.append(event['text'])
                        if event['type'] == 'done':
                            completed = time.monotonic()
                assert 'BODY-PRESERVED' in ''.join(output)
                assert first_delta and completed and completed - first_delta >= .3, 'SSE was buffered'
                device = c.post('/api/devices',headers=a,json={'name':'temporary smoke device'}).json()
                wsurl = f'ws://127.0.0.1:{ingress}' + device['ws_path']
                with connect(wsurl,additional_headers={'Authorization':'Bearer '+device['device_token']},proxy=None) as ws:
                    assert json.loads(ws.recv())['type'] == 'hello'
                    ws.send(json.dumps({'type':'ping'}))
                    assert json.loads(ws.recv())['type'] == 'pong'
                try:
                    with connect(wsurl,additional_headers=b,proxy=None):
                        raise AssertionError('Account token accepted as device credential')
                except InvalidStatus as exc:
                    assert exc.response.status_code == 403
                with c.stream('GET','/api/workbench/export',headers=a,params={'marker':'MUST-NOT-LOG'}) as r:
                    r.raise_for_status()
                    count=0
                    for line in r.iter_lines():
                        assert json.loads(line)['account_id'] == users[0]['account_id']
                        count+=1
                    assert count > 0
                assert c.get('/api/workbench/export',headers=b).text.strip() == ''
                assert c.delete('/api/devices/'+device['device_id'],headers=a).status_code == 200
                assert c.post('/api/auth/logout',headers=a).status_code == 200
                assert c.get('/api/auth/me',headers=a).status_code == 401
                log = (root/'logs/access.log').read_text()
                for secret in ('MUST-NOT-LOG','BODY-PRESERVED',sid,device['device_token'],users[0]['access_token']):
                    assert secret not in log
                print('PASS: health/auth, method/body/Bearer forwarding, two-account isolation, unbuffered SSE, WebSocket device auth, streamed JSONL, logout, sanitized access log')
                print('Local mock test only; external SCNet TLS/WSS and Windows acceptance remain separate.')
        finally:
            for process in reversed(processes):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', nargs=2, metavar=('TEMP_ACCOUNTS', 'PORT'))
    args = parser.parse_args()
    if args.serve:
        serve(args.serve[0], int(args.serve[1]))
    else:
        check()
