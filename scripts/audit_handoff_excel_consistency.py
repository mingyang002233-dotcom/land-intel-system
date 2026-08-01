#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Audit AI handoff and Excel workorder rules for stale/conflicting text."""

from __future__ import annotations

import re
from pathlib import Path
from zipfile import ZipFile


PROJECT_ROOT = Path(__file__).resolve().parent.parent
HANDOFF_ROOT = Path("/Users/xiaomingyang/projects/laoxiao-ai-workbench")
DESKTOP_HUMAN_DIR = Path("/Users/xiaomingyang/Desktop/人工資料處理區")
DESKTOP_AI_TOOL_DIR = DESKTOP_HUMAN_DIR / "AI系統工具_不用手動點"
LAND_MASTER_OUTPUT_SKILL = Path("/Users/xiaomingyang/.codex/skills/land-master-output-flow/SKILL.md")
FOUNDI_TRANSCRIPT_SKILL = Path("/Users/xiaomingyang/.codex/skills/land-foundi-transcript-flow/SKILL.md")
REALPRICE_MATCH_SKILL = Path("/Users/xiaomingyang/.codex/skills/land-realprice-match/SKILL.md")
REALPRICE_UPDATE_SKILL = Path("/Users/xiaomingyang/.codex/skills/land-realprice-update-flow/SKILL.md")
WARROOM_EXPORT_SKILL = Path("/Users/xiaomingyang/.codex/skills/land-export-warroom/SKILL.md")
DB_ROUTING_SKILL = Path("/Users/xiaomingyang/.codex/skills/land-db-routing/SKILL.md")
END_OF_DAY_SKILL = Path("/Users/xiaomingyang/.codex/skills/laoxiao-end-of-day-closeout/SKILL.md")

TEXT_TARGETS = [
    HANDOFF_ROOT / "00_START_HERE_FOR_AI.md",
    HANDOFF_ROOT / "AI_ONE_PAGE_BRIEF.md",
    HANDOFF_ROOT / "CURRENT_STATUS.md",
    HANDOFF_ROOT / "HANDOFF_PROMPT.md",
    HANDOFF_ROOT / "LAND_MODULES.md",
    HANDOFF_ROOT / "SKILL_INDEX.md",
    HANDOFF_ROOT / "SYSTEM_INDEX.md",
    PROJECT_ROOT / "README.md",
    PROJECT_ROOT / "docs" / "system_current_state.md",
    PROJECT_ROOT / "docs" / "data_architecture.md",
    PROJECT_ROOT / "docs" / "PROJECT_RULES.md",
    PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md",
    PROJECT_ROOT / "docs" / "development_rules.md",
    LAND_MASTER_OUTPUT_SKILL,
    FOUNDI_TRANSCRIPT_SKILL,
    REALPRICE_MATCH_SKILL,
    REALPRICE_UPDATE_SKILL,
    WARROOM_EXPORT_SKILL,
    DB_ROUTING_SKILL,
    PROJECT_ROOT / "scripts" / "process_land_transcripts.py",
    PROJECT_ROOT / "scripts" / "update_excel_realprice.py",
    PROJECT_ROOT / "scripts" / "export_realprice_transcript_workorder.py",
    PROJECT_ROOT / "scripts" / "import_realprice_transcript_decisions.py",
    PROJECT_ROOT / "scripts" / "validate_realprice_transcript_workorder.py",
    PROJECT_ROOT / "scripts" / "telegram_query_bot.py",
    PROJECT_ROOT / "scripts" / "query_unified.py",
    DESKTOP_AI_TOOL_DIR / "產生實價電傳決策清單.command",
    DESKTOP_HUMAN_DIR / "處理說明" / "README_人工處理流程.txt",
]

