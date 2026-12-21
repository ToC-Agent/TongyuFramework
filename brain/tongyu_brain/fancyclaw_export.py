"""Convert account exports (v1/v2) to the seven FancyClaw dataset contracts.

This reads an existing export, never calls a model, and never modifies Brain.
Task request/result pairs are identified as task-level reconstructions in lineage;
they are not represented as complete provider prompts or internal reasoning.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from .redaction import redact


POLICY = 'tongyu-export-v1'
SCHEMA_FILE = Path(__file__).with_name('fancyclaw_schema.json')
KEYS = {'ds_train_samples_v1': 'sample_id', 'ds_test_samples_v1': 'sample_id',
        'ds_eval_cases_v1': 'eval_unit_id', 'ds_judge_scores_v1': 'score_id',
        'ds_feedback_cases_v1': 'case_id', 'ds_run_metrics_v1': 'batch_id'}


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def timestamp(value):
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.utcoffset() is None:
        raise ValueError('Source timestamps must include a timezone')
    return dt.astimezone(timezone.utc)


def assigned_day(value):
    dt = timestamp(value)
    return (dt + timedelta(hours=8)).date().isoformat() if dt else None


def normalize(records):
    result = []
    for original in records:
        if original.get('schema_version') not in (1, 2):
            raise ValueError('Expected a Tongyu export with schema_version 1 or 2')
        row = redact(original)
        if not row.get('account_id') or not isinstance(row.get('data'), dict):
            raise ValueError('Export record is missing account_id or data')
        for key in ('details', 'plan', 'deps', 'employee_version'):
            value = row['data'].get(key)
            if isinstance(value, str):
                try:
                    row['data'][key] = json.loads(value)
                except ValueError:
                    pass
        result.append(row)
    if len({row['account_id'] for row in result}) > 1:
        raise ValueError('Convert one account at a time; mixed accounts are rejected')
    return result


def convert(records, snapshot_id, schemas=None):
    schemas = schemas or json.loads(SCHEMA_FILE.read_text())['tables']
    rows = normalize(records)
    if not rows:
        raise ValueError('The account export is empty')
    account = rows[0]['account_id']
    grouped = defaultdict(list)
    for row in rows:
        grouped[row['record_type']].append(row['data'])
    traces = grouped['trace'] + grouped['event']
    for trace in traces:
        trace.setdefault('timestamp', trace.get('created_at'))
    times = [timestamp(d.get('timestamp') or d.get('created_at'))
             for row in rows for d in [row['data']]
             if d.get('timestamp') or d.get('created_at')]
    times.extend(timestamp(d['invocation']['finished_at']) for d in grouped['agent_invocation'])
    if not times:
        raise ValueError('No trustworthy source timestamp is available')
    as_of = max(times).isoformat(timespec='milliseconds')
    tasks = {d.get('task_id') or d.get('id'): d for d in grouped['task']}
    outputs = {d['request_id']: d for d in grouped['interaction_output']}
    by_request, by_task = defaultdict(list), defaultdict(list)
    for tr in traces:
        if tr.get('request_id'):
            by_request[tr['request_id']].append(tr)
        if tr.get('task_id'):
            by_task[tr['task_id']].append(tr)
    negative = defaultdict(set)
    feedbacks = list(grouped['feedback'])
    feedbacks += [{**tr, **(tr.get('details') or {})} for tr in traces
                  if tr.get('kind') == 'user.feedback']
    turns = {d['request_id']: d for d in grouped['interaction_turn']}
    for fb in feedbacks:
        sid = fb.get('session_id') or turns.get(fb.get('request_id'), {}).get('session_id')
        if fb.get('rating') == -1 and sid:
            negative[sid].add('thumbs_down')

    tables = {table: [] for table in schemas}
    assignments, exclusions = {}, Counter()

    def complete(table, values):
        unknown = set(values) - {c['name'] for c in schemas[table]}
        if unknown:
            raise ValueError('Unrecognized dataset fields: ' + str(sorted(unknown)))
        return {column['name']: values.get(column['name']) for column in schemas[table]}

    def trace_ref(tr):
        return 'tongyu:' + account + ':trace:' + str(tr['id'])

    def is_eval(events):
        # Exclude the entire account resource when it has explicit evaluation provenance.
        return any((tr.get('details') or {}).get('eval_task_id') or
                   (tr.get('details') or {}).get('evalTaskId') or
                   (tr.get('details') or {}).get('rubric') or
                   (tr.get('details') or {}).get('line') in ('eval', 'redteam') or
                   (tr.get('kind') or '').startswith('eval.') for tr in events)

    def add_sample(group_key, session_id, trace_id, event_id, messages, when,
                   source_type, source_id, events, extra=None):
        if is_eval(events):
            exclusions['evaluation_provenance'] += 1
            return
        split = 'train' if int(digest(group_key)[:16], 16) % 100 < 80 else 'test'
        assignments[group_key] = split
        table = 'gold.ds_' + split + '_samples_v1'
        sid = digest(group_key + ':' + trace_id + ':' + str(event_id))
        assistant_count = sum(m['role'] == 'assistant' for m in messages)
        lineage = {'source_system': 'tongyu.brain', 'account_id': account,
                   'source_snapshot_id': snapshot_id, 'source_record_type': source_type,
                   'source_record_id': source_id, 'source_event_id': event_id,
                   'group_key': group_key, 'render_version': POLICY,
                   'missing_status': 'pending', **(extra or {})}
        values = dict(sample_id=sid, session_id=session_id, trace_id=trace_id,
                      split=split, tools=None, messages=dumps(messages), steps=dumps([]),
                      loss_scope=dumps([int(m['role'] == 'assistant') for m in messages]),
                      lineage=dumps(lineage), frozen_snapshot_id=snapshot_id,
                      reasoning_policy_version='preserve-exported-reasoning-v1',
                      reasoning_content=dumps([None] * assistant_count),
                      reasoning_scope=dumps([]), assigned_day=assigned_day(when))
        if negative.get(session_id):
            values['implicit_negative_flag'] = 'true'  # Live training contract is VARCHAR.
            values['implicit_negative_type'] = ','.join(sorted(negative[session_id]))
        tables[table].append(complete(table, values))

    histories = defaultdict(list)
    for turn in sorted(turns.values(), key=lambda d: (timestamp(d['created_at']), d['request_id'])):
        rid, sid = turn['request_id'], turn.get('session_id')
        group = 'tongyu:' + account + (':session:' + sid if sid else ':request:' + rid)
        histories[group].extend([{'role': 'user', 'content': turn['user_text']},
                                 {'role': 'assistant', 'content': turn['assistant_text']}])
        events = by_request[rid]
        session_events = [tr for tr in traces if sid and tr.get('session_id') == sid]
        terminal = next((tr for tr in reversed(events) if tr.get('kind') == 'chat.completed'), None)
        ref = trace_ref(terminal) if terminal else 'tongyu:' + account + ':request:' + rid
        add_sample(group, sid, ref, rid, list(histories[group]), turn['created_at'],
                   'interaction_turn', rid, session_events or events)

    for tid, task in sorted(tasks.items()):
        if task['status'] != 'succeeded' or not task.get('result'):
            exclusions['unfinished_task'] += 1
            continue
        events = by_task[tid]
        terminal = next((tr for tr in reversed(events) if tr.get('kind') == 'task.succeeded'), None)
        ref = trace_ref(terminal) if terminal else 'tongyu:' + account + ':task:' + tid
        steps = [d.get('step_id') or d.get('id') for d in grouped['employee_step'] if d['task_id'] == tid]
        add_sample('tongyu:' + account + ':task:' + tid, None, ref,
                   terminal['id'] if terminal else tid,
                   [{'role': 'user', 'content': task['instruction']},
                    {'role': 'assistant', 'content': task['result']}],
                   terminal['timestamp'] if terminal else task['updated_at'], 'task', tid, events,
                   {'reconstruction': 'task_instruction_and_final_result',
                    'provider_prompt_complete': False, 'employee_step_ids': steps})

    model_kinds = {'chat.completed', 'chat.failed', 'chat.cancelled', 'model.call', 'model.failed'}
    operation_lineage = []
    for tr in sorted((tr for tr in traces if tr.get('kind') in model_kinds),
                     key=lambda d: (timestamp(d['timestamp']), str(d['id']))):
        detail = tr.get('details') or {}
        usage = detail.get('usage') or {}
        prompt, completion = usage.get('prompt_tokens'), usage.get('completion_tokens')
        cache = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        creation = usage.get('cache_creation_input_tokens')
        finish = detail.get('finish_reason')
        success = (tr.get('status') == 'ok' and finish in ('stop', 'tool_calls'))
        if tr.get('status') not in ('ok', 'failed', 'cancelled'):
            success = None
        total = usage.get('total_tokens')
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion
        versions = [e for e in by_task[tr.get('task_id')] if e.get('kind') == 'agent.roster']
        agents = ((versions[0].get('details') or {}).get('agents') or []) if versions else []
        version = next((a.get('catalog_version') for a in agents if a.get('id') == tr.get('agent_id')), None)
        latency = detail.get('latency_ms')
        values = dict(assigned_day=assigned_day(tr['timestamp']), time_bucket=tr['timestamp'],
                      agent_id=tr.get('agent_id'), agent_version=str(version) if version is not None else None,
                      model=detail.get('model'), channel='tongyu.brain',
                      status_class='success' if success is True else 'failed' if success is False else 'unknown',
                      len_bucket=None if total is None else 'lt_1024' if total < 1024 else '1024_4095' if total < 4096 else 'ge_4096',
                      event_count=1, in_tokens=prompt, out_tokens=completion,
                      cache_read_tokens=cache, cache_creation_tokens=creation,
                      latency_ms=latency, p50_latency_ms=latency, p90_latency_ms=latency,
                      p99_latency_ms=latency, error_type=detail.get('error_type'),
                      cache_hit_rate=cache / prompt if cache is not None and prompt else None,
                      success_flag=success, completion_rate=float(success) if success is not None else None,
                      cost_calc_status='pending_no_billing_source', finish_reason=finish,
                      success_rule_version='tongyu-status-finish-v1')
        if negative.get(tr.get('session_id')):
            values.update(implicit_negative_flag=True,
                          implicit_negative_type=','.join(sorted(negative[tr['session_id']])))
        tables['ops.ds_run_facts_v1'].append(complete('ops.ds_run_facts_v1', values))
        operation_lineage.append({'trace_id': trace_ref(tr), 'source_trace_id': tr['id'],
                                  'task_id': tr.get('task_id'), 'request_id': tr.get('request_id'),
                                  'usage_total_tokens': total, 'assigned_day': values['assigned_day'],
                                  'event_time': tr['timestamp']})

    # External invocations are observable agent-level operations, not evidence
    # of internal model calls. They remain outside train/test even on success.
    for item in grouped['agent_invocation']:
        inv = item['invocation']
        if inv.get('account_id') != account:
            raise ValueError('External invocation belongs to a different account')
        when = inv['finished_at']
        success, latency = inv.get('success'), inv.get('latency_ms')
        values = dict(assigned_day=assigned_day(when), time_bucket=when,
            agent_id=inv.get('agent_id'), channel='tongyu.agent_platform',
            status_class='success' if success is True else 'failed' if success is False else 'unknown',
            event_count=1, latency_ms=latency, p50_latency_ms=latency, p90_latency_ms=latency,
            p99_latency_ms=latency, error_type=inv.get('error_type'), success_flag=success,
            completion_rate=float(success) if success is not None else None,
            cost_calc_status='pending_no_billing_source', success_rule_version='agent-platform-outcome-v1')
        tables['ops.ds_run_facts_v1'].append(complete('ops.ds_run_facts_v1', values))
        operation_lineage.append({'trace_id': inv['trace_id'], 'request_id': item['request_id'],
            'event_granularity': 'agent_invocation', 'training_eligible': False,
            'usage_total_tokens': None, 'assigned_day': values['assigned_day'], 'event_time': when})

    for day in sorted({r['assigned_day'] for r in operation_lineage}):
        indexes = [i for i, r in enumerate(operation_lineage) if r['assigned_day'] == day]
        facts = [tables['ops.ds_run_facts_v1'][i] for i in indexes]
        totals = [operation_lineage[i]['usage_total_tokens'] for i in indexes]
        latencies = [f['latency_ms'] for f in facts]
        values = dict(batch_id=digest(account + ':' + snapshot_id + ':' + day),
                      snapshot_as_of=as_of, assigned_day=day, event_count=len(facts),
                      total_tokens=sum(totals) if all(t is not None for t in totals) else None,
                      avg_latency_ms=sum(latencies) / len(latencies) if all(t is not None for t in latencies) else None,
                      four_quantity_status='not_collected')
        tables['ops.ds_run_metrics_v1'].append(complete('ops.ds_run_metrics_v1', values))

    seen_feedback = set()
    for fb in feedbacks:
        rating = fb.get('rating')
        if rating not in (-1, 1):
            continue
        rid = fb.get('request_id')
        key = fb.get('id') or rid
        if key in seen_feedback:
            continue
        seen_feedback.add(key)
        when = fb.get('updated_at') or fb.get('created_at') or fb.get('timestamp')
        if not when:
            exclusions['feedback_missing_timestamp'] += 1
            continue
        values = dict(case_id=digest(account + ':feedback:' + str(key)),
                      trace_id='tongyu:' + account + ':request:' + rid if rid else None,
                      session_id=fb.get('session_id') or turns.get(rid, {}).get('session_id'),
                      detected_by='explicit_feedback', raw_ref='tongyu:' + account + ':feedback:' + str(key),
                      event_type='thumbs_down' if rating == -1 else 'thumbs_up',
                      event_time=when, feedback_status='pending', assigned_day=assigned_day(when))
        tables['ops.ds_feedback_cases_v1'].append(complete('ops.ds_feedback_cases_v1', values))

    for table, data in tables.items():
        key = KEYS.get(table.split('.')[1])
        if key and len({r[key] for r in data}) != len(data):
            raise ValueError('Duplicate primary keys in ' + table)
    report = {'policy_version': POLICY, 'account_id': account, 'source_snapshot_id': snapshot_id,
              'snapshot_as_of': as_of, 'source_records': len(rows),
              'source_record_types': dict(Counter(r['record_type'] for r in rows)),
              'output_rows': {t: len(v) for t, v in tables.items()},
              'group_assignments': assignments, 'exclusions': dict(exclusions),
              'evaluation_status': 'no_evaluation_source_in_export',
              'billing_status': 'no_billing_source_in_export',
              'training_scope': 'format_conversion_only; no model training is started',
              'reasoning_status': 'not_exported; no reasoning is inferred',
              'operations_grain': ('native terminal model-call attempts and external agent invocations; '
                                   'external internal model usage is unknown' if grouped['agent_invocation'] else
                                   'one terminal model-call attempt, including failed retries'),
              'four_quantities': 'not_collected; upstream reconciliation counters are unavailable',
              'null_fields': {t: [c['name'] for c in schemas[t]
                                  if data and all(r[c['name']] is None for r in data)]
                              for t, data in tables.items()}}
    return tables, report, rows, operation_lineage


def write_bundle(source, output):
    source, output = Path(source), Path(output)
    content = source.read_bytes()
    records = [json.loads(line) for line in content.decode('utf-8').splitlines() if line.strip()]
    snapshot = 'sha256:' + hashlib.sha256(content).hexdigest()
    tables, report, rows, operation_lineage = convert(records, snapshot)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    def write(name, value):
        p = output / name
        p.write_text(value, encoding='utf-8')
        p.chmod(0o600)
    for table, data in tables.items():
        write(table + '.jsonl', ''.join(dumps(row) + '\n' for row in data))
    write('redacted-source.jsonl', ''.join(dumps(row) + '\n' for row in rows))
    write('operations-lineage.jsonl', ''.join(dumps(row) + '\n' for row in operation_lineage))
    write('manifest.json', json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = write_bundle(args.input, args.output)
    print(json.dumps({'source_records': report['source_records'], 'output_rows': report['output_rows'],
                      'output': str(args.output.resolve())}, ensure_ascii=False))


if __name__ == '__main__':
    main()
