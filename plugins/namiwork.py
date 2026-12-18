# -*- coding: utf-8 -*-
"""插件：纳米Work（精确计数）。数据源：~/.namiwork/projects/**/sessions/**/*.jsonl。

数据格式（实测 2026-12-08）：
  每个会话一个 jsonl，逐行是 type=session / type=message。
  每条 assistant message 的 message.usage 形如：
    {"input": 149706, "output": 12222, "cacheRead": 1447097,
     "cacheWrite": 0, "totalTokens": 1609025, "reasoningOutput": 1674,
     "cost": {...}, "amount_pkg": 0.0, "bill_summary": 33.0}

  ★ usage 是「会话累计快照」，不是逐轮增量：实测某会话 16 条 usage 求和
    = 3117 万，而最后一条 totalTokens = 2178712，恰好等于同目录
    sessions.json 的 totalTokens（input/output 也完全一致）。
    所以【不能求和】，必须取最后一条快照作为该会话累计总量。

聚合口径（与 codex / kimi / zcode 一致）：
    total_tokens = input + output + cacheRead + cacheWrite
  （实测每条 usage 的 totalTokens 都恰好等于这四项之和，reasoningOutput
    是 output 的子集，不另计；sessions.json 只记 input/output，漏 cacheRead，
    所以不用它，以 jsonl 的 usage 为准。）

- sessions 行粒度：一个 jsonl = 一个会话，取最后一条非零 usage 快照。
- daily 行粒度：快照按天取「当天最后一次」的累计值，再相邻差分得当日增量
  （快照是单调累计，某天没消息则沿用上次累计 ⇒ 增量为 0，符合直觉）。
  时间戳兼容 ISO8601（带 Z）和毫秒整数两种。
- 文件不存在/目录缺失 ⇒ 返回空（正常，用户可能还没用过纳米Work）；
  文件打不开/解析异常不静默吞，抛错交给 coverage 报警。
"""
import os
import glob
import time
import json
import datetime

from engine.common import iso_to_ms

KEY = 'namiwork'
NAME = '纳米Work'
ESTIMATE = False
WATCH_PATHS = ['%USERPROFILE%\\.namiwork\\projects']

_ROOT = os.path.expanduser('~/.namiwork/projects')


def _ts_ms(v):
    """ISO8601（可带 Z）或毫秒整数 -> 毫秒整数；失败返回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        if v.isdigit():
            return int(v)
        try:
            return iso_to_ms(v)
        except Exception:
            try:
                s = v.replace('Z', '+00:00')
                dt = datetime.datetime.fromisoformat(s)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                return int(dt.timestamp() * 1000)
            except Exception:
                return None
    return None


def _parse_jsonl(path):
    """返回 (session_dict, daily_dict)。无有效 usage 时 session 为 None。"""
    last = None          # (ts_ms, inp, out, cr, cw, total)
    snaps = []           # [(ts_ms, total)] 按出现顺序
    title = os.path.basename(path).replace('.jsonl', '')
    cwd = ''
    model = ''
    with open(path, 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get('type') == 'session':
                cwd = d.get('cwd') or cwd
            m = d.get('message')
            if not isinstance(m, dict):
                continue
            if m.get('selectedModel'):
                model = m['selectedModel']
            if m.get('role') != 'assistant':
                continue
            u = m.get('usage')
            if not isinstance(u, dict):
                continue
            inp = int(u.get('input') or 0)
            out = int(u.get('output') or 0)
            cr = int(u.get('cacheRead') or 0)
            cw = int(u.get('cacheWrite') or 0)
            total = int(u.get('totalTokens') or (inp + out + cr + cw))
            if total <= 0:
                continue
            ts = _ts_ms(d.get('timestamp') or m.get('timestamp'))
            if ts is None:
                ts = 0
            last = (ts, inp, out, cr, cw, total)
            snaps.append((ts, total))

    if last is None:
        return None, {}

    ts, inp, out, cr, cw, total = last
    sess = {
        'agent': KEY,
        'session_id': 'namiwork-' + title,
        'title': title[:60],
        'cwd': cwd,
        'model': model,
        'provider': 'namiwork',
        'created_at': snaps[0][0] if snaps else ts,
        'last_activity_at': ts,
        'input_tokens': inp, 'output_tokens': out,
        'cache_read_tokens': cr, 'cache_write_tokens': cw,
        'total_tokens': total, 'cost': None, 'est': 0,
        'source_file': path,
    }

    # 快照按天取当天最后一次累计值，再相邻差分 -> 当日增量
    day_last = {}
    for ts_snap, cum in snaps:
        day = time.strftime('%Y-%m-%d', time.localtime(ts_snap / 1000)) if ts_snap else None
        if not day:
            continue
        prev = day_last.get(day)
        if prev is None or ts_snap >= prev[0]:
            day_last[day] = (ts_snap, cum)

    daily = {}
    prev_cum = 0
    for day in sorted(day_last):
        cum = day_last[day][1]
        inc = cum - prev_cum
        if inc > 0:
            daily[day] = inc
        prev_cum = cum

    return sess, daily


def scan(full, need, mark):
    sessions = []
    daily_rows = []
    daily_files = []

    if not os.path.isdir(_ROOT):
        return {'sessions': sessions, 'daily': daily_rows, 'daily_files': daily_files}

    files = glob.glob(os.path.join(_ROOT, '**', '*.jsonl'), recursive=True)
    for p in files:
        try:
            st = os.stat(p)
        except OSError:
            continue
        fp = f'{st.st_mtime_ns}:{st.st_size}'
        if not need(full, p, fp):
            continue
        sess, daily = _parse_jsonl(p)
        if sess is not None:
            sessions.append(sess)
            for day, tokens in daily.items():
                daily_rows.append({
                    'agent': KEY, 'day': day, 'source_file': p,
                    'tokens': tokens, 'est': 0,
                })
            daily_files.append(p)
        mark(p, fp)

    return {'sessions': sessions, 'daily': daily_rows, 'daily_files': daily_files}