REQUIRED_PATTERNS = [
    ("AI entry points to one-page brief", HANDOFF_ROOT / "00_START_HERE_FOR_AI.md", r"AI_ONE_PAGE_BRIEF\.md"),
    ("human queue path", HANDOFF_ROOT / "AI_ONE_PAGE_BRIEF.md", r"人工資料處理區/待人工處理"),
    ("completed queue path", HANDOFF_ROOT / "AI_ONE_PAGE_BRIEF.md", r"處理完成AI處理區"),
    ("single decision column", HANDOFF_ROOT / "AI_ONE_PAGE_BRIEF.md", r"電傳決策"),
    ("current status includes lead query button", HANDOFF_ROOT / "CURRENT_STATUS.md", r"🔎 線索查詢"),
    ("one-page brief includes closeout cleanup rule", HANDOFF_ROOT / "AI_ONE_PAGE_BRIEF.md", r"結束今天 / 結束統整 / 收工.*docs / Skills.*衝突.*過長.*重複.*可合併"),
    ("end-of-day skill includes consolidation review", END_OF_DAY_SKILL, r"Rule / Skill consolidation review"),
    ("system state is index style", PROJECT_ROOT / "docs" / "system_current_state.md", r"本文件只記錄.*現行判斷框架"),
    ("development rules use workbench keyboard", PROJECT_ROOT / "docs" / "development_rules.md", r"LAND 工作台 Reply Keyboard"),
    ("development rules require lead query button", PROJECT_ROOT / "docs" / "development_rules.md", r"🔎 線索查詢"),
    ("decision dropdown values", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"待判斷是否調閱電傳.*要調閱.*不調閱"),
    ("no visible cadastral combined column", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"不放重複的 `地籍`|可見表禁止包含重複的 `地籍`"),
    ("request limit 5 in runbook", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"調閱人數上限=5|硬上限為 5"),
    ("generated workbook validates today's file", DESKTOP_AI_TOOL_DIR / "產生實價電傳決策清單.command", r"date \+%Y%m%d"),
    ("validator limit 5", PROJECT_ROOT / "scripts" / "validate_realprice_transcript_workorder.py", r"MAX_REQUEST_REPRESENTATIVES_PER_LAND = 5"),
    ("export limit 5", PROJECT_ROOT / "scripts" / "export_realprice_transcript_workorder.py", r"MAX_REQUEST_REPRESENTATIVES_PER_LAND = 5"),
    ("brief points to realprice runbook", HANDOFF_ROOT / "AI_ONE_PAGE_BRIEF.md", r"REALPRICE_UPDATE_RUNBOOK\.md"),
    ("same-land original work-row rule in current state", PROJECT_ROOT / "docs" / "system_current_state.md", r"原本同地號人工作業列數"),
    ("same-land original work-row rule in runbook", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"原本同地號人工作業列數"),
    ("same-land original work-row rule in master output skill", LAND_MASTER_OUTPUT_SKILL, r"原本同地號人工作業列數"),
    ("same-land original work-row rule in foundi skill", FOUNDI_TRANSCRIPT_SKILL, r"原本同地號人工作業列數"),
    ("same-land original work-row rule in realprice skill", REALPRICE_MATCH_SKILL, r"原本同地號人工作業列數"),
    ("same-land no single representative in foundi skill", FOUNDI_TRANSCRIPT_SKILL, r"do not collapse the same land key to a single representative"),
    ("returned mail blank means pending", PROJECT_ROOT / "docs" / "system_current_state.md", r"空白即代表待查證"),
    ("hidden address blank means pending", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"空白即代表待查證"),
    ("foundi estimate notes csv documented", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"foundi_estimate_sequence_notes\.csv"),
    ("skill index includes foundi transcript flow", HANDOFF_ROOT / "SKILL_INDEX.md", r"land-foundi-transcript-flow"),
    ("skill index includes index-first", HANDOFF_ROOT / "SKILL_INDEX.md", r"land-index-first"),
    ("current Excel rules are canonical", PROJECT_ROOT / "docs" / "development_rules.md", r"目前正式人工工作簿.*最新規則"),
    ("reference realprice hits are actionable", PROJECT_ROOT / "docs" / "system_current_state.md", r"實價備查命中.*電傳決策"),
    ("reference realprice hits are not read-only", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"實價備查命中.*電傳決策"),
    ("project rules use transcript workorder entry", PROJECT_ROOT / "docs" / "PROJECT_RULES.md", r"export_realprice_transcript_workorder\.py.*正式入口"),
    ("data architecture includes human workbooks", PROJECT_ROOT / "docs" / "data_architecture.md", r"人工實價電傳決策工作簿"),
    ("master output skill uses current transcript-decision workbook", LAND_MASTER_OUTPUT_SKILL, r"實價登錄命中主清冊_電傳決策.*current action queue"),
    ("realprice update skill uses transcript-decision workbook", REALPRICE_UPDATE_SKILL, r"transcript-decision workbook"),
    ("land modules use transcript workorder entry", HANDOFF_ROOT / "LAND_MODULES.md", r"export_realprice_transcript_workorder\.py.*正式"),
    ("runbook mentions active latest sequence exclusion", PROJECT_ROOT / "docs" / "REALPRICE_UPDATE_RUNBOOK.md", r"active 最新登記次序高於已解析電傳舊次序"),
    ("warroom skill is scoped to war-room output", WARROOM_EXPORT_SKILL, r"War-room formal delivery files are the narrow exception"),
]

