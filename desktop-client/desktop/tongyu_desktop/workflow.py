"""Owner D: cloud task lifecycle. No local filesystem or GUI access."""
import time
from .api import BrainError

ACTIVE = frozenset({'queued', 'planning', 'running'})
TERMINAL = frozenset({'succeeded', 'failed', 'cancelled', 'interrupted', 'incomplete'})
SUSPENDED = frozenset({'awaiting_input','paused'})


class Workflow:
    def __init__(self, api):
        self.api = api

    def submit(self, instruction):
        # Do not resubmit after timeouts. The server may already have created it.
        return self.api.create_task(instruction.strip())

    def inspect(self, task_id):
        task = self.api.task(task_id)
        if task['status'] not in ACTIVE | TERMINAL | SUSPENDED:
            raise BrainError('未知任务状态，请检查云端版本。')
        return task

    def recent(self):
        return self.api.tasks()

    def cancel(self, task_id):
        return self.api.cancel_task(task_id)

    def wait(self, task_id, on_update=lambda _: None, timeout=180, interval=2):
        """CLI/tests only. GUI uses timer polling instead of holding its worker."""
        deadline = time.monotonic() + timeout
        while True:
            task = self.inspect(task_id)
            on_update(task)
            if task['status'] in TERMINAL | SUSPENDED:
                return task
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BrainError(f'查询超时，任务未自动取消：{task_id}')
            time.sleep(min(interval, remaining))
