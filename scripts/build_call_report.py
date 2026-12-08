#!/usr/bin/env python3
"""Validate call aggregation and produce a local monthly report without message bodies."""
import argparse
import collections
import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys

os.umask(0o077)
ZONE = datetime.timezone(datetime.timedelta(hours=8))
SQL = """WITH RECURSIVE
bounds AS (
  SELECT strftime('%Y-%m', MIN(ts), 'unixepoch', '+8 hours') AS first_month,
         strftime('%Y-%m', MAX(ts), 'unixepoch', '+8 hours') AS last_month
  FROM message
),
months(month) AS (
  SELECT first_month FROM bounds WHERE first_month IS NOT NULL
  UNION ALL
  SELECT strftime('%Y-%m', month || '-01', '+1 month')
  FROM months, bounds WHERE month < last_month
),
call_rows AS (
  SELECT ts, json_extract(substr(content, instr(content, 'callDetails=') + 12), '$.callId') AS call_id,
         json_extract(substr(content, instr(content, 'callDetails=') + 12), '$.durationSeconds') AS seconds,
         json_extract(substr(content, instr(content, 'callDetails=') + 12), '$.status') AS status
  FROM message WHERE type = 23 AND instr(content, 'callDetails=') > 0
),
unique_known_calls AS (
  SELECT call_id, MIN(ts) AS ts, MAX(seconds) AS seconds
  FROM call_rows GROUP BY call_id HAVING MAX(seconds) IS NOT NULL
),
known_by_month AS (
  SELECT strftime('%Y-%m', ts, 'unixepoch', '+8 hours') AS month,
         COUNT(*) AS known_calls, SUM(seconds) AS known_seconds
  FROM unique_known_calls GROUP BY month
),
events_by_month AS (
  SELECT strftime('%Y-%m', ts, 'unixepoch', '+8 hours') AS month,
         COUNT(*) AS call_records,
         SUM(status = 'answered_elsewhere' AND seconds IS NULL) AS answered_elsewhere_unknown_duration,
         SUM(status = 'invitation_only') AS invitation_only_records
  FROM call_rows GROUP BY month
),
coverage AS (
  SELECT strftime('%Y-%m', ts, 'unixepoch', '+8 hours') AS month, COUNT(*) AS imported_messages
  FROM message GROUP BY month
)
SELECT months.month,
       COALESCE(coverage.imported_messages, 0) AS imported_messages,
       COALESCE(events_by_month.call_records, 0) AS call_records,
       COALESCE(known_by_month.known_calls, 0) AS known_calls,
       COALESCE(known_by_month.known_seconds, 0) AS known_seconds,
       COALESCE(events_by_month.answered_elsewhere_unknown_duration, 0) AS answered_elsewhere_unknown_duration,
       COALESCE(events_by_month.invitation_only_records, 0) AS invitation_only_records
FROM months
LEFT JOIN coverage USING (month)
LEFT JOIN events_by_month USING (month)
LEFT JOIN known_by_month USING (month)
ORDER BY months.month;
"""

PROMPT = """请从这份会话的第一条聊天记录开始，按北京时间逐月统计通话情况。
请读取 type=23 消息正文中 callDetails= 后的 JSON：
1. durationSeconds 为 null 表示没有记录时长，不能按 0 秒计算。
2. 有时长的通话按 callId 去重，同一 callId 多个结果取最大 durationSeconds，只计一次，并按该组最早记录时间归月。
3. 分别列出：月份、通话消息条数、有时长通话数（去重）、可核验累计时长、其他设备接听但时长未知的记录数、只有邀请且最终结果未知的记录数。
4. 取消、拒接、未应答、忙线记录不能当作已接通次数。
5. 补齐中间所有月份；没有导入消息的月份标注“无导入消息”，不能据此断言当月没打电话。
6. 先查看数据库 schema，再用数据库查询精确求和，不要靠抽样或只统计文本类型消息。如果当前 AI 工具不支持执行查询，请明确说明。
"""


def hms(seconds):
    return f'{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}'


