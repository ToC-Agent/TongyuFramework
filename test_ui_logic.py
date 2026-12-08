"""No-Qt behavioral regression tests for selected actual Window methods.
These are not native GUI/visual tests. No network or account access.
"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

SRC=Path(__file__).parent/'desktop'/'tongyu_desktop'/'app.py'
class BrainError(RuntimeError): pass
class ConnectionErrorSafe(RuntimeError): pass
class Workflow:
    def __init__(self,api):self.api=api
    def inspect(self,tid):return self.api.task(tid)

# Execute actual method bodies independent of unavailable Qt runtime.
source=ast.parse(SRC.read_text(encoding='utf-8'))
cls=next(n for n in source.body if isinstance(n,ast.ClassDef) and n.name=='Window')
names={'poll_task','on_result','render_task','choose_team','append_delta','send_message','new_session'}
methods=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in names]
for n in methods:n.decorator_list=[]
ns=dict(Workflow=Workflow, BrainError=BrainError, ConnectionErrorSafe=ConnectionErrorSafe, ACTIVE={'queued','planning','running'})
exec(compile(ast.fix_missing_locations(ast.Module(body=methods,type_ignores=[])),str(SRC),'exec'),ns)

def invoke(name,obj,*a,**kw):return ns[name](obj,*a,**kw)

class Tests(unittest.TestCase):
    def test_one_poll_no_whole_page_disable(self):
        calls=[]; api=SimpleNamespace(task=lambda tid:dict(task_id=tid,status='running'))
        w=SimpleNamespace(logged_in=True,task_active=True,busy=False,poll_inflight=False,task_id='id',_task_generation=3,client=SimpleNamespace(api=api),pool=SimpleNamespace(submit=lambda f:calls.append(f)),bus=SimpleNamespace(result=Mock()),set_busy=Mock())
        invoke('poll_task',w);invoke('poll_task',w)
        self.assertTrue(w.poll_inflight);self.assertEqual(len(calls),1);w.set_busy.assert_not_called()
        calls[0]();w.bus.result.emit.assert_called_once_with('task_poll',(3,'id',{'task_id':'id','status':'running'},None))
    def test_poll_does_not_repaint_stale_reply(self):
        w=SimpleNamespace(poll_inflight=True,logged_in=True,busy=False,_task_generation=4,task_id='new',render_task=Mock(),set_busy=Mock())
        invoke('on_result',w,'task_poll',(3,'old',{},None));self.assertFalse(w.poll_inflight);w.render_task.assert_not_called();w.set_busy.assert_not_called()
    def test_current_poll_and_failure(self):
        w=SimpleNamespace(poll_inflight=True,logged_in=True,busy=False,_task_generation=4,task_id='new',render_task=Mock(),set_busy=Mock(),task_timer=Mock(),statusBar=lambda:Mock(),task_active=True)
        task={'task_id':'new','status':'running'}
        invoke('on_result',w,'task_poll',(4,'new',task,None));w.render_task.assert_called_once_with(task,update_id=False);w.set_busy.assert_not_called()
        invoke('on_result',w,'task_poll',(4,'new',None,'timeout'));w.task_timer.stop.assert_called_once();self.assertTrue(w.task_active)
    def test_identical_state_no_redraw_and_stop_on_terminal(self):
        timer=Mock();timer.isActive.return_value=True
        field=Mock();field.text.return_value='id'
        w=SimpleNamespace(task_id='id',task_id_input=field,_last_task_text=None,_agent_names={'research':'科研专家'},task_output=Mock(),task_timer=timer)
        task={'task_id':'id','status':'running','steps':[{'id':'s1','agent_id':'research','status':'running'}]}
        invoke('render_task',w,task,False);invoke('render_task',w,task,False)
        self.assertEqual(w.task_output.render.call_count,1);field.setText.assert_not_called();timer.start.assert_not_called()
        invoke('render_task',w,{**task,'status':'succeeded','result':'# Done'},False);timer.stop.assert_called_once();self.assertFalse(w.task_active)
    def test_team_selection_no_silent_fallback(self):
        combo=Mock();combo.findData.return_value=-1
        w=SimpleNamespace(task_team=combo,clear_navigation=Mock(),work_pages=Mock(),task_tabs=Mock(),statusBar=lambda:Mock())
        invoke('choose_team',w,'research-team');combo.setCurrentIndex.assert_not_called()
        combo.findData.return_value=2;invoke('choose_team',w,'research-team');combo.setCurrentIndex.assert_called_once_with(2)
    def test_stream_delta_buffered(self):
        timer=Mock();timer.isActive.return_value=True
        w=SimpleNamespace(_messages=[{'role':'assistant','content':'a'}],render_timer=timer)
        invoke('append_delta',w,'b');self.assertEqual(w._messages[-1]['content'],'ab');timer.start.assert_not_called()
        timer.isActive.return_value=False;invoke('append_delta',w,'c');timer.start.assert_called_once()
    def test_lazy_session_and_title(self):
        w=SimpleNamespace(input=SimpleNamespace(toPlainText=lambda:'  Test title  '),session_id=None,logged_in=True,busy=False,new_session=Mock())
        invoke('send_message',w);self.assertEqual(w._pending_message,'Test title');w.new_session.assert_called_once()
        api=Mock();api.create_session.return_value='sid'; w.client=SimpleNamespace(api=api); w.submit=lambda name,fn,status:fn()
        invoke('new_session',w);api.create_session.assert_called_once_with('Test title')

if __name__=='__main__':unittest.main(verbosity=2)
