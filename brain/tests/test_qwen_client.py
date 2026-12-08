import json
import unittest
from unittest.mock import patch
import httpx
from tongyu_brain.qwen_client import QwenClient


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_and_stream(self):
        original = httpx.AsyncClient
        usage = {'total_tokens':7}
        def handler(request):
            payload = json.loads(request.content)
            if payload['stream']:
                assert payload['stream_options']['include_usage']
                frames = [
                    {'choices':[{'delta':{'content':'A'}}]},
                    {'choices':[{'delta':{'content':'B'},'finish_reason':'stop'}]},
                    {'choices':[],'usage':usage}]
                text = ''.join('data: '+json.dumps(e)+'\n\n' for e in frames)+'data: [DONE]\n\n'
                return httpx.Response(200, text=text, headers={'content-type':'text/event-stream'})
            return httpx.Response(200,json={'model':'qwen4-max','choices':[{'message':{'content':'AB'},'finish_reason':'stop'}],'usage':usage})
        def factory(*a,**kw):
            return original(*a,transport=httpx.MockTransport(handler),**kw)
        with patch('tongyu_brain.qwen_client.httpx.AsyncClient',side_effect=factory):
            q=QwenClient(); q.url='https://mock.example/chat/completions'; q.model='qwen4-max'; q.headers={'Authorization':'Bearer test'}
            msg=[{'role':'user','content':'test'}]
            normal=await q.chat(msg)
            events=[e async for e in q.stream_chat(msg)]
            self.assertEqual(normal['answer'],'AB')
            self.assertEqual(normal['finish_reason'],'stop')
            self.assertEqual([e['type'] for e in events],['delta','delta','usage','done'])
            self.assertEqual(events[-2]['usage'],usage)

    async def test_missing_done(self):
        original=httpx.AsyncClient
        def factory(*a,**kw):
            return original(*a,transport=httpx.MockTransport(lambda r:httpx.Response(200,text='data: {"choices":[]}\n\n')),**kw)
        with patch('tongyu_brain.qwen_client.httpx.AsyncClient',side_effect=factory):
            q=QwenClient();q.url='https://mock.example/chat/completions';q.headers={'Authorization':'Bearer test'}
            with self.assertRaises(RuntimeError):
                _=[e async for e in q.stream_chat([{'role':'user','content':'test'}])]
