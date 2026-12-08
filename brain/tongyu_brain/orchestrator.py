import asyncio
import json
import logging
import time
import httpx
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field

from .config import MAX_PLAN_STEPS

logger = logging.getLogger('uvicorn.error')
Identifier = Annotated[str, Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')]


class Step(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: Identifier
    agent_id: Identifier
    instruction: str = Field(min_length=1, max_length=4000)
    depends_on: list[Identifier] = Field(default_factory=list, max_length=MAX_PLAN_STEPS)


class Plan(BaseModel):
    model_config = ConfigDict(extra='forbid')
    steps: list[Step] = Field(min_length=1, max_length=MAX_PLAN_STEPS)
    final_step: Identifier


def parse_plan(text, agents):
    text = text.strip()
    if text.startswith('```'):
        lines = text.splitlines()
        if lines[-1].strip() != '```':
            raise ValueError('Incomplete plan fence')
        text = '\n'.join(lines[1:-1])
    plan = Plan.model_validate_json(text)
    by_id = {s.id: s for s in plan.steps}
    if len(by_id) != len(plan.steps) or plan.final_step not in by_id:
        raise ValueError('Invalid step IDs')
    for s in plan.steps:
        if s.agent_id not in agents or len(set(s.depends_on)) != len(s.depends_on) or any(d not in by_id for d in s.depends_on):
            raise ValueError('Invalid agent or dependency')
    visited, visiting = set(), set()

    def visit(step_id):
        if step_id in visiting:
            raise ValueError('Cyclic plan')
        if step_id in visited:
            return
        visiting.add(step_id)
        for dep in by_id[step_id].depends_on:
            visit(dep)
        visiting.remove(step_id)
        visited.add(step_id)

    visit(plan.final_step)
    if visited != set(by_id):
        raise ValueError('Every step must contribute to final_step')
    return plan


class IncompleteModelResult(RuntimeError):
    def __init__(self, reason):
        self.reason = reason if reason in ('stop', 'length', 'content_filter', 'tool_calls') else 'unknown'
        super().__init__('Incomplete model result')


def safe_error(exc):
    """Do not persist provider response bodies, prompts, URLs or credentials."""
    if isinstance(exc, StepFailure):
        return exc.details
    result = {'error_type': type(exc).__name__}
    if isinstance(exc, httpx.HTTPStatusError):
        result['http_status'] = exc.response.status_code
    if isinstance(exc, IncompleteModelResult):
        result['finish_reason'] = exc.reason
    return result


class StepFailure(RuntimeError):
    def __init__(self, step_id, agent_id, cause):
        self.details = {**safe_error(cause), 'step_id': step_id, 'agent_id': agent_id}
        super().__init__('Worker step failed')


def leaf_errors(exc):
    if isinstance(exc, BaseExceptionGroup):
        return [item for child in exc.exceptions for item in leaf_errors(child)]
    return [safe_error(exc)]


def describe_error(details):
    text = details['error_type']
    if details.get('http_status') is not None:
        text += ' HTTP ' + str(details['http_status'])
    if details.get('finish_reason'):
        text += ' finish_reason=' + details['finish_reason']
    if details.get('step_id'):
        text += ' step=' + details['step_id'] + ' agent=' + details['agent_id']
    return text


class TaskRunner:
    def __init__(self, db, qwen, max_active=4):
        self.db = db
        self.qwen = qwen
        self.jobs = {}
        self.max_active = max_active
        self.closing = False

    def submit(self, instruction, roster=None):
        if self.closing or len(self.jobs) >= self.max_active:
            raise RuntimeError('Task capacity reached')
        tid = self.db.create_task(instruction)
        job = asyncio.create_task(self.run(tid, instruction, roster), name=f'tongyu-{tid}')
        self.jobs[tid] = job
        job.add_done_callback(lambda _: self.jobs.pop(tid, None))
        return tid

    async def cancel(self, tid):
        job = self.jobs.get(tid)
        if job is None or job.done():
            return False
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        # Also handles a job cancelled before it entered run().
        if self.db.task(tid)['status'] in ('queued', 'planning', 'running'):
            self.db.task_state(tid, 'cancelled')
        return True

    async def shutdown(self):
        self.closing = True
        jobs = list(self.jobs.items())
        for _, job in jobs:
            job.cancel()
        await asyncio.gather(*(job for _, job in jobs), return_exceptions=True)
        for tid, _ in jobs:
            if self.db.task(tid)['status'] in ('queued', 'planning', 'running'):
                self.db.task_state(tid, 'interrupted')

    async def model_call(self, tid, agent_id, messages, step_id=None):
        # One bounded retry for explicit throttling/transient gateway failures,
        # connection establishment failure, or a known length truncation.
        # Do not retry ambiguous read timeouts or permanent 4xx errors.
        max_tokens = 4096
        for attempt in (1, 2):
            start = time.perf_counter()
            details = {'step_id': step_id, 'attempt': attempt, 'max_tokens': max_tokens}
            try:
                result = await self.qwen.chat(messages, max_tokens=max_tokens)
                details.update(model=result['model'], usage=result['usage'],
                               finish_reason=result['finish_reason'], latency_ms=round((time.perf_counter()-start)*1000))
                if result['finish_reason'] != 'stop' or not result['answer'].strip():
                    raise IncompleteModelResult(result['finish_reason'])
                self.db.record('model.call', 'ok', task_id=tid, agent_id=agent_id, details=details)
                return result['answer']
            except asyncio.CancelledError:
                self.db.record('model.cancelled', 'cancelled', task_id=tid, agent_id=agent_id, details=details)
                raise
            except Exception as exc:
                details.update(safe_error(exc))
                self.db.record('model.failed', 'failed', task_id=tid, agent_id=agent_id, details=details)
                retryable = (
                    isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (429, 502, 503, 504)
                    or isinstance(exc, httpx.ConnectError)
                    or isinstance(exc, IncompleteModelResult) and exc.reason == 'length'
                )
                if attempt == 2 or not retryable:
                    raise
                if isinstance(exc, IncompleteModelResult):
                    max_tokens = 8192
                self.db.record('model.retry', 'scheduled', task_id=tid, agent_id=agent_id, details=details)
                await asyncio.sleep(2)

    async def run(self, tid, instruction, roster=None):
        try:
            self.db.task_state(tid, 'planning')
            agents = roster if roster is not None else {a['id']: a for a in self.db.agents(enabled_only=True)}
            self.db.record('agent.roster','ok',task_id=tid,details={'agents':[{'id':a['id'],'scope':a.get('scope','private'),'catalog_version':a.get('catalog_version')} for a in agents.values()]})
            roster = [{'id': a['id'], 'name': a['name'], 'role': a['prompt'][:1000]} for a in agents.values()]
            planning_messages = [
                {'role': 'system', 'content': (
                    'You are the Tongyu orchestration planner. Return ONLY valid JSON, no explanations. '
                    'Schema: {"steps":[{"id":"s1","agent_id":"general","instruction":"...","depends_on":[]}],"final_step":"s1"}. '
                    'Use one to six steps and only listed agent IDs. Dependencies must be acyclic. Every step must be an ancestor of final_step or final_step itself. '
                    'Independent steps may run concurrently. The final step must integrate earlier results when needed. '
                    'Agents are cloud text workers only: no browsing, local files, tool execution, or claimed external actions. '
                    'Answer the user in their language and do not pretend unavailable actions were done. '
                    'Available agents: ' + json.dumps(roster, ensure_ascii=False))},
                {'role': 'user', 'content': instruction}
            ]
            raw = await self.model_call(tid, 'orchestrator', planning_messages)
            plan = parse_plan(raw, agents)
            self.db.save_plan(tid, plan.model_dump())
            self.db.task_state(tid, 'running')
            pending = {s.id: s for s in plan.steps}
            outputs = {}

            async def run_step(step):
                aid = step.agent_id
                self.db.step_state(tid, step.id, aid, 'running')
                try:
                    output = await self.qwen.execute_worker(self.model_call,tid,agents[aid],step.instruction,step.id,
                        {'original_task':instruction,'assigned_step':step.instruction,'dependency_outputs':{dep:outputs[dep] for dep in step.depends_on}})
                    self.db.step_state(tid, step.id, aid, 'succeeded', result=output)
                    return output
                except asyncio.CancelledError:
                    self.db.step_state(tid, step.id, aid, 'interrupted' if self.closing else 'cancelled')
                    raise
                except Exception as exc:
                    failure = StepFailure(step.id, aid, exc)
                    self.db.step_state(tid, step.id, aid, 'failed', error=describe_error(failure.details), details=failure.details)
                    raise failure from None

            while pending:
                ready = [s for s in pending.values() if all(d in outputs for d in s.depends_on)]
                if not ready:
                    raise RuntimeError('No ready steps')
                # A small bounded wave; TaskGroup cancels siblings if one fails.
                batch = ready[:3]
                async with asyncio.TaskGroup() as group:
                    futures = {s.id: group.create_task(run_step(s)) for s in batch}
                for sid, future in futures.items():
                    outputs[sid] = future.result()
                    del pending[sid]
            self.db.task_state(tid, 'succeeded', result=outputs[plan.final_step])
        except asyncio.CancelledError:
            self.db.task_state(tid, 'interrupted' if self.closing else 'cancelled')
            raise
        except Exception as exc:
            causes = leaf_errors(exc)
            summary = '; '.join(describe_error(cause) for cause in causes)[:1000]
            logger.warning('task_id=%s cause=%s', tid, summary)
            self.db.record('task.failure_details', 'failed', task_id=tid, details={'causes': causes})
            self.db.task_state(tid, 'failed', error=summary)
