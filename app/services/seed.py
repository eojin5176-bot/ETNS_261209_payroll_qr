"""초기 데이터(항목 사전·탐지 규칙·원인 문구) 적재 — seeds/*.csv."""
import csv

from flask import current_app

from ..extensions import db
from ..models import CauseTemplate, DetectRule, PayItem


def _rows(name):
    path = current_app.config["BASE_DIR"] / "seeds" / name
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def seed_master(overwrite=False):
    """비어 있는 항목만 채운다 (overwrite=True면 CSV 값으로 덮어씀)."""
    n = 0
    for r in _rows("pay_item_master.csv"):
        obj = db.session.get(PayItem, r["code"])
        if obj and not overwrite:
            continue
        obj = obj or PayItem(code=r["code"])
        obj.name, obj.category = r["name"], r["category"]
        obj.is_taxable = r["is_taxable"] == "1"
        obj.sort_order = int(r["sort_order"])
        obj.source_column, obj.easy_desc, obj.formula_desc = r["source_column"], r["easy_desc"], r["formula_desc"]
        db.session.add(obj)
        n += 1
    for r in _rows("detect_rules.csv"):
        obj = db.session.get(DetectRule, r["code"])
        if obj and not overwrite:
            continue
        obj = obj or DetectRule(code=r["code"])
        obj.category, obj.name, obj.severity = r["category"], r["name"], r["severity"]
        obj.threshold = float(r["threshold"]) if r["threshold"] else None
        obj.enabled = r["enabled"] == "1"
        obj.note = r["note"] or None
        db.session.add(obj)
        n += 1
    for r in _rows("cause_templates.csv"):
        obj = db.session.get(CauseTemplate, r["cause_code"])
        if obj and not overwrite:
            continue
        obj = obj or CauseTemplate(cause_code=r["cause_code"])
        obj.name = r["name"]
        obj.employee_msg_tpl, obj.agent_script_tpl = r["employee_msg_tpl"], r["agent_script_tpl"]
        obj.check_points, obj.follow_up = r["check_points"], r["follow_up"]
        db.session.add(obj)
        n += 1
    db.session.commit()
    return n
