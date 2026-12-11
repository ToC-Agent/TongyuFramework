import unittest
import httpx
from tongyu_desktop.api import BrainAPI, BrainError

class ModelErrors(unittest.TestCase):
    def test_model_errors(self):
        for code, expected in [(403,'TONGYU_MODEL_ADMIN_ACCOUNT_ID'),(409,'TONGYU_MODELS_FILE'),(422,'模型配置无效')]:
            api=BrainAPI('http://127.0.0.1:18760',transport=httpx.MockTransport(lambda r:httpx.Response(code,json={'detail':'denied'})))
            try:
                with self.assertRaisesRegex(BrainError,expected):api._request('GET','/api/admin/models600')
            finally:api.close()
    def test_expert_permission(self):
        api=BrainAPI('http://127.0.0.1:18760',transport=httpx.MockTransport(lambda r:httpx.Response(403)))
        try:
            with self.assertRaisesRegex(BrainError,'公共专家'):api._request('PUT','/api/agents/public-expert')
        finally:api.close()
