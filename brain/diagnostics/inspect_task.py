"""Read an old or new task DB, without calling Qwen or printing prompt/output bodies."""
import argparse
import json
import sqlite3
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    p.add_argument('database', type=Path)
    p.add_argument('task_id')
    args = p.parse_args()
    source = args.database.resolve()
    if not source.is_file():
        raise SystemExit('Database not found: ' + str(source))
    conn = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        task = conn.execute('SELECT id,status,error,created_at,updated_at FROM tasks WHERE id=?', (args.task_id,)).fetchone()
        if task is None:
            raise SystemExit('Task not found')
        print('TASK:', json.dumps(dict(task), ensure_ascii=False))
        for step in conn.execute('SELECT id,agent_id,status,error FROM steps WHERE task_id=? ORDER BY rowid', (args.task_id,)):
            print('STEP:', json.dumps(dict(step), ensure_ascii=False))
        for event in conn.execute('SELECT timestamp,kind,status,agent_id,details FROM traces WHERE task_id=? ORDER BY id', (args.task_id,)):
            event = dict(event)
            detail = json.loads(event['details'])
            event['details'] = {k: v for k,v in detail.items() if k in ('step_id','error_type','http_status','finish_reason','attempt','latency_ms','usage','max_tokens','causes','steps')}
            print('TRACE:', json.dumps(event, ensure_ascii=False))
    finally:
        conn.close()


if __name__ == '__main__':
    main()
