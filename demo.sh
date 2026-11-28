#!/usr/bin/env bash
# 端到端演示：导入三天 CSV -> 逐条标记试机布 -> 登记报表 -> 试封存（含被拒绝场景）
# -> 封存（同一份日汇总供两种口径）-> 迟到标记被退回 -> 两种口径查询核对。
# 依赖：curl；默认对接 http://127.0.0.1:8000。
set -euo pipefail
BASE="${BASE:-http://127.0.0.1:8000}"
here="$(cd "$(dirname "$0")" && pwd)"
j() { python3 -m json.tool 2>/dev/null || cat; }
q() { python3 -m json.tool 2>/dev/null | grep -E '"(basis|total_meters|total_defects|totals_withheld|day|no_production_sealed_days)"' || true; }

echo "== 1. 导入三天结班 CSV =="
for d in 2026-11-20 2026-11-21 2026-11-22; do
  curl -sS -X POST "$BASE/api/imports" -F "day=$d" \
    -F "file=@$here/samples/shift-$d.csv" | j
done

echo "== 2. 按日列出未封存明细 =="
curl -sS "$BASE/api/details" | j

echo "== 3. 把 11-20 的 M1/F-B 一行标为试机布 =="
row_id="$(curl -sS "$BASE/api/details" | python3 -c '
import sys, json
for d in json.load(sys.stdin)["days"]:
    if d["day"] == "2026-11-20":
        for r in d["rows"]:
            if r["machine"] == "M1" and r["fabric"] == "F-B":
                print(r["id"]); break
')"
echo "明细行号：$row_id"
if [ -z "$row_id" ]; then
  echo "未找到 11-20 的 M1/F-B 未封存明细（该库可能已演示过，请换空库重跑）" >&2
  exit 1
fi
curl -sS -X POST "$BASE/api/details/$row_id/trial" -H 'Content-Type: application/json' \
  -d '{"is_trial":true,"day":"2026-11-20"}' | j

echo "== 4. 标记后同一区间的原口径 vs 生产口径 =="
curl -sS -X POST "$BASE/api/query" -H 'Content-Type: application/json' \
  -d '{"start_day":"2026-11-20","end_day":"2026-11-20"}' | q
curl -sS -X POST "$BASE/api/query" -H 'Content-Type: application/json' \
  -d '{"start_day":"2026-11-20","end_day":"2026-11-20","basis":"production"}' | q

echo "== 5. 登记两张报表：无筛选 / 只筛布种 F-A =="
curl -sS -X POST "$BASE/api/reports" -H 'Content-Type: application/json' \
  -d '{"name":"全厂三天密度","start_day":"2026-11-20","end_day":"2026-11-22"}' | j
curl -sS -X POST "$BASE/api/reports" -H 'Content-Type: application/json' \
  -d '{"name":"布种FA密度","start_day":"2026-11-20","end_day":"2026-11-22","fabric":"F-A"}' | j

echo "== 6. 对 11-20 试按机台封存：布种报表无法供数，预期 409，明细保留 =="
curl -sS -X POST "$BASE/api/seals" -H 'Content-Type: application/json' \
  -d '{"day":"2026-11-20","dimension":"machine"}' | j

echo "== 7. 改按布种封存 11-20：两张报表都可供数，预期成功（汇总含两种口径） =="
curl -sS -X POST "$BASE/api/seals" -H 'Content-Type: application/json' \
  -d '{"day":"2026-11-20","dimension":"fabric"}' | j

echo "== 8. 封存后迟到修改标记：预期 409 并提示已封存 =="
curl -sS -o /tmp/late-mark.json -w "HTTP %{http_code}\n" \
  -X POST "$BASE/api/details/$row_id/trial" -H 'Content-Type: application/json' \
  -d '{"is_trial":false,"day":"2026-11-20"}'
cat /tmp/late-mark.json; echo

echo "== 9. 封存后再登记带机台筛选、覆盖 11-20 的报表：预期 409 并指出日期 =="
curl -sS -X POST "$BASE/api/reports" -H 'Content-Type: application/json' \
  -d '{"name":"机台M1周报","start_day":"2026-11-20","end_day":"2026-11-22","machine":"M1"}' | j

echo "== 10. 查询全厂报表：11-20 走汇总（两种口径）、其余走明细 =="
rid="$(curl -sS "$BASE/api/reports" | python3 -c 'import sys,json;print([r["id"] for r in json.load(sys.stdin) if r["name"]=="全厂三天密度"][0])')"
echo "-- 原口径（默认）"
curl -sS "$BASE/api/reports/$rid" | q
echo "-- 生产口径"
curl -sS "$BASE/api/reports/$rid?basis=production" | q
