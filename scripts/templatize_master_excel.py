"""
templatize_master_excel.py
將原 MASTER Excel 轉為空白輸入模板：清空資料列，保留表頭與格式。

執行模式：
  python templatize_master_excel.py          → dry-run（預設）
  python templatize_master_excel.py --apply  → 正式執行

保留：欄位順序、欄寬、篩選、凍結列、格式
清空：第 2 列起所有資料列
不動：SQLite、output 目錄產出的新版 Excel
"""

import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

MASTER_XLSX = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/最新完成版/老蕭LAND_MASTER.xlsx")
BACKUP_DIR  = Path("/Users/xiaomingyang/Desktop/excel土地資料維護/最新完成版/backup")

APPLY_MODE = '--apply' in sys.argv
TIMESTAMP  = datetime.now().strftime('%Y%m%d_%H%M%S')
BACKUP_DIR.mkdir(parents=True, exist_ok=True)

print(f"{'='*60}")
print(f"  MASTER Excel 模板化")
print(f"  執行時間：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
print(f"{'='*60}")

if not MASTER_XLSX.exists():
    print(f"[ERROR] MASTER Excel 不存在：{MASTER_XLSX}")
    sys.exit(1)

# ── 確認已有備份 ─────────────────────────────────────────────────
existing_backups = sorted(BACKUP_DIR.glob("clean_MASTER_*.xlsx")) + \
                   sorted(BACKUP_DIR.glob("land_master_backup_*.db"))
print(f"\n── 現有備份確認（{BACKUP_DIR}）")
print(f"  clean_MASTER_*.xlsx：{len(sorted(BACKUP_DIR.glob('clean_MASTER_*.xlsx')))} 個")
print(f"  land_master_backup_*.db：{len(sorted(BACKUP_DIR.glob('land_master_backup_*.db')))} 個")

# ── 讀取 MASTER 基本資訊 ─────────────────────────────────────────
print(f"\n── MASTER Excel 資訊")
t0 = time.time()
wb = load_workbook(MASTER_XLSX)
ws = wb.active
orig_rows = ws.max_row - 1  # 扣除表頭
col_count = ws.max_column
headers   = [ws.cell(1, c).value for c in range(1, col_count + 1)]
print(f"  路徑：{MASTER_XLSX}")
print(f"  原資料列數：{orig_rows:,}")
print(f"  表頭欄位數：{col_count}")
print(f"  欄位：{headers}")
print(f"  AutoFilter：{ws.auto_filter.ref}")
print(f"  FreezePane：{ws.freeze_panes}")
wb.close()

backup_path = BACKUP_DIR / f"MASTER_before_templatize_{TIMESTAMP}.xlsx"

if not APPLY_MODE:
    print(f"\n── Dry-run 預覽")
    print(f"  將新增備份：{backup_path.name}")
    print(f"  將清空資料列：第 2 列 ～ 第 {orig_rows+1} 列（共 {orig_rows:,} 列）")
    print(f"  表頭保留：第 1 列（{col_count} 欄）")
    print(f"  AutoFilter / FreezePane / 欄寬：保留")
    print()
    print("=== DRY-RUN 完成，未修改任何檔案 ===")
    print("正式執行請加 --apply 參數。")
    sys.exit(0)

# ════════════════════════════════════════════════════════════════
# --apply 模式
# ════════════════════════════════════════════════════════════════

# ── 備份 ─────────────────────────────────────────────────────────
print(f"\n── 備份 MASTER → {backup_path.name}")
shutil.copy2(MASTER_XLSX, backup_path)
print(f"  完成（{backup_path.stat().st_size/1024/1024:.1f} MB）")

# ── 清空資料列 ───────────────────────────────────────────────────
print(f"\n── 清空資料列（第2列起）…")
t1 = time.time()
wb = load_workbook(MASTER_XLSX)
ws = wb.active

# delete_rows 保留表頭（row 1），刪除 row 2 到 max_row
if ws.max_row >= 2:
    ws.delete_rows(2, ws.max_row - 1)

# 確認保留 AutoFilter / FreezePane（delete_rows 不影響這些設定）
print(f"  清空完成  {time.time()-t1:.1f}s")
print(f"  AutoFilter：{ws.auto_filter.ref}")
print(f"  FreezePane：{ws.freeze_panes}")
print(f"  剩餘列數：{ws.max_row}（應為 1，即僅表頭）")

# ── 儲存 ─────────────────────────────────────────────────────────
print(f"\n── 儲存模板…")
t2 = time.time()
wb.save(MASTER_XLSX)
wb.close()
print(f"  儲存完成  {time.time()-t2:.1f}s")

print()
print("=== 執行完成 ===")
print(f"  備份路徑    ：{backup_path}")
print(f"  原資料列數  ：{orig_rows:,}")
print(f"  清空後剩餘  ：1（僅表頭）")
print(f"  表頭欄位數  ：{col_count}")
print(f"  模板路徑    ：{MASTER_XLSX}")
print(f"  SQLite      ：未動")
print(f"  output Excel：未動")