STALE_PATTERNS = [
    ("old request limit text", r"調閱人數上限.?[=:： ]?3|超過3人|已達3筆|上限排除.*3筆|more than 3 transcript"),
    ("old one-person same-land representative rule", r"先抓目前最新登記次序\s*1\s*人|選最新數字登記次序的\s*1\s*人|最新登記次序的\s*1\s*人作|chooses one current"),
    ("foundi same-land collapsed to one representative", r"use one latest-registration-sequence representative per same land key"),
    ("returned-mail dropdown keeps pending option", r"信件退回[^。\n]{0,80}(?:下拉|保留)[^。\n]{0,80}地址已確認[、，][^。\n]{0,20}地址待查證"),
    ("hidden-address rows promoted to first page", r"(?<!不)升到第一頁|(?<!不)放到第一頁|拉到第一頁"),
    ("generic final Excel always routed to ultimate folder", r"正式輸出 Excel 一律進\s*`?終極版"),
    ("old war-room subfolder routing", r"終極版/(?:實價命中|調閱名單|每月快照)"),
    ("reference realprice hits marked read-only", r"實價備查型[^。\n]{0,80}(?:不人工調閱|只讀備查)|實價備查型_實價命中檢視[^。\n]{0,20}只讀備查"),
    ("realprice alert as official human workorder entry", r"realprice_alert\.py`?\s*[（(]?(?![^。\n]{0,60}(?:不作|不再作|legacy))[^。\n]{0,40}(?:正式人工清單入口|正式人工作業|實價命中人工)"),
    ("hard-coded current workorder in command", r"產生實價電傳決策清單\.command[\s\S]*20260601\.xlsx"),
    ("human workorders routed to output", r"人工作業 XLSX (?:會同步|放桌面|放到|應放)\s*`?/Users/xiaomingyang/Desktop/excel土地資料維護/output"),
    ("visible duplicate cadastral column allowed", r"(?:可見|第一頁)[^。\n]*(?:應|要|需)[^。\n]*(?:顯示|放)[^。\n]*`地籍`[^。\n]*合併欄"),
    ("Excel as primary data", r"以 Excel 為主資料庫|Excel 是主資料庫|MASTER Excel 是正式資料"),
    ("write master Excel rows", r"應寫.*老蕭LAND_MASTER\.xlsx|應更新.*老蕭LAND_MASTER\.xlsx"),
    ("deleted old rule docs referenced", r"PROJECT_IMPROVEMENT_ROADMAP|DAILY_SUMMARY_2026|SYSTEM_RUNBOOK|external_handoffs|AUTO_UPDATE_SETUP|CSV_HISTORY_IMPORT_PLAN|MAINTENANCE_SOP|MONTHLY_UPDATE_FLOW|NGROK_STABLE_DOMAIN_PLAN|ai_bootstrap|LAND_INTEL_DB_AUDIT|PIPELINE_SOP|land_master_schema_v1|WINDOWS_CLAUDE_FIND_PHONE_0981002233|WINDOWS_HOUSEPRO_DERIVED_EXPORT_SPEC|apply_land_section_normalize|apply_subsection_normalize|apply_restore_from_gt|dryrun_restore_from_gt|apply_postal_fix|clean_excel_master|check_land_master_quality|make_official_master|fill_declared_land_value|apply_master_ui_spec|query_housepro_active\\.py|build_housepro_active\\.py|migration_realprice_report_runs|realprice_report_runs|land_master_bot\\.py|identity_workorder_api\\.py|generate_identity_workorders\\.py|import_identity_verification_results\\.py|telegram_query_via_local_api|identity_workorder_(?:callback|daily_summary|delegation|import|xinlin76)|apply_verified_identity_results\\.py|apply_verified_identity_to_land_master\\.py|cleanup_identity_test_data\\.py|ALLOW_RAW_IDENTITY_APPLY|telegram_query_api\\.py|start_public_tunnel\\.sh|PUBLIC_TUNNEL_PROVIDER|NGROK_DOMAIN|localtunnel|loca\\.lt|tag_location_groups_20260602|fix_location_tag_.*20260602|fix_haifangcuo_expropriated_20260602|fix_yilan_hsr_xinwen_20260602|rename_airport_phase1_tag_20260602|tag_(?:archived_airport_phase1_puding_podu|kankxia_remainder_expropriated|taishan_old_sections_expropriated|lk_realprice_reference)|migrate_dev_zone_tags|apply_user_confirmed_replot_remeasure_reasons|revert_unverified_user_confirmed_reasons|sample_masked_surname_identity_match|test_masked_identity_household_fallback|apply_protected_master_missing_inserts|dryrun_master_import_impact|audit_master_duplicate_inventory|apply_protected_import_cadastral_key_fixes|apply_official_old_new_landno_match_notes|archive_official_old_new_matched_old_parcels|migration_crm_manual_overrides|batch_city_report|send_telegram_report|export_report\\.py|classify_duplicates|update_realprice\\.py|apply_cadastral_location_fixes|dryrun_recompute_land_master_event_keys|diagnose_unjudged_land_value_gaps|export_reference_realprice_hits"),
    ("old realprice alert workflow referenced", r"realprice_alert\.py|實價提醒報表"),
    ("completed Windows phone task referenced", r"Mac 端目前查不到電話 `?0981002233|Windows Claude 任務：找 0981002233"),
    ("legacy Excel env bypass referenced", r"ALLOW_LEGACY_EXCEL|require_legacy_opt_in"),
    ("legacy Telegram fuzzy runtime code", r"build_fuzzy_pages|handle_fuzzy_query|get_fuzzy_candidates|record_crm_manual_override|_FUZZY_CONTEXT|def fuzzy_mode_message|def relatives_mode_message|def case_mode_message|def _handle_fuzzy_manual_override|def _handle_relatives_query|def _handle_case_query"),
    ("current status missing lead query in workbench", r"工作台.*(?:只包含|只有)[^。\n]*(?:地主查詢|實價|新聞)(?![^。\n]*線索查詢)"),
    ("old inline keyboard as main menu", r"主選單（/start Inline Keyboard）|正式主入口.*INLINE_KEYBOARD_START"),
    ("old realprice schedule single backup day", r"每月 2 / 12 / 22(?: 08:30)?(?: 執行| 旬更入口)"),
]

