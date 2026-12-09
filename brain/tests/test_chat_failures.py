"""Failed/cancelled streams keep partial output without saving a completed turn."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest


class FailureOutputTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, mode):
        from tongyu_brain.main import create_app, ChatRequest
        class Model:
            model = 'TEST ONLY'
            async def chat(self, *args):
                raise RuntimeError('PRIVATE_PROVIDER_DIAGNOSTIC')
            async def stream_chat(self, *args):
                yield {'type':'delta', 'text':'partial answer'}
                if mode == 'failed':
                    raise RuntimeError('PRIVATE_PROVIDER_DIAGNOSTIC')
                if mode == 'cancelled':
                    await asyncio.Event().wait()
        with tempfile.TemporaryDirectory() as td:
            app = create_app(Path(td)/'test.sqlite3', Model(), 'test-internal-only')
            async with app.router.lifespan_context(app):
                db = app.state.db
                sid = db.create_session()
                path = '/api/chat' if mode == 'ordinary' else '/api/chat/stream'
                endpoint = next(r.endpoint for r in app.routes if r.path == path)
                if mode == 'ordinary':
                    from fastapi import HTTPException
                    with self.assertRaises(HTTPException):
                        await endpoint(ChatRequest(session_id=sid,message='test'))
                else:
                    response = await endpoint(ChatRequest(session_id=sid,message='test'))
                    stream = response.body_iterator
                    start = json.loads((await anext(stream))[5:])
                    self.assertEqual(start['type'], 'start')
                    self.assertIn('partial answer', await anext(stream))
                    if mode == 'cancelled':
                        await stream.aclose()
                    else:
                        remaining = [item async for item in stream]
                        self.assertTrue(any('error' in item for item in remaining))
                with db.connect() as c:
                    rows = [dict(r) for r in c.execute('SELECT * FROM interaction_outputs')]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['answer'], '' if mode == 'ordinary' else 'partial answer')
                self.assertEqual(rows[0]['finish_reason'], 'cancelled' if mode == 'cancelled' else 'failed')
                self.assertNotIn('PRIVATE_PROVIDER_DIAGNOSTIC',json.dumps(rows))
                self.assertEqual(db.session_detail(sid)['turns'], 0)

    async def test_failed_partial(self):
        await self.exercise('failed')

    async def test_cancelled_partial(self):
        await self.exercise('cancelled')

    async def test_missing_done_partial(self):
        await self.exercise('missing_done')

    async def test_ordinary_failure(self):
        await self.exercise('ordinary')


if __name__ == '__main__':
    unittest.main()
