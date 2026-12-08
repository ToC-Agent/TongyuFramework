"""D owns: employee-directed execution, team delegation, scheduling.
Reuses the original DAG runner. No second orchestration engine for team jobs.
"""
import asyncio
import time
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .db import uid
from .orchestrator import TaskRunner, describe_error, safe_error, StepFailure
from .runtime import compose_instruction


class Job(BaseModel):
    model_config=ConfigDict(extra='forbid')
    instruction: str=Field(min_length=1,max_length=20000)
    employee_id: str|None=Field(default=None,max_length=64)
    skill_id: str|None=Field(default=None,max_length=64)
    library_query: str|None=Field(default=None,max_length=200)
    team_id: str|None=Field(default=None,max_length=64)


class Schedule(Job):
    delay_seconds: int=Field(ge=1,le=30*86400)


class EmployeeRunner(TaskRunner):
    def submit_selected(self, instruction, employee_id=None, library_query=None, team_id=None):
        if employee_id and team_id:
            raise ValueError('Choose one expert or team')
        agents={a['id']:a for a in self.db.agents(enabled_only=True)}
        if employee_id is not None and employee_id not in agents:
            raise LookupError('Employee unavailable')
        if team_id:
            # Capture team and member definitions from one version, not separate reads.
            definition=self.db.catalog.read()
            team=next((t for t in definition.teams if t.id==team_id),None)
            if team is None: raise LookupError('Team unavailable')
            agents={a.id:{**a.model_dump(),'scope':'public','catalog_version':definition.version} for a in definition.agents if a.enabled and a.id in team.members}
        if employee_id is None and library_query is None:
            return self.submit(instruction,agents)
        if self.closing or len(self.jobs)>=self.max_active:
            raise RuntimeError('Task capacity reached')
        tid=self.db.create_task(instruction)
        job=asyncio.create_task(self.run_selected(tid,instruction,agents.get(employee_id),library_query,agents))
        self.jobs[tid]=job
        job.add_done_callback(lambda _:self.jobs.pop(tid,None))
        return tid

    async def run_selected(self,tid,instruction,employee,library_query,roster):
        try:
            context=''
            if library_query is not None:
                context=self.qwen.prepare_library_context(self.db,library_query,tid,employee['id'] if employee else None)
            if employee is None:
                await self.run(tid,instruction+context,roster)
                return
            aid=employee['id']
            self.db.save_plan(tid,{'steps':[{'id':'s1','agent_id':aid,'instruction':instruction,'depends_on':[]}],'final_step':'s1'})
            self.db.task_state(tid,'running')
            self.db.step_state(tid,'s1',aid,'running')
            self.db.record('agent.roster','ok',task_id=tid,details={'agents':[{'id':aid,'scope':employee.get('scope','private'),'catalog_version':employee.get('catalog_version')}]})
            result=await self.qwen.execute_worker(self.model_call,tid,employee,instruction+context,'s1')
            self.db.step_state(tid,'s1',aid,'succeeded',result=result)
            self.db.task_state(tid,'succeeded',result=result)
        except asyncio.CancelledError:
            self.db.task_state(tid,'interrupted' if self.closing else 'cancelled')
            raise
        except Exception as exc:
            details=StepFailure('s1',employee['id'],exc).details if employee else safe_error(exc)
            if employee and self.db.task(tid)['steps']:
                self.db.step_state(tid,'s1',employee['id'],'failed',error=describe_error(details),details=details)
            self.db.record('task.failure_details','failed',task_id=tid,details={'causes':[details]})
            self.db.task_state(tid,'failed',error=describe_error(details))


