"""Recent history, routing, and tool monitor regressions, no Qt dependency.
Exercise the actual window methods using minimal widget doubles; no live OAuth.
"""
import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import httpx
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.history_state import RecentHistory, title_for
from tongyu_desktop.workspace import WorkspaceStore
from tongyu_desktop.workflow import ACTIVE, TERMINAL, Workflow

S='a'*32;T='b'*32;O='c'*32

def methods(filename,classname,names,ns=None):
    path=Path(__file__).resolve().parents[1]/'tongyu_desktop'/filename
    tree=ast.parse(path.read_text(encoding='utf-8'))
    cls=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name==classname)
    nodes=[x for x in cls.body if isinstance(x,ast.FunctionDef) and x.name in names]
    for node in nodes:node.decorator_list=[]
    scope=dict(ns or {});exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),scope)
    return scope

class HistoryTests(unittest.TestCase):
    def test_merge_recent_with_active_task_and_old_title(self):
        h=RecentHistory();h.set_sessions([{'id':S,'title':'chat','updated_at':'2026-12-11T01:00:00'}])
        h.set_tasks([{'id':T,'title':'report','source':'feishu','status':'running','updated_at':'2026-12-11T00:00:00'},{'id':O,'title':'older','status':'failed','updated_at':'2026-12-10T23:00:00'}])
        self.assertEqual([r['id'] for r in h.rows()],[T,S,O]);self.assertEqual(h.rows()[0]['source'],'feishu')
        h.upsert_task({'task_id':T,'status':'succeeded','instruction':'report','updated_at':'2026-12-11T02:00:00'})
        h.set_tasks([{'id':T,'title':'report','status':'running','updated_at':'2026-12-11T00:00:00'}])
        self.assertEqual(h.tasks[T]['status'],'succeeded');self.assertEqual(h.tasks[T]['source'],'feishu')
    def test_client_clock_cannot_hide_real_terminal_state(self):
        h=RecentHistory();h.upsert_task({'id':T,'status':'queued'},title='new task')
        h.tasks[T]['updated_at']='2099-12-31T23:59:59'
        h.upsert_task({'task_id':T,'status':'succeeded','updated_at':'2026-12-11T02:00:00'})
        self.assertEqual(h.tasks[T]['status'],'succeeded')
    def test_title_does_not_include_context(self):
        self.assertEqual(title_for('real request\n\n[Tongyu local workspace]\nsecret'), 'real request')
        self.assertEqual(title_for('request\n\n[Selected skill]\ninternal'),'request')
    def test_typed_delete_and_account_reset(self):
        h=RecentHistory();h.set_sessions([{'id':S,'title':'same'}]);h.upsert_task({'id':S,'status':'failed'},title='task')
        h.remove('session',S);self.assertIn(S,h.tasks);self.assertNotIn(S,h.sessions)
        h.clear();self.assertFalse(h.rows())
    def test_local_group_unbind_preserves_disk_and_other_records(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'project';root.mkdir();(root/'keep.txt').write_text('keep')
            store=WorkspaceStore(O,'https://example.test',base=Path(td)/'config')
            g=store.add(root);store.bind(g['id'],'session',S,'chat');store.bind(g['id'],'task',T,'task')
            store.unbind('session',S);again=WorkspaceStore(O,'https://example.test',base=Path(td)/'config')
            self.assertEqual([r['id'] for r in again.history],[T]);self.assertEqual((root/'keep.txt').read_text(),'keep');self.assertEqual(len(again.groups),1)
    def test_delete_exact_auth_and_ack(self):
        calls=[]
        def respond(r):
            calls.append(r);kind='session' if '/sessions/' in r.url.path else 'task';rid=r.url.path.split('/')[-1]
            return httpx.Response(200,json={'deleted':True,kind+'_id':rid})
        api=BrainAPI('https://test.example',httpx.MockTransport(respond));self.addCleanup(api.close);api.token='test-token'
        self.assertTrue(api.delete_history('session',S)['deleted']);self.assertTrue(api.delete_history('task',T)['deleted'])
        self.assertEqual([(r.method,r.url.path) for r in calls],[('DELETE','/api/sessions/'+S),('DELETE','/api/tasks/'+T)])
        self.assertTrue(all(r.headers['Authorization']=='Bearer test-token' for r in calls))
        with self.assertRaises(BrainError):api.delete_history('session','../bad')
        with self.assertRaises(BrainError):api.delete_history('other',S)
        self.assertEqual(len(calls),2)
    def test_delete_failure_and_unconfirmed_not_success(self):
        for response in (httpx.Response(409,json={'detail':'active'}),httpx.Response(404,json={}),httpx.Response(200,json={'deleted':True,'task_id':O})):
            api=BrainAPI('https://test.example',httpx.MockTransport(lambda _:response));self.addCleanup(api.close)
            with self.assertRaises(BrainError):api.delete_history('task',T)

class WindowTests(unittest.TestCase):
    def setUp(self):
        self.ns=methods('app.py','Window',{'on_result','remember_task','query_task','poll_task','open_history','select_composer_connector','connector_action'}, {'ACTIVE':ACTIVE,'TERMINAL':TERMINAL,'Workflow':Workflow,'BrainError':BrainError,'ConnectionErrorSafe':RuntimeError})
        w=SimpleNamespace(logged_in=True,busy=True,poll_inflight=True,_leaving=False,_monitor_id=T,_task_generation=3,task_active=True,task_id=O,
            recent_state=RecentHistory(),task_timer=Mock(),workspace=Mock(),project_tools=Mock(),render_task=Mock(),repaint_recent=Mock(),statusBar=Mock(),set_busy=Mock())
        w.recent_state.upsert_task({'id':T,'status':'running'},source='feishu',title='search');w.remember_task=lambda task:self.ns['remember_task'](w,task)
        self.w=w
    def test_background_completion_while_other_chat_busy(self):
        w=self.w;task={'task_id':T,'status':'succeeded','result':'real fixture'}
        self.ns['on_result'](w,'task_poll',(3,T,task,None))
        self.assertFalse(w.task_active);self.assertFalse(w.poll_inflight);self.assertIsNone(w._monitor_id)
        self.assertEqual(w.recent_state.tasks[T]['status'],'succeeded')
        w.project_tools.task_update.assert_called_once_with(task,visible=False);w.render_task.assert_not_called();w.set_busy.assert_not_called()
    def test_background_poll_does_not_use_foreground_busy_gate(self):
        w=self.w;w.poll_inflight=False;w.client=SimpleNamespace(api=Mock());w.poll_pool=Mock();w.bus=Mock()
        run=w.project_tools.run;run.tid=T;run.tick.return_value={'task_id':T,'status':'running'}
        self.ns['poll_task'](w);self.assertTrue(w.poll_inflight)
        w.poll_pool.submit.call_args.args[0]();run.tick.assert_called_once();self.assertEqual(w.bus.result.emit.call_args.args[0],'task_poll')
    def test_reopen_active_uses_same_task_and_lease(self):
        w=self.w;w.busy=False;w.task_id_input=Mock();w.task_id_input.text.return_value=T;w._monitor_snapshot={'task_id':T,'status':'running'};w.poll_task=Mock();w.submit=Mock()
        self.ns['query_task'](w);self.assertEqual(w.task_id,T);w.render_task.assert_called_once_with(w._monitor_snapshot);w.submit.assert_not_called();w.task_timer.start.assert_called_once();self.assertEqual(w._task_generation,3)
    def test_stale_poll_not_rendered(self):
        w=self.w;self.ns['on_result'](w,'task_poll',(2,T,{'task_id':T,'status':'succeeded'},None))
        self.assertTrue(w.task_active);self.assertEqual(w.recent_state.tasks[T]['status'],'running');w.render_task.assert_not_called()
    def test_connector_menu_dispatches_to_attach(self):
        w=self.w;w.busy=False;w._composer_connectors={'feishu.cli':{'id':'feishu.cli','status':'available'}}
        self.ns['select_composer_connector'](w,{'id':'feishu.cli'});w.project_tools.connect_feishu.assert_called_once_with(use_in_task=True)
    def test_verified_connector_can_attach_while_polling(self):
        w=self.w;w.busy=False;ui=SimpleNamespace(owner=w,auth_status=None,bound_feishu={'id':'test','name':'test'},attach_feishu=Mock(),active=lambda:True)
        fn=methods('project_ui.py','ProjectUI',{'connect_feishu'})['connect_feishu'];fn(ui,True);ui.attach_feishu.assert_called_once()
    def test_popup_deferred_selection_once(self):
        owner=Mock();ui=SimpleNamespace(picked=False,owner=owner,close=Mock());timer=Mock();qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=1));item=Mock();row={'enabled':True,'key':'connector','payload':{'id':'feishu.cli'}};item.data.return_value=row
        fn=methods('app.py','ComposerPopup',{'pick_item'},{'Qt':qt,'QTimer':timer})['pick_item'];fn(ui,item);fn(ui,item)
        ui.close.assert_called_once();timer.singleShot.assert_called_once();owner.apply_composer_choice.assert_not_called();timer.singleShot.call_args.args[1]();owner.apply_composer_choice.assert_called_once_with(row)
    def test_attachment_removal_does_not_stop_run(self):
        ui=SimpleNamespace(feishu={'id':'test'},run=object(),update_attachment=Mock(),update_connector_card=Mock())
        original=ui.run;methods('project_ui.py','ProjectUI',{'clear_connector'})['clear_connector'](ui);self.assertIsNone(ui.feishu);self.assertIs(ui.run,original)
