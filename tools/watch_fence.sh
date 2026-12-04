#!/bin/bash
# 每 3 分钟采样一次「模型用了哪种格式」，追加到 ~/fence_watch.log
LOG=$HOME/fence_watch.log
for i in $(seq 1 10); do
  sleep 180
  python3 -u - >> "$LOG" <<'PY'
import json, os, glob, time, collections
D = os.path.expanduser('~/.local/share/polymas-openai/trace')
T0 = time.mktime(time.strptime('2026-12-04 21:23:40', '%Y-%m-%d %H:%M:%S'))
TICK = chr(96) * 3
c = collections.Counter(); n = 0; reas = 0; quarrel = 0
import re
pat = re.compile(r'(fence|tool:|JSON or|which format|围栏)', re.I)
for f in sorted(glob.glob(os.path.join(D, 'upstream.jsonl*'))):
    for line in open(f, encoding='utf-8', errors='replace'):
        if '"kind"' not in line: continue
        try: r = json.loads(line)
        except Exception: continue
        if (r.get('ts') or 0) < T0: continue
        k = r.get('kind')
        if k == 'answer':
            t = r.get('text') or ''
            if not t: continue
            n += 1
            hf = (TICK + 'tool:') in t; hj = '{"action"' in t
            c['两种' if (hf and hj) else ('围栏' if hf else ('JSON' if hj else '其它'))] += 1
        elif k == 'reasoning':
            t = r.get('text') or ''
            if not t: continue
            reas += len(t)
            for ln in t.split(chr(10)):
                if pat.search(ln) and len(ln.strip()) > 15: quarrel += 1
print(time.strftime('%H:%M:%S'), '| answer', n, '| 围栏', c['围栏'], '| JSON', c['JSON'],
      '| 两种', c['两种'], '| 其它', c['其它'], '| 思考字符', reas, '| 纠结行', quarrel)
PY
done
echo "采样结束 $(date '+%H:%M:%S')" >> "$LOG"
