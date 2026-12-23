"""Qt-independent identity/state for one in-flight chat and history reads."""
class LiveChat:
    def __init__(self,sid,title,messages,wire,workspace_state=None):
        self.sid=sid;self.title=title;self.workspace_state=workspace_state
        self.messages=[dict(m) for m in messages]+[{'role':'user','content':wire},{'role':'assistant','content':''}]
        self.progress='';self.finished=False
    def append(self,text):
        if not self.finished:self.messages[-1]['content']+=text
    def finish(self,result=None,error=None):
        if self.finished:return
        self.finished=True;last=self.messages[-1]
        if result is not None:
            last['content']=result.get('answer',last['content']);last['finish_reason']=result.get('finish_reason') if result.get('history_saved') else None
        else:last['content']+='\n\n[生成连接中断或状态未确认，请刷新历史；不会自动重发。]'

class HistoryRead:
    def __init__(self):self.generation=0;self.target=None
    @property
    def pending(self):return self.target is not None
    def begin(self,kind,rid):
        self.generation+=1;self.target=(kind,rid);return self.generation
    def invalidate(self):self.generation+=1;self.target=None
    def matches(self,ticket,kind,rid):return self.generation==ticket and self.target==(kind,rid)
