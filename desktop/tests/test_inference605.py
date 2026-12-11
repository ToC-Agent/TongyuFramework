import json
import unittest
import httpx
from tongyu_desktop.api import BrainAPI, BrainError
from test_client import SID, RID, response_events, event

class ThinkingClientTests(unittest.TestCase):
    def test_large_input_native_budget_and_mode(self):
        text='a'*25001;progress=[];parts=[]
        def handle(req):
            body=json.loads(req.content)
            self.assertEqual(body,{'session_id':SID,'message':text,'reasoning_effort':'high','enable_thinking':True})
            return response_events([event('start'),event('thinking_progress',stage='requested'),event('thinking_progress',stage='thinking'),event('delta',text='partial'),event('done',finish_reason='length',history_saved=True)])
        api=BrainAPI('http://127.0.0.1:18760',httpx.MockTransport(handle));self.addCleanup(api.close)
        result=api.stream(SID,text,parts.append,progress.append,effort='high')
        self.assertEqual(parts,['partial']);self.assertEqual(len(progress),2);self.assertFalse(result['complete']);self.assertTrue(result['history_saved']);self.assertEqual(result['finish_reason'],'length')
    def test_provider_error_is_not_misidentified(self):
        api=BrainAPI('http://127.0.0.1:18760',httpx.MockTransport(lambda req:response_events([event('start'),event('error',error_type='HTTPStatusError',provider_status=400)])));self.addCleanup(api.close)
        with self.assertRaisesRegex(BrainError,'HTTP 400'):api.stream(SID,'test',lambda x:None)