WORKBOOK_DIRS = [
    DESKTOP_HUMAN_DIR / "待人工處理",
    DESKTOP_HUMAN_DIR / "處理完成AI處理區",
    Path("/Users/xiaomingyang/Desktop/excel土地資料維護/最新完成版"),
]

DELETED_PATHS = [
    PROJECT_ROOT / "scripts" / "realprice_alert.py",
    HANDOFF_ROOT / "SYSTEM_RUNBOOK.md",
    HANDOFF_ROOT / "external_handoffs",
    HANDOFF_ROOT / "PROJECT_IMPROVEMENT_ROADMAP.md",
    HANDOFF_ROOT / "DAILY_SUMMARY_2026-05-28.md",
    HANDOFF_ROOT / "DAILY_SUMMARY_2026-05-29.md",
    HANDOFF_ROOT / "WINDOWS_CLAUDE_FIND_PHONE_0981002233.md",
    HANDOFF_ROOT / "WINDOWS_HOUSEPRO_DERIVED_EXPORT_SPEC.md",
    PROJECT_ROOT / "docs" / "AUTO_UPDATE_SETUP.md",
    PROJECT_ROOT / "docs" / "CSV_HISTORY_IMPORT_PLAN.md",
    PROJECT_ROOT / "docs" / "MAINTENANCE_SOP.md",
    PROJECT_ROOT / "docs" / "MONTHLY_UPDATE_FLOW.md",
    PROJECT_ROOT / "docs" / "NGROK_STABLE_DOMAIN_PLAN.md",
    PROJECT_ROOT / "docs" / "ai_bootstrap.md",
    PROJECT_ROOT / "docs" / "LAND_INTEL_DB_AUDIT.md",
    PROJECT_ROOT / "docs" / "PIPELINE_SOP.md",
    PROJECT_ROOT / "docs" / "land_master_schema_v1.md",
    PROJECT_ROOT / "scripts" / "apply_land_section_normalize.py",
    PROJECT_ROOT / "scripts" / "apply_subsection_normalize.py",
    PROJECT_ROOT / "scripts" / "apply_restore_from_gt.py",
    PROJECT_ROOT / "scripts" / "dryrun_restore_from_gt.py",
    PROJECT_ROOT / "scripts" / "apply_postal_fix.py",
    PROJECT_ROOT / "scripts" / "clean_excel_master.py",
    PROJECT_ROOT / "scripts" / "check_land_master_quality.py",
    PROJECT_ROOT / "scripts" / "make_official_master.py",
    PROJECT_ROOT / "scripts" / "fill_declared_land_value.py",
    PROJECT_ROOT / "scripts" / "apply_master_ui_spec.py",
    PROJECT_ROOT / "scripts" / "query_housepro_active.py",
    PROJECT_ROOT / "scripts" / "build_housepro_active.py",
    PROJECT_ROOT / "scripts" / "migration_realprice_report_runs.py",
    PROJECT_ROOT / "scripts" / "land_master_bot.py",
    PROJECT_ROOT / "scripts" / "identity_workorder_api.py",
    PROJECT_ROOT / "scripts" / "generate_identity_workorders.py",
    PROJECT_ROOT / "scripts" / "import_identity_verification_results.py",
    PROJECT_ROOT / "workflows" / "telegram_query_via_local_api.json",
    PROJECT_ROOT / "workflows" / "identity_workorder_callback_template.json",
    PROJECT_ROOT / "workflows" / "identity_workorder_daily_summary_template.json",
    PROJECT_ROOT / "workflows" / "identity_workorder_delegation_template.json",
    PROJECT_ROOT / "workflows" / "identity_workorder_import_test.json",
    PROJECT_ROOT / "workflows" / "identity_workorder_xinlin76_test.json",
    PROJECT_ROOT / "scripts" / "apply_verified_identity_results.py",
    PROJECT_ROOT / "scripts" / "apply_verified_identity_to_land_master.py",
    PROJECT_ROOT / "scripts" / "cleanup_identity_test_data.py",
    PROJECT_ROOT / "scripts" / "telegram_query_api.py",
    PROJECT_ROOT / "scripts" / "start_public_tunnel.sh",
    PROJECT_ROOT / "scripts" / "fix_haifangcuo_expropriated_20260602.py",
    PROJECT_ROOT / "scripts" / "fix_location_tag_misclassified_20260602.py",
    PROJECT_ROOT / "scripts" / "fix_location_tag_overlap_20260602.py",
    PROJECT_ROOT / "scripts" / "fix_location_tag_remaining_overlap_20260602.py",
    PROJECT_ROOT / "scripts" / "fix_yilan_hsr_xinwen_20260602.py",
    PROJECT_ROOT / "scripts" / "rename_airport_phase1_tag_20260602.py",
    PROJECT_ROOT / "scripts" / "tag_archived_airport_phase1_puding_podu_20260602.py",
    PROJECT_ROOT / "scripts" / "tag_kankxia_remainder_expropriated_20260602.py",
    PROJECT_ROOT / "scripts" / "tag_lk_realprice_reference.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_b.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_c.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_d.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_e.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_f.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_g.py",
    PROJECT_ROOT / "scripts" / "tag_location_groups_20260602_h.py",
    PROJECT_ROOT / "scripts" / "tag_taishan_old_sections_expropriated_20260602.py",
    PROJECT_ROOT / "scripts" / "apply_user_confirmed_replot_remeasure_reasons.py",
    PROJECT_ROOT / "scripts" / "revert_unverified_user_confirmed_reasons.py",
    PROJECT_ROOT / "scripts" / "sample_masked_surname_identity_match.py",
    PROJECT_ROOT / "scripts" / "test_masked_identity_household_fallback.py",
    PROJECT_ROOT / "scripts" / "apply_protected_master_missing_inserts.py",
    PROJECT_ROOT / "scripts" / "dryrun_master_import_impact.py",
    PROJECT_ROOT / "scripts" / "audit_master_duplicate_inventory.py",
    PROJECT_ROOT / "scripts" / "apply_protected_import_cadastral_key_fixes.py",
    PROJECT_ROOT / "scripts" / "apply_official_old_new_landno_match_notes.py",
    PROJECT_ROOT / "scripts" / "archive_official_old_new_matched_old_parcels.py",
    PROJECT_ROOT / "scripts" / "migration_crm_manual_overrides.py",
    PROJECT_ROOT / "scripts" / "batch_city_report.py",
    PROJECT_ROOT / "scripts" / "send_telegram_report.py",
    PROJECT_ROOT / "scripts" / "export_report.py",
    PROJECT_ROOT / "scripts" / "classify_duplicates.py",
    PROJECT_ROOT / "scripts" / "update_realprice.py",
    PROJECT_ROOT / "scripts" / "migrate_dev_zone_tags.py",
    PROJECT_ROOT / "scripts" / "apply_cadastral_location_fixes.py",
    PROJECT_ROOT / "scripts" / "dryrun_recompute_land_master_event_keys.py",
    PROJECT_ROOT / "scripts" / "diagnose_unjudged_land_value_gaps.py",
    PROJECT_ROOT / "scripts" / "export_reference_realprice_hits.py",
]


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""


