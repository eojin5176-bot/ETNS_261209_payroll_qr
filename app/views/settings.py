"""S12 설정 — 탐지 규칙, 항목 설명, 원인·응대 문구."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from ..extensions import db
from ..models import CauseTemplate, DetectRule, PayItem
from ..services.engine import render_tpl
from . import roles_required

bp = Blueprint("settings", __name__, url_prefix="/settings")


@bp.route("/")
@roles_required("ADMIN")
def index():
    return redirect(url_for("settings.rules"))


@bp.route("/rules", methods=["GET", "POST"])
@roles_required("ADMIN")
def rules():
    rows = db.session.scalars(select(DetectRule).order_by(DetectRule.code)).all()
    if request.method == "POST":
        from flask_login import current_user

        from ..services.ops import log_change
        snap = {r.code: (r.enabled, r.threshold, r.severity) for r in rows}
        for r in rows:
            r.enabled = request.form.get(f"enabled_{r.code}") == "on"
            if r.code in ("D01", "D02", "A01", "A02") and not r.enabled:
                r.enabled = True  # 기본 무결성 규칙은 끌 수 없음
            t = request.form.get(f"threshold_{r.code}", "").strip()
            if t:
                try:
                    r.threshold = float(t)
                except ValueError:
                    flash(f"{r.code} 기준값은 숫자로 입력해 주세요.", "error")
                    return redirect(url_for("settings.rules"))
            if r.severity and request.form.get(f"severity_{r.code}") in ("높음", "중간", "낮음"):
                r.severity = request.form.get(f"severity_{r.code}")
        txt = lambda e, t, s: f"{'켜짐' if e else '꺼짐'} · 기준값 {'-' if t is None else f'{t:g}'} · 심각도 {s or '-'}"
        for r in rows:
            if snap[r.code] != (r.enabled, r.threshold, r.severity):
                log_change("탐지 규칙", f"{r.code} {r.name}", "수정", txt(*snap[r.code]),
                           txt(r.enabled, r.threshold, r.severity), user=current_user.name)
        db.session.commit()
        flash("탐지 규칙을 저장했습니다. 다음 분석 실행부터 반영됩니다. (변경 이력에 기록)", "success")
        return redirect(url_for("settings.rules"))
    return render_template("settings_rules.html", rows=rows, tab="rules")


@bp.route("/items", methods=["GET", "POST"])
@roles_required("ADMIN")
def items():
    rows = db.session.scalars(select(PayItem).order_by(PayItem.sort_order)).all()
    if request.method == "POST":
        from flask_login import current_user

        from ..services.ops import log_change
        it = db.session.get(PayItem, request.form.get("code")) or abort(404)
        before = f"{it.easy_desc or ''} / 계산: {it.formula_desc or ''}"
        it.easy_desc = request.form.get("easy_desc", "").strip()
        it.formula_desc = request.form.get("formula_desc", "").strip()
        after = f"{it.easy_desc} / 계산: {it.formula_desc}"
        if before != after:
            log_change("급여 항목 설명", it.name, "수정", before, after, user=current_user.name)
        db.session.commit()
        flash(f"'{it.name}' 설명을 저장했습니다.", "success")
        return redirect(url_for("settings.items") + f"#{it.code}")
    return render_template("settings_items.html", rows=rows, tab="items")


SAMPLE_CTX = dict(month=11, prev_h=7, curr_h=15, diff=210000, days=1, dates="(11/14)", amount=120000,
                  prev_amount=0, prev_days=0, name="추석 상여", perf_grade="A", change="과장→차장 승진",
                  items="기본급 50,000원")


@bp.route("/templates", methods=["GET", "POST"])
@roles_required("ADMIN")
def templates():
    rows = db.session.scalars(select(CauseTemplate).order_by(CauseTemplate.cause_code)).all()
    if request.method == "POST":
        t = db.session.get(CauseTemplate, request.form.get("cause_code")) or abort(404)
        for f in ("employee_msg_tpl", "agent_script_tpl", "check_points", "follow_up"):
            setattr(t, f, request.form.get(f, "").strip())
        db.session.commit()
        flash(f"{t.cause_code} 문구를 저장했습니다. 다음 분석 실행부터 반영됩니다.", "success")
        return redirect(url_for("settings.templates") + f"#{t.cause_code}")
    previews = {t.cause_code: (render_tpl(t.employee_msg_tpl, **SAMPLE_CTX),
                               render_tpl(t.agent_script_tpl, **SAMPLE_CTX)) for t in rows}
    return render_template("settings_templates.html", rows=rows, previews=previews, tab="templates")


@bp.route("/clients", methods=["GET", "POST"])
@roles_required("ADMIN")
def clients():
    """고객사 추가와 담당자 배정."""
    from sqlalchemy import func

    from ..models import Client, Employee, User, UserClient
    from ..services.clients import next_code
    users = db.session.scalars(select(User).where(User.active.is_(True)).order_by(User.role, User.name)).all()
    if request.method == "POST":
        act = request.form.get("action")
        if act == "add":
            name = (request.form.get("name") or "").strip()
            if not name or len(name) > 60:
                flash("고객사 이름을 1~60자로 입력해 주세요.", "error")
            elif db.session.scalar(select(Client).where(Client.name == name)):
                flash("이미 있는 고객사입니다.", "error")
            else:
                c = Client(code=next_code(), name=name)
                db.session.add(c)
                db.session.flush()
                for u in users:  # 추가한 사람(관리자)에게 바로 배정
                    if request.form.get(f"u_{u.id}") == "on":
                        db.session.add(UserClient(user_id=u.id, client_code=c.code))
                db.session.commit()
                flash(f"고객사 '{name}'을(를) 추가했습니다. 직원 데이터는 이 기업을 선택한 뒤 '데이터 업로드'에서 올리세요.", "success")
        elif act == "assign":
            code = request.form.get("code")
            if db.session.get(Client, code):
                db.session.query(UserClient).filter(UserClient.client_code == code).delete()
                for u in users:
                    if request.form.get(f"u_{u.id}") == "on":
                        db.session.add(UserClient(user_id=u.id, client_code=code))
                db.session.commit()
                flash("담당자 배정을 저장했습니다.", "success")
        return redirect(url_for("settings.clients"))
    rows = []
    counts = dict(db.session.execute(select(Employee.client_code, func.count()).group_by(Employee.client_code)).all())
    for c in db.session.scalars(select(Client).order_by(Client.name)):
        assigned = set(db.session.scalars(select(UserClient.user_id).where(UserClient.client_code == c.code)))
        rows.append(dict(client=c, emps=counts.get(c.code, 0), assigned=assigned))
    return render_template("settings_clients.html", rows=rows, users=users, tab="clients")
