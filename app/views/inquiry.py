"""F4 담당자용 조회·응대 가이드·문의 이력."""
from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select

from ..extensions import db
from ..models import Employee, Inquiry, PayPeriod
from ..services import clients as CL
from ..services import summary as S
from ..services.engine import latest_run, previous_period
from . import log_access, roles_required

bp = Blueprint("inquiry", __name__)
INQ_TYPES = ["급여 감소 사유", "급여 증가 사유", "공제 항목", "수당 누락", "결근·근태", "상여·성과급", "기타"]
CHANNELS = ["전화", "메신저", "이메일", "QR폼", "방문"]


def mask_birth(b):
    return f"{b[:4]}-**-**" if b else "-"


@bp.route("/inquiry/search")
@roles_required("AGENT", "REVIEWER")
def search():
    q = request.args.get("q", "").strip()
    ps = S.periods()
    label = request.args.get("period")
    period = (S.period_by_label(label) if label else None) or S.latest_analyzed_period() or (ps[-1] if ps else None)
    cur = CL.current_client(current_user)
    scope = CL.scope_for(cur.code if cur else None)
    results = [e for e in S.search_employees(q) if scope is None or e.emp_no in scope] if q else []
    cards = [S.employee_issues(e, period) for e in results[:30]] if period else []
    for c in cards:
        if c.get("has_data"):
            log_access(c["emp"].emp_no, f"이슈 검색 {period.label}")
    cards.sort(key=lambda c: (not c.get("urgent"), -len(c.get("anomalies") or []), c["emp"].name))
    similar = S.similar_employees(q) if q and not results else []
    return render_template("inquiry_search.html", q=q, cards=cards, total=len(results), similar=similar,
                           period=period, periods=ps, cause_names=S.CAUSE_NAMES, rules=S.rules_map(),
                           client_names=_client_names(), cur=cur)


@bp.route("/inquiry/<emp_no>")
@roles_required("AGENT", "REVIEWER")
def detail(emp_no):
    emp = db.session.get(Employee, emp_no) or abort(404)
    ps = S.periods()
    label = request.args.get("period")
    period = S.period_by_label(label) if label else (S.latest_confirmed_period() or (ps[-1] if ps else None))
    if not period:
        flash("조회할 급여 데이터가 없습니다.", "error")
        return redirect(url_for("inquiry.search"))
    run = latest_run(period.id)
    prev = run.prev_period if run else previous_period(period)
    d = S.employee_period_detail(emp_no, period, prev)
    log_access(emp_no, f"담당자 조회 {period.label}")
    if d:
        d["confirmed"] = CL.is_confirmed(period.id, emp.client_code)
    guide = S.agent_guide(d, period, prev, emp) if d else None
    history = db.session.scalars(select(Inquiry).where(Inquiry.emp_no == emp_no).order_by(Inquiry.id.desc())).all()
    pmap = {p.id: p for p in ps}
    return render_template("inquiry_detail.html", emp=emp, period=period, prev=prev, periods=ps, d=d, run=run,
                           guide=guide, history=history, pmap=pmap, birth=mask_birth(emp.birth_date),
                           confirmed=CL.is_confirmed(period.id, emp.client_code), trend=S.net_trend(emp_no, period),
                           types=INQ_TYPES, channels=CHANNELS, cause_names=S.CAUSE_NAMES)


@bp.route("/inquiries", methods=["GET", "POST"])
@roles_required("AGENT", "REVIEWER")
def inquiries():
    if request.method == "POST":
        emp_no = request.form.get("emp_no")
        if not db.session.get(Employee, emp_no):
            abort(400)
        period = S.period_by_label(request.form.get("period"))
        status = request.form.get("status") or "접수"
        db.session.add(Inquiry(emp_no=emp_no, period_id=period.id if period else None,
                               channel=request.form.get("channel"), type=request.form.get("type"),
                               question=request.form.get("question", "").strip(),
                               answer=request.form.get("answer", "").strip(), status=status,
                               agent_name=current_user.name,
                               closed_at=datetime.now() if status == "답변완료" else None))
        db.session.commit()
        flash("문의 이력을 저장했습니다.", "success")
        return redirect(request.referrer or url_for("inquiry.inquiries"))
    status = request.args.get("status", "")
    cur = CL.current_client(current_user)
    scope = CL.scope_for(cur.code if cur else None)
    q = select(Inquiry).order_by(Inquiry.id.desc())
    if scope is not None:
        q = q.where(Inquiry.emp_no.in_(scope))
    if status:
        q = q.where(Inquiry.status == status)
    rows = db.session.scalars(q.limit(300)).all()
    emps = {e.emp_no: e for e in db.session.scalars(select(Employee))}
    pmap = {p.id: p for p in db.session.scalars(select(PayPeriod))}
    return render_template("inquiries.html", rows=rows, emps=emps, pmap=pmap, stats=S.inquiry_stats(scope),
                           status=status, types=INQ_TYPES)


@bp.route("/inquiries/<int:iid>", methods=["POST"])
@roles_required("AGENT", "REVIEWER")
def update(iid):
    i = db.session.get(Inquiry, iid) or abort(404)
    i.answer = request.form.get("answer", i.answer)
    i.status = request.form.get("status", i.status)
    i.agent_name = current_user.name
    if i.status == "답변완료" and not i.closed_at:
        i.closed_at = datetime.now()
    db.session.commit()
    flash(f"문의 #{i.id}를 '{i.status}'(으)로 저장했습니다.", "success")
    return redirect(request.referrer or url_for("inquiry.inquiries"))


def _client_names():
    from ..models import Client
    return {c.code: c.name for c in db.session.scalars(select(Client))}