def init_schedules(db):
    with db.connect() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS schedules(id TEXT PRIMARY KEY,instruction TEXT NOT NULL,employee_id TEXT,skill_id TEXT,library_query TEXT,due_at REAL NOT NULL,status TEXT NOT NULL,task_id TEXT,error TEXT)''')
        if 'team_id' not in {row[1] for row in c.execute('PRAGMA table_info(schedules)')}:
            c.execute('ALTER TABLE schedules ADD COLUMN team_id TEXT')
        c.execute("UPDATE schedules SET status='interrupted',error='Dispatch interrupted; inspect tasks before retry' WHERE status='dispatching'")


def enqueue(runner, job):
    instruction=compose_instruction(job.instruction,job.skill_id)
    try:
        tid=runner.submit_selected(instruction,job.employee_id,job.library_query,job.team_id)
        runner.db.record('task.request','ok',task_id=tid,details={'instruction':job.instruction,'employee_id':job.employee_id,'team_id':job.team_id,'skill_id':job.skill_id,'library_query':job.library_query})
        return tid
    except ValueError:
        raise HTTPException(422,'Choose one expert or team') from None
    except LookupError:
        raise HTTPException(404,'Employee unavailable') from None
    except RuntimeError:
        raise HTTPException(429,'Task capacity reached') from None


async def schedule_loop(db,runner):
    # Single worker; claim first so a crash does not silently resubmit model calls.
    while True:
        with db.connect() as c:
            due=[dict(r) for r in c.execute("SELECT * FROM schedules WHERE status='scheduled' AND due_at<=? ORDER BY due_at LIMIT 4",(time.time(),))]
        for row in due:
            with db.connect() as c:
                if c.execute("UPDATE schedules SET status='dispatching' WHERE id=? AND status='scheduled'",(row['id'],)).rowcount!=1:
                    continue
            try:
                job=Job(**{k:row[k] for k in ('instruction','employee_id','skill_id','library_query','team_id')})
                tid=enqueue(runner,job)
                with db.connect() as c:
                    c.execute("UPDATE schedules SET status='submitted',task_id=? WHERE id=?",(tid,row['id']))
                    db.record('schedule.submitted','ok',task_id=tid,details={'schedule_id':row['id']},conn=c)
            except Exception as exc:
                with db.connect() as c:
                    c.execute("UPDATE schedules SET status='failed',error=? WHERE id=?",(type(exc).__name__,row['id']))
        await asyncio.sleep(1)


def install_employees(app,db,runner,auth):
    @app.post('/api/workbench/jobs', dependencies=auth,status_code=202)
    async def job(request:Job):
        return {'task_id':enqueue(runner,request),'status':'queued'}

    @app.get('/api/workbench/schedules',dependencies=auth)
    async def schedules():
        with db.connect() as c:
            return {'items':[dict(r) for r in c.execute('SELECT * FROM schedules ORDER BY due_at DESC LIMIT 200')]}

    @app.post('/api/workbench/schedules',dependencies=auth,status_code=201)
    async def schedule(request:Schedule):
        compose_instruction(request.instruction,request.skill_id)
        if request.employee_id is not None and request.employee_id not in {a['id'] for a in db.agents(enabled_only=True)}:
            raise HTTPException(404,'Employee unavailable')
        if request.team_id and (request.employee_id or request.team_id not in {t['id'] for t in db.catalog.teams()}):
            raise HTTPException(422,'Invalid expert team selection')
        sid=uid()
        with db.connect() as c:
            c.execute('INSERT INTO schedules(id,instruction,employee_id,skill_id,library_query,due_at,status,team_id) VALUES(?,?,?,?,?,?,?,?)',(sid,request.instruction,request.employee_id,request.skill_id,request.library_query,time.time()+request.delay_seconds,'scheduled',request.team_id))
            db.record('schedule.created','ok',details={'schedule_id':sid},conn=c)
        return {'id':sid,'status':'scheduled'}

    @app.delete('/api/workbench/schedules/{schedule_id}',dependencies=auth)
    async def cancel_schedule(schedule_id:str):
        with db.connect() as c:
            if c.execute("UPDATE schedules SET status='cancelled' WHERE id=? AND status='scheduled'",(schedule_id,)).rowcount!=1:
                raise HTTPException(409,'Schedule not pending')
        return {'status':'cancelled'}
