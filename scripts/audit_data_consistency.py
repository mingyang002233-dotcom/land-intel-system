"""
audit_data_consistency.py
SQLite-first 架構下的資料一致性驗證。

檢查項目：
  1. SQLite land_master 筆數
  2. Excel 輸出筆數（若指定）
  3. section_raw / sub_section 空值統計
  4. sys_judgment 分類統計
  5. 官方查無鍵筆數
  6. 重複 id
  7. 非法地號格式
  8. change_log 筆數驗證（若指定）
  9. 統一編號格式抽查
  10. 輸出 audit_report.txt

用法：
  python audit_data_consistency.py
  python audit_data_consistency.py --db path/to/land_master.db
  python audit_data_consistency.py --excel path/to/output.xlsx
  python audit_data_consistency.py --log path/to/change_log.csv
"""

import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

DEFAULT_DB     = Path("/Users/xiaomingyang/projects/land-intel-system/data/database/land_master.db")
DEFAULT_OUTDIR = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/output")

args = sys.argv[1:]
db_path    = Path(next((args[i+1] for i, a in enumerate(args) if a == '--db'),    str(DEFAULT_DB)))
excel_path = Path(args[args.index('--excel') + 1]) if '--excel' in args else None
log_path   = Path(args[args.index('--log')   + 1]) if '--log'   in args else None

TIMESTAMP   = datetime.now().strftime('%Y%m%d_%H%M%S')
REPORT_PATH = DEFAULT_OUTDIR / f"audit_report_{TIMESTAMP}.txt"
DEFAULT_OUTDIR.mkdir(parents=True, exist_ok=True)

lines = []
def out(s=''):
    print(s)
    lines.append(s)

