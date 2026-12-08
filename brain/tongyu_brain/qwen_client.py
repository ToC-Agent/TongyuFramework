import json
import httpx
from .config import QWEN_BASE_URL, QWEN_API_KEY, QWEN_MODEL, QWEN_TRUST_ENV


class QwenClient:
    def __init__(self):
        self.url = f'{QWEN_BASE_URL}/chat/completions'
        self.model = QWEN_MODEL
        self.headers = {'Authorization': f'Bearer {QWEN_API_KEY}'}

    def payload(self, messages, max_tokens, enable_thinking, stream):
        return dict(model=self.model, messages=messages, max_tokens=max_tokens,
                    enable_thinking=enable_thinking, stream=stream)

    async def chat(self, messages, max_tokens=2048, enable_thinking=False):
        async with httpx.AsyncClient(timeout=120, trust_env=QWEN_TRUST_ENV) as client:
            response = await client.post(self.url, headers=self.headers,
                json=self.payload(messages, max_tokens, enable_thinking, False))
            response.raise_for_status()
            data = response.json()
        choice = data['choices'][0]
        return dict(model=data.get('model', self.model), answer=choice['message'].get('content') or '',
                    finish_reason=choice.get('finish_reason'), usage=data.get('usage') or {})

    async def stream_chat(self, messages, max_tokens=2048, enable_thinking=False):
        payload = self.payload(messages, max_tokens, enable_thinking, True)
        payload['stream_options'] = {'include_usage': True}
        finish_reason = None
        async with httpx.AsyncClient(timeout=120, trust_env=QWEN_TRUST_ENV) as client:
            async with client.stream('POST', self.url, headers=self.headers, json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith('data:'):
                        continue
                    data = line[5:].strip()
                    if data == '[DONE]':
                        yield {'type': 'done', 'finish_reason': finish_reason}
                        return
                    chunk = json.loads(data)
                    if chunk.get('error'):
                        raise RuntimeError('Qwen stream error')
                    for choice in (chunk.get('choices') or [])[:1]:
                        finish_reason = choice.get('finish_reason') or finish_reason
                        text = (choice.get('delta') or {}).get('content')
                        if text:
                            yield {'type': 'delta', 'text': text}
                    if chunk.get('usage'):
                        yield {'type': 'usage', 'usage': chunk['usage']}
        raise RuntimeError('Qwen stream ended without [DONE]')
