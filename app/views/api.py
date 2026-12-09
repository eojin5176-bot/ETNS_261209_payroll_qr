"""PRD 7장 내부 REST API (JSON). 로그인 세션 필요, POST는 X-CSRFToken 헤더 필요."""
from flask import Blueprint, abort, jsonify, request
from flask_login import current_user
from sqlalchemy import select

from ..extensions import db
from ..models import Anomaly, Employee, Variance
from ..services import summary as S
from ..services.engine import latest_run, previous_period, run_analysis
from . import log_access, roles_required

bp = Blueprint("api", __name__, url_prefix="/api")


@bp.route("/periods")
@roles_required("AGENT", "REVIEWER")
def periods():
    return jsonify([dict(label=p.label, status=p.status) for p in S.periods()])


@bp.route("/analysis/run", methods=["POST"])
@roles_required("ADMIN")
def analysis_run():
    body = request.get_json(silent=True) or {}
    period, prev = S.period_by_label(body.get("period")), S.period_by_label(body.get("prev_period"))
    if not period:
        abort(400)
    prev = prev or previous_period(period)
    try:
        res = run_analysis(period.id, prev.id, current_user.login_id)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    res["by_rule"] = dict(res["by_rule"])
    return jsonify(res)


@bp.route("/analysis/<label>/summary")
@roles_required("REVIEWER")
def analysis_summary(label):
    period = S.period_by_label(label) or abort(404)
    run = latest_run(period.id) or abort(404)
    return jsonify(S.analysis_summary(period, run.prev_period))


@bp.route("/analysis/<label>/variances")
@roles_required("REVIEWER")
def variances(label):
    period = S.period_by_label(label) or abort(404)
    q = select(Variance).where(Variance.period_id == period.id, Variance.diff != 0)
    if request.args.get("emp_no"):
        q = q.where(Variance.emp_no == request.args["emp_no"])
    if request.args.get("major") == "1":
        q = q.where(Variance.is_major.is_(True))
    return jsonify([dict(emp_no=v.emp_no, item=v.item_code, prev=v.prev_amount, curr=v.curr_amount, diff=v.diff,
                         rate=v.diff_rate, tag=v.tag, major=v.is_major) for v in db.session.scalars(q.limit(5000))])


@bp.route("/analysis/<label>/anomalies")
@roles_required("REVIEWER")
def anomalies(label):
    period = S.period_by_label(label) or abort(404)
    q = select(Anomaly).where(Anomaly.period_id == period.id)
    for k in ("severity", "rule_code", "status", "emp_no"):
        if request.args.get(k):
            q = q.where(getattr(Anomaly, k) == request.args[k])
    return jsonify([dict(id=a.id, emp_no=a.emp_no, rule=a.rule_code, category=a.category, severity=a.severity,
                         detail=a.detail, status=a.status, comment=a.comment) for a in db.session.scalars(q)])


@bp.route("/employees/search")
@roles_required("AGENT", "REVIEWER")
def search():
    return jsonify([dict(emp_no=e.emp_no, name=e.name, division=e.division, team=e.team, grade=e.grade)
                    for e in S.search_employees(request.args.get("q", ""))])


@bp.route("/employees/<emp_no>/summary")
@roles_required("AGENT", "REVIEWER")
def employee_summary(emp_no):
    emp = db.session.get(Employee, emp_no) or abort(404)
    period = S.period_by_label(request.args.get("period", "")) or S.latest_confirmed_period() or S.periods()[-1]
    run = latest_run(period.id)
    prev = run.prev_period if run else previous_period(period)
    d = S.employee_period_detail(emp_no, period, prev) or abort(404)
    log_access(emp_no, f"API 조회 {period.label}")
    g = S.agent_guide(d, period, prev, emp)
    return jsonify(emp_no=emp_no, name=emp.name, period=period.label, prev_period=prev.label if prev else None,
                   net=d["snap"].net_pay, net_diff=g["net_diff"],
                   lines=[{k: v for k, v in ln.items() if k in ("code", "name", "prev", "cur", "diff")}
                          for ln in d["lines"]],
                   causes=[dict(code=c.cause_code, effect=c.amount_effect, message=c.message) for c in d["causes"]],
                   guide=dict(headline=g["headline"], checks=g["checks"], follow_up=g["follows"],
                              blocked=g["blocked"]))


@bp.route("/inquiries/stats")
@roles_required("AGENT", "REVIEWER")
def inquiry_stats():
    return jsonify(S.inquiry_stats())