def audit_text() -> list[str]:
    issues: list[str] = []
    for path in DELETED_PATHS:
        if path.exists():
            issues.append(f"deleted obsolete file still exists: {path}")

    for label, path, pattern in REQUIRED_PATTERNS:
        if not path.exists():
            issues.append(f"missing required file for {label}: {path}")
            continue
        if not re.search(pattern, read_text(path), re.S):
            issues.append(f"missing required rule: {label} in {path}")

    max_line_counts = {
        HANDOFF_ROOT / "CURRENT_STATUS.md": 120,
        PROJECT_ROOT / "docs" / "system_current_state.md": 180,
        Path("/Users/xiaomingyang/.codex/skills/land-identity-resolution/SKILL.md"): 120,
        Path("/Users/xiaomingyang/.codex/skills/telegram-unified-query/SKILL.md"): 120,
    }
    for path, max_lines in max_line_counts.items():
        if not path.exists():
            continue
        line_count = len(read_text(path).splitlines())
        if line_count > max_lines:
            issues.append(f"current-rule file too long: {path} has {line_count} lines > {max_lines}")

    for path in TEXT_TARGETS:
        if not path.exists():
            continue
        text = read_text(path)
        for label, pattern in STALE_PATTERNS:
            if re.search(pattern, text, re.S):
                issues.append(f"stale pattern ({label}) in {path}")
    return issues


def audit_workbooks() -> list[str]:
    issues: list[str] = []
    for folder in WORKBOOK_DIRS:
        if not folder.exists():
            continue
        for path in folder.glob("*.xlsx"):
            if path.name.startswith("~$"):
                continue
            with ZipFile(path) as archive:
                bad = archive.testzip()
                if bad:
                    issues.append(f"corrupt workbook {path}: {bad}")
                if any(name.startswith("xl/tables/") for name in archive.namelist()):
                    issues.append(f"workbook uses Excel Table XML (may trigger repair): {path}")
    return issues


def main() -> int:
    issues = audit_text() + audit_workbooks()
    if issues:
        print("[FAIL] handoff/excel consistency audit")
        for issue in issues:
            print(f"- {issue}")
        return 1
    print("[PASS] handoff/excel consistency audit")
    print(f"text_files_checked={sum(1 for p in TEXT_TARGETS if p.exists())}")
    print(f"workbook_dirs_checked={sum(1 for p in WORKBOOK_DIRS if p.exists())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
