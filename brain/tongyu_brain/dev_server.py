"""Loopback-only development Brain. Real HTTP/auth/DB/scheduler, deterministic fake model.
Never loads real credentials or contacts Qwen. The dev DB is isolated from production.
"""
import asyncio
import json
from pathlib import Path
import uvicorn
from .main import create_app
from .gateway import create_gateway
from .accounts import AccountRegistry

ROOT=Path(__file__).resolve().parent.parent / 'dev_data' / 'accounts'

class MockModel:
    model='OFFLINE MOCK (dev)'
    async def chat(self,messages,max_tokens=2048,enable_thinking=False):
        system=messages[0]['content']; user=messages[-1]['content']
        if 'orchestration planner' in system:
            roster=json.loads(system.split('Available agents: ',1)[1]); ids=[a['id'] for a in roster]
            if not ids:
                raise RuntimeError('No available employees')
            first='planner' if 'planner' in ids else ids[0]
            last='reviewer' if 'reviewer' in ids else ids[-1]
            answer=json.dumps({'steps':[{'id':'p','agent_id':first,'instruction':'draft plan','depends_on':[]},{'id':'r','agent_id':last,'instruction':'review plan','depends_on':['p']}],'final_step':'r'})
        else:
            answer='【本地开发模拟，非 Qwen 回答】\n'+user[:2000]
            if len(messages)>=4:
                answer+='\n上轮用户消息：'+messages[-3]['content'][:500]
        await asyncio.sleep(.05)
        return {'model':self.model,'answer':answer,'finish_reason':'stop','usage':{'prompt_tokens':0,'completion_tokens':0,'total_tokens':0}}
    async def stream_chat(self,messages,max_tokens=2048,enable_thinking=False):
        result=await self.chat(messages,max_tokens,enable_thinking)
        answer=result['answer']
        for start in range(0,len(answer),12):
            yield {'type':'delta','text':answer[start:start+12]}
            await asyncio.sleep(.015)
        yield {'type':'usage','usage':result['usage']}
        yield {'type':'done','finish_reason':'stop'}


def main():
    registry=AccountRegistry(ROOT); registry.init()
    print('Tongyu local development ONLY. No Qwen / SSH. http://127.0.0.1:18761',flush=True)
    print('Register directly in Desktop using your own username and password.',flush=True)
    uvicorn.run(create_gateway(create_app,ROOT,MockModel()),host='127.0.0.1',port=18761,workers=1,ws_max_size=1048576)

if __name__=='__main__': main()
