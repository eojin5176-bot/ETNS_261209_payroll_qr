import json
from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, session, url_for
from flask_login import current_user
from sqlalchemy import func, select

from ..extensions import db
from ..models import Anomaly, AuditReport, Cause, Client, PayPeriod, PayrollSnapshot, ReportHistory
from ..services import clients as CL
from ..services import summary as S
from ..services.engine import latest_run
from ..services.report import build_excel, report_path, save_report
from . import roles_required

bp = Blueprint("reports", __name__, url_prefix="/reports")


def _hist(report, action, comment=None):
    db.session.add(ReportHistory(report_id=report.id, action=action, actor=current_user.name, comment=comment))


def _file_path(report):
    return report_path(report)


def _mine(r):
    return r.client_code in {c.code for c in CL.my_clients(current_user)}


@bp.route("/")
@roles_required("ADMIN", "REVIEWER")
def index():
    cur = CL.current_client(current_user)
    code = cur.code if cur else None
    reports = db.session.scalars(select(AuditReport).where(AuditReport.client_code == code)
                                 .order_by(AuditReport.id.desc())).all()
    scope = CL.emp_nos(code) if code else set()
    ps = []
    for p in S.periods():
        if scope and db.session.scalar(select(func.count()).select_from(PayrollSnapshot).where(
                PayrollSnapshot.period_id == p.id, PayrollSnapshot.emp_no.in_(scope))):
            ps.append(dict(p=p, confirmed=CL.is_confirmed(p.id, code)))
    return render_template("reports.html", reports=reports, periods=ps, cur=cur)


@bp.route("/create", methods=["POST"])
@roles_required("ADMIN")
def create():
    period = S.period_by_label(request.form.get("period")) or abort(404)
    run = latest_run(period.id)
    if not run:
        flash("먼저 이 달의 급여 비교·검수를 실행해 주세요.", "error")
        return redirect(url_for("reports.index"))
    cur = CL.current_client(current_user)
    if not cur or CL.is_confirmed(period.id, cur.code):
        flash("이미 확정된 달입니다. 확정 리포트를 확인해 주세요.", "error")
        return redirect(url_for("reports.index"))
    r, _ = save_report(period, run, cur.code, current_user.name)
    db.session.commit()
    flash(f"{cur.name} {period.label_kr} 검수 리포트 v{r.version}를 만들었습니다.", "success")
    return redirect(url_for("reports.view", rid=r.id))


@bp.route("/<int:rid>")
@roles_required("ADMIN", "REVIEWER")
def view(rid):
    r = db.session.get(AuditReport, rid) or abort(404)
    if not _mine(r):
        abort(403)
    if r.client_code != session.get("client"):
        CL.select_client(current_user, r.client_code)
    s = json.loads(r.summary_json)
    prev = db.session.get(PayPeriod, r.prev_period_id)
    scope = CL.scope_for(r.client_code)
    anomalies = [a for a in db.session.scalars(select(Anomaly).where(Anomaly.period_id == r.period_id))
                 if scope is None or a.emp_no in scope]
    anomalies.sort(key=lambda a: (S.SEVERITY_ORDER.get(a.severity, 9), a.rule_code, a.emp_no))
    c99 = [c for c in db.session.scalars(select(Cause).where(Cause.period_id == r.period_id,
                                                              Cause.cause_code == "C99"))
           if scope is None or c.emp_no in scope]
    hist = db.session.scalars(select(ReportHistory).where(ReportHistory.report_id == r.id)
                              .order_by(ReportHistory.id)).all()
    open_high = sum(1 for a in anomalies if a.severity == "높음" and a.status in ("미확인", "확인중", "수정필요"))
    return render_template("report_view.html", r=r, s=s, prev=prev, anomalies=anomalies, c99=c99, hist=hist,
                           rules=S.rules_map(), items=S.item_map(), cause_names=S.CAUSE_NAMES,
                           open_high=open_high, printing=request.args.get("print") == "1",
                           client=db.session.get(Client, r.client_code))


@bp.route("/<int:rid>/action", methods=["POST"])
@roles_required("ADMIN", "REVIEWER")
def action(rid):
    r = db.session.get(AuditReport, rid) or abort(404)
    if not _mine(r):
        abort(403)
    act, comment = request.form.get("action"), request.form.get("comment", "").strip() or None
    if r.status == "확정":
        flash("확정된 리포트는 수정할 수 없습니다. 새 버전을 만들어 주세요.", "error")
    elif act == "request" and current_user.role == "ADMIN" and r.status in ("작성", "반려"):
        r.status = "검토요청"
        _hist(r, "검토요청", comment)
        flash("검토를 요청했습니다.", "success")
    elif act in ("approve", "reject") and current_user.role in ("REVIEWER", "ADMIN") and r.status == "검토요청":
        if act == "reject":
            r.status, r.reviewer_comment = "반려", comment
            _hist(r, "반려", comment)
            flash("리포트를 반려했습니다.", "info")
        else:
            r.status, r.approved_by, r.approved_at, r.reviewer_comment = "확정", current_user.name, datetime.now(), comment
            CL.confirm(r.period, r.client_code, current_user.name, r.approved_at)
            if r.period.status == "확정":
                r.period.confirmed_at, r.period.confirmed_by = r.approved_at, current_user.name
            _hist(r, "승인·확정", comment)
            db.session.flush()
            r.file_path = str(build_excel(r, _file_path(r)))  # 승인자 정보 반영해 다시 저장
            flash(f"{CL.client_name_of_code(r.client_code)} {r.period.label_kr} 리포트를 승인·확정했습니다. "
                  "이제 명세서·QR을 송부할 수 있습니다.", "success")
    else:
        flash("지금 상태에서는 할 수 없는 처리입니다.", "error")
    db.session.commit()
    return redirect(url_for("reports.view", rid=r.id))


@bp.route("/<int:rid>/download")
@roles_required("ADMIN", "REVIEWER")
def download(rid):
    r = db.session.get(AuditReport, rid) or abort(404)
    from pathlib import Path
    p = Path(r.file_path or "")
    if not p.exists():
        p = build_excel(r, _file_path(r))
    return send_file(p, as_attachment=True, download_name=p.name)