def main(path, output_dir=None):
    doc = json.loads(path.read_text())
    if not doc.get('messages'):
        raise ValueError('输入没有消息，无法确定月份范围。')
    destination = output_dir or path.parent
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    files = {extension: destination / (path.stem + '-calls-monthly' + extension)
             for extension in ('.json', '.sql', '.md')}
    if any(file.exists() for file in files.values()):
        raise FileExistsError('报告文件已存在；请使用 --output-dir 指定新目录。')
    calls = []
    sessions = collections.defaultdict(list)
    for message in doc['messages']:
        if message['type'] != 23:
            continue
        content = message.get('content') or ''
        if 'callDetails=' not in content:
            raise ValueError('存在没有 callDetails 的通话记录，请使用新版转换器重新导出。')
        detail = json.loads(content.split('callDetails=', 1)[1])
        seconds = detail.get('durationSeconds')
        if not detail.get('callId') or (seconds is not None and
                (isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0)):
            raise ValueError('通话标识或时长字段无效。')
        if bool(detail.get('durationKnown')) != (seconds is not None):
            raise ValueError('durationKnown 与 durationSeconds 不一致。')
        calls.append((message, detail))
        sessions[detail['callId']].append((message, detail))
    sessions = {key: values for key, values in sessions.items()
                if any(d['durationSeconds'] is not None for _, d in values)}
    known_seconds = sum(max(detail['durationSeconds'] for _, detail in values if detail['durationSeconds'] is not None) for values in sessions.values())
    with sqlite3.connect(':memory:') as db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE message (ts INTEGER, type INTEGER, content TEXT)')
        db.executemany('INSERT INTO message VALUES (?, ?, ?)',
                       ((m['timestamp'], m['type'], m['content']) for m in doc['messages']))
        monthly = [dict(row) for row in db.execute(SQL)]
    # Independently compare SQL results with parsed call records.
    assert sum(row['known_seconds'] for row in monthly) == known_seconds
    assert sum(row['known_calls'] for row in monthly) == len(sessions)
    assert sum(row['call_records'] for row in monthly) == len(calls)
    statuses = collections.Counter(detail['status'] for _, detail in calls)
    known_records = sum(detail['durationKnown'] for _, detail in calls)
    total = {'call_records': len(calls), 'known_duration_records': known_records,
             'unique_known_calls': len(sessions), 'known_duration_seconds': known_seconds,
             'known_duration_hms': hms(known_seconds),
             'duplicate_duration_records_excluded': known_records - len(sessions),
             'status_record_counts': dict(statuses)}
    start = datetime.datetime.fromtimestamp(min(m['timestamp'] for m in doc['messages']), ZONE).isoformat()
    end = datetime.datetime.fromtimestamp(max(m['timestamp'] for m in doc['messages']), ZONE).isoformat()
    report = {'source_file': path.name, 'first_message': start, 'last_message': end,
              'totals': total, 'monthly': monthly,
              'method': '按北京时间记录时间归月；按通话标识去重，取最大已知时长；未记录的时长为未知。',
              'sqlite_aggregation_verified_against_parsed_records': True}
    with files['.json'].open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=2))
    with files['.sql'].open('x', encoding='utf-8') as stream:
        stream.write(SQL)
    lines = ['# 通话月度核验', '', f'数据范围：{start} 至 {end}（北京时间）。', '',
             f'通话消息 {len(calls)} 条；其中 {known_records} 条提供显示时长，按通话标识去重后为 {len(sessions)} 次，',
             f'可核验累计时长 **{hms(known_seconds)}**。', '',
             f'另有 {sum(d["status"] == "answered_elsewhere" and d["durationSeconds"] is None for _, d in calls)} 条“已在其它设备接听”没有时长；{statuses["invitation_only"]} 条只保留邀请、未记录最终结果。',
             '时长来自本机记录的“通话时长/通话中断”显示文本；未识别的时长保持未知。',
             f'已排除 {known_records - len(sessions)} 条具有相同通话标识的重复时长记录。', '',
             '表中累计时长仅指本机现有记录中可核验的部分；未知时长没有算成零。没有导入消息的月份无法判断实际通话情况。',
             '按记录时间归月，未推断实际通话起止时刻或拆分跨月时长。', '',
             '| 月份 | 导入消息数 | 通话消息条数 | 有时长通话数（去重） | 可核验累计时长 | 其他设备接听、时长未知（条） | 仅邀请、最终结果未知（条） |',
             '|---|---:|---:|---:|---|---:|---:|']
    for row in monthly:
        label = row['month'] + ('（无导入消息）' if row['imported_messages'] == 0 else '')
        duration = hms(row['known_seconds']) if row['imported_messages'] else '—'
        lines.append(f'| {label} | {row["imported_messages"]} | {row["call_records"]} | {row["known_calls"]} | {duration} | {row["answered_elsewhere_unknown_duration"]} | {row["invitation_only_records"]} |')
    lines.extend(['', '## 在 ChatLab 中使用', '',
                  '将“含通话详情”JSON 导入为独立会话。旧会话中的空正文不会自动更新，直接合并还可能造成重复。',
                  '转换器保留 type=23，把结果、显示时长和 callDetails JSON 写入正文。',
                  '可将下面内容粘贴给内置 AI；具体工具权限和 SQL 表名以安装版本为准：', '', '```text', PROMPT.strip(), '```', '',
                  '## 可复核的只读 SQL', '', '该查询已在包含本次导出记录的临时内存数据库中运行，与逐条解析后的结果一致。', '',
                  '```sql', SQL.strip(), '```', ''])
    with files['.md'].open('x', encoding='utf-8') as stream:
        stream.write('\n'.join(lines))
    print(json.dumps({'totals': total, 'months': len(monthly), 'report': str(files['.md'])}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='按北京时间核验通话月度累计时长，输出 Markdown、JSON 与 SQL。')
    parser.add_argument('input', type=Path, help='新版转换器生成的 ChatLab JSON')
    parser.add_argument('--output-dir', type=Path, help='输出目录，默认与输入文件相同')
    args = parser.parse_args()
    try:
        main(args.input, args.output_dir)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, AssertionError) as error:
        print('错误：' + str(error), file=sys.stderr)
        sys.exit(1)