out(f"{'='*60}")
out(f"  LAND MASTER — 資料一致性 Audit")
out(f"  執行時間：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
out(f"  SQLite：{db_path}")
out(f"{'='*60}")

if not db_path.exists():
    out(f"[ERROR] SQLite 不存在：{db_path}")
    sys.exit(1)

conn = sqlite3.connect(str(db_path))

# ── 1. 總筆數 ────────────────────────────────────────────────────
out()
out("── 1. 筆數 ──────────────────────────────────────────────")
db_count = pd.read_sql("SELECT COUNT(*) AS n FROM land_master", conn).iloc[0, 0]
out(f"  SQLite land_master：{db_count:,} 筆")

if excel_path:
    if not excel_path.exists():
        out(f"  [WARN] Excel 不存在：{excel_path}")
    else:
        xl_count = len(pd.read_excel(excel_path))
        out(f"  Excel 輸出：{xl_count:,} 筆")
        out(f"  比對：{'✓ 一致' if xl_count == db_count else f'✗ 差異 {abs(xl_count - db_count):,} 筆'}")

# ── 2. section_raw / sub_section 空值統計 ───────────────────────
out()
out("── 2. section_raw / sub_section 空值統計 ───────────────")
r = pd.read_sql("""
    SELECT
        SUM(CASE WHEN section_raw IS NULL OR TRIM(section_raw)='' THEN 1 ELSE 0 END) AS sec_null,
        SUM(CASE WHEN sub_section IS NULL OR TRIM(sub_section)='' THEN 1 ELSE 0 END) AS sub_null,
        SUM(CASE WHEN sub_section IS NOT NULL AND TRIM(sub_section)!='' THEN 1 ELSE 0 END) AS sub_has
    FROM land_master
""", conn).iloc[0]
out(f"  section_raw 空值：{int(r['sec_null']):,}")
out(f"  sub_section 空值：{int(r['sub_null']):,}")
out(f"  sub_section 有值：{int(r['sub_has']):,}")

# ── 3. sys_judgment 分類統計 ─────────────────────────────────────
out()
out("── 3. sys_judgment 分類統計 ──────────────────────────────")
cols = [row[1] for row in conn.execute("PRAGMA table_info(land_master)").fetchall()]
if 'sys_judgment' not in cols:
    out("  [WARN] sys_judgment 欄位不存在")
else:
    df_sj = pd.read_sql("""
        SELECT COALESCE(sys_judgment,'（無）') AS judgment, COUNT(*) AS cnt
        FROM land_master
        GROUP BY sys_judgment
        ORDER BY cnt DESC
    """, conn)
    for _, row in df_sj.iterrows():
        out(f"  {str(row['judgment']):<44} {int(row['cnt']):>8,}")

# ── 4. 官方查無鍵 ────────────────────────────────────────────────
out()
out("── 4. sys_judgment 待確認統計 ────────────────────────────")
if 'sys_judgment' in cols:
    n_unk = pd.read_sql("SELECT COUNT(*) AS n FROM land_master WHERE sys_judgment LIKE '%查無此鍵%'", conn).iloc[0,0]
    n_unc = pd.read_sql("SELECT COUNT(*) AS n FROM land_master WHERE sys_judgment LIKE '%未命中%'", conn).iloc[0,0]
    out(f"  查無此鍵：{int(n_unk):,} 筆")
    out(f"  未命中  ：{int(n_unc):,} 筆")

# ── 5. 重複 id ───────────────────────────────────────────────────
out()
out("── 5. 重複 id 檢查 ───────────────────────────────────────")
dup = pd.read_sql("SELECT id, COUNT(*) AS cnt FROM land_master GROUP BY id HAVING cnt>1", conn)
if len(dup):
    out(f"  [ERROR] 重複 id：{len(dup):,} 個")
    for _, r in dup.head(5).iterrows():
        out(f"    id={r['id']}  count={r['cnt']}")
else:
    out("  ✓ 無重複 id")

# ── 6. 非法地號格式 ──────────────────────────────────────────────
out()
out("── 6. 非法地號格式 ───────────────────────────────────────")
df_land = pd.read_sql("SELECT id, land_no_raw FROM land_master WHERE land_no_raw IS NOT NULL", conn)
legal   = df_land['land_no_raw'].str.match(r'^\d{4}(-\d{4})?$', na=False)
illegal = df_land[~legal]
out(f"  合法（####或####-####）：{int(legal.sum()):,} 筆")
out(f"  非法地號：{len(illegal):,} 筆")
if len(illegal):
    for val, cnt in illegal['land_no_raw'].value_counts().head(10).items():
        out(f"    {str(val):<30} {cnt:>5,} 筆")

# ── 7. change_log 驗證 ───────────────────────────────────────────
if log_path:
    out()
    out("── 7. change_log 驗證 ────────────────────────────────────")
    if not log_path.exists():
        out(f"  [WARN] change_log 不存在：{log_path}")
    else:
        df_log = pd.read_csv(log_path, low_memory=False)
        out(f"  change_log 總筆數：{len(df_log):,}")
        if 'action' in df_log.columns:
            for act, cnt in df_log['action'].value_counts().items():
                out(f"    {str(act):<30} {cnt:>8,}")

# ── 8. 統一編號格式抽查 ──────────────────────────────────────────
out()
out("── 8. 統一編號格式抽查 ───────────────────────────────────")
df_uid = pd.read_sql(
    "SELECT owner_id_full FROM land_master WHERE owner_id_full IS NOT NULL AND TRIM(owner_id_full)!=''", conn
)
legal_corp = df_uid['owner_id_full'].str.match(r'^\d{8}$', na=False).sum()
legal_nat  = df_uid['owner_id_full'].str.match(r'^[A-Z]\d{9}$', na=False).sum()
other      = len(df_uid) - legal_corp - legal_nat
out(f"  8碼數字（公司）    ：{int(legal_corp):,}")
out(f"  英文+9碼（自然人） ：{int(legal_nat):,}")
out(f"  其他格式           ：{int(other):,}")
if other > 0:
    df_other = df_uid[
        ~df_uid['owner_id_full'].str.match(r'^\d{8}$', na=False) &
        ~df_uid['owner_id_full'].str.match(r'^[A-Z]\d{9}$', na=False)
    ]
    for val, cnt in df_other['owner_id_full'].value_counts().head(5).items():
        out(f"    {str(val):<20} {cnt:>5,} 筆")

conn.close()

out()
out(f"{'='*60}")
out(f"  Audit 完成  →  {REPORT_PATH}")
out(f"{'='*60}")

REPORT_PATH.write_text('\n'.join(lines), encoding='utf-8')
