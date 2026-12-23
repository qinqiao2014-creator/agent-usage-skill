# -*- coding: utf-8 -*-
"""插件：Kimi / KimiCode（精确计数）。数据源：~/.kimi/sessions/<sid>/<tid>/wire.jsonl，
每行 message.payload.token_usage 含 input_other/output/input_cache_read/input_cache_creation。
按每条消息的真实时间戳按天拆分用量。"""
import os
import json
import time
from engine.common import glob_files


KEY = 'kimi'
NAME = 'Kimi'
ESTIMATE = False
WATCH_PATHS = ['%USERPROFILE%\\.kimi\\sessions']

_ROOT = os.path.expanduser(WATCH_PATHS[0].replace('%USERPROFILE%', os.path.expanduser('~')))


def _parse(path):
    """解析单个 wire.jsonl，按天拆分 token 用量。
    返回 {date_str: {'input': inp, 'output': out, 'cache_r': cr, 'cache_w': cw}}
    """
    daily = {}
    try:
        fh = open(path, 'r', encoding='utf-8', errors='replace')
    except OSError:
        return {}
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            ts = obj.get('timestamp')
            if not isinstance(ts, (int, float)):
                continue
            day = time.strftime('%Y-%m-%d', time.localtime(ts))
            msg = obj.get('message')
            if not isinstance(msg, dict):
                continue
            if msg.get('type') != 'StatusUpdate':
                continue
            tu = (msg.get('payload') or {}).get('token_usage')
            if not isinstance(tu, dict):
                continue
            inp = tu.get('input_other', 0) or 0
            out_t = tu.get('output', 0) or 0
            cache_r = tu.get('input_cache_read', 0) or 0
            cache_w = tu.get('input_cache_creation', 0) or 0
            if day not in daily:
                daily[day] = {'input': 0, 'output': 0, 'cache_r': 0, 'cache_w': 0,
                              'first': ts, 'last': ts}
            daily[day]['input'] += inp
            daily[day]['output'] += out_t
            daily[day]['cache_r'] += cache_r
            daily[day]['cache_w'] += cache_w
            if ts < daily[day]['first']:
                daily[day]['first'] = ts
            if ts > daily[day]['last']:
                daily[day]['last'] = ts
    return daily


_CACHE_VER = 2
_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cache_path():
    d = os.path.join(_BASE, 'data')
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, '.cache_kimi.pkl')


def _load_cache():
    """返回 {path: (fp, daily)}；版本不符/损坏时返回空。"""
    import pickle
    p = _cache_path()
    if not os.path.exists(p):
        return {}
    try:
        with open(p, 'rb') as f:
            o = pickle.load(f)
        if isinstance(o, dict) and o.get('v') == _CACHE_VER:
            return o.get('files') or {}
    except Exception:
        pass
    return {}


def _save_cache(files):
    import pickle
    try:
        with open(_cache_path(), 'wb') as f:
            pickle.dump({'v': _CACHE_VER, 'files': files}, f, protocol=4)
    except Exception:
        pass


def scan(full, need, mark):
    """解析全部 wire.jsonl（带文件级缓存），按天聚合。

    ⚠️ 必须**始终基于全部文件**汇总：只累加本次变更文件的话，某天只有部分
    session 文件变动时，当天 sessions 总量会被少算并覆盖旧值（总量下跌）。
    """
    cache = _load_cache()
    newcache = {}
    daily_rows = []
    daily_files = []
    day_span = {}
    changed = 0
    seen_paths = set()
    for pat in ('*/*/wire.jsonl', '*/wire.jsonl'):
        for p in glob_files(_ROOT, pat):
            if p in seen_paths:
                continue
            seen_paths.add(p)
            try:
                st = os.stat(p)
            except OSError:
                continue
            fp = f'{st.st_mtime_ns}:{st.st_size}'
            ent = cache.get(p)
            if ent and ent[0] == fp:
                daily = ent[1]
            else:
                daily = _parse(p)
                changed += 1
                mark(p, fp)
            newcache[p] = (fp, daily)
            daily_files.append(p)
            for day, tokens in daily.items():
                total = tokens['input'] + tokens['output'] + tokens['cache_r'] + tokens['cache_w']
                if total < 1000:
                    continue
                daily_rows.append({
                    'agent': KEY, 'day': day, 'source_file': p,
                    'tokens': total, 'est': 0,
                })
                ft = tokens.get('first') or 0
                lt = tokens.get('last') or 0
                if day not in day_span:
                    day_span[day] = [ft, lt]
                else:
                    if ft and (not day_span[day][0] or ft < day_span[day][0]):
                        day_span[day][0] = ft
                    if lt and lt > day_span[day][1]:
                        day_span[day][1] = lt
    if changed or len(cache) != len(newcache):
        _save_cache(newcache)
    # 把 sessions 的 source_file(_ROOT) 也纳入清理清单：
    # core 先按 source_file 删旧行再插入，可清掉已消失日期的旧 session。
    daily_files.append(_ROOT)
    # 生成按天的汇总 sessions（每天只生成一个，用于总用量统计）
    daily_total = {}
    for d in daily_rows:
        day = d['day']
        if day not in daily_total:
            daily_total[day] = 0
        daily_total[day] += d['tokens']
    out = []
    for day, total in daily_total.items():
        ts_ms = int(time.mktime(time.strptime(day, '%Y-%m-%d')) * 1000)
        sp = day_span.get(day) or [0, 0]
        # 用当天真实的最后一条用量时间作为 last_activity_at（没有则退回当天 0 点），
        # 这样活跃度徽章能反映真实的最近使用时间。
        first_ms = int(sp[0] * 1000) if sp[0] else ts_ms
        last_ms = int(sp[1] * 1000) if sp[1] else ts_ms
        out.append({
            'agent': KEY, 'session_id': f'kimi-{day}',
            'title': f'Kimi {day}',
            'cwd': '', 'model': 'kimi', 'provider': 'moonshot',
            'created_at': first_ms, 'last_activity_at': last_ms,
            'input_tokens': 0, 'output_tokens': 0,
            'cache_read_tokens': 0, 'cache_write_tokens': 0,
            'total_tokens': total, 'cost': None, 'est': 0,
            'source_file': _ROOT,
        })
    return {'sessions': out, 'daily': daily_rows, 'daily_files': daily_files}
