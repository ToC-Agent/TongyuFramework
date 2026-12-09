import asyncio
import logging
import tempfile
import unittest
from pathlib import Path

import httpx

from tongyu_brain.gateway import create_gateway, BoundedModel, SafeRequestLog
from tongyu_brain.main import create_app
from test_brain import FakeQwen


class GatewayLimitsTests(unittest.IsolatedAsyncioTestCase):
    def test_access_and_websocket_logs_hide_query_and_resource_ids(self):
        guard = SafeRequestLog()
        record = logging.LogRecord('uvicorn.access', logging.INFO, '', 1, '%s - "%s %s HTTP/%s" %d',
                                   ('1.2.3.4', 'GET', '/api/tasks/private-id?token=PRIVATE-CREDENTIAL', '1.1', 200), None)
        self.assertTrue(guard.filter(record))
        self.assertEqual(record.getMessage(), '[client] - "GET /api/* HTTP/1.1" 200')
        record = logging.LogRecord('uvicorn.error', logging.INFO, '', 1, '%s - "WebSocket %s" [accepted]',
                                   (('1.2.3.4',1234), '/ws/users/private-id/devices/device-id?token=PRIVATE-CREDENTIAL'), None)
        self.assertTrue(guard.filter(record))
        self.assertNotIn('PRIVATE-CREDENTIAL',record.getMessage())
        self.assertNotIn('private-id',record.getMessage())

    async def test_overflow_and_cancellation_release_account_capacity(self):
        entered, release = asyncio.Event(), asyncio.Event()
        class WaitingModel(FakeQwen):
            async def chat(self, *args, **kwargs):
                entered.set()
                await release.wait()
                return await super().chat(*args, **kwargs)
        with tempfile.TemporaryDirectory() as td:
            app=create_gateway(create_app,Path(td),WaitingModel())
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
                    body={'username':'alice','password':'test-only-password'}
                    (await c.post('/api/auth/register',json=body)).raise_for_status()
                    user=(await c.post('/api/auth/login',json=body)).json()
                    headers={'Authorization':'Bearer '+user['access_token']}
                    app.state.runtime.account_http_limit=1
                    task=asyncio.create_task(c.post('/api/chat',headers=headers,json={'message':'hello'}))
                    await asyncio.wait_for(entered.wait(),2)
                    try:
                        self.assertEqual((await c.get('/api/sessions',headers=headers)).status_code,429)
                    finally:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError): await task
                    self.assertEqual(app.state.runtime.http_active,{})
                    self.assertEqual((await c.get('/api/sessions',headers=headers)).status_code,200)

    async def test_model_queue_bounds_and_timeout_cleanup(self):
        model=BoundedModel(FakeQwen(),concurrency=1,max_pending=1,wait_seconds=.01)
        await model.slots.acquire()
        waiting=asyncio.create_task(model.chat([{'content':'hi'}]))
        await asyncio.sleep(0)
        with self.assertRaisesRegex(RuntimeError,'capacity'):
            await model.chat([])
        with self.assertRaises(TimeoutError): await waiting
        self.assertEqual(model.pending,0)
        model.slots.release()

    async def test_chunked_body_limit_and_slot_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            app=create_gateway(create_app,Path(td),FakeQwen())
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
                    async def chunks():
                        for _ in range(5): yield b'x' * 65536
                    result=await c.post('/api/auth/login',content=chunks())
                    self.assertEqual(result.status_code,413)
                    self.assertEqual(app.state.runtime.http_active,{})
