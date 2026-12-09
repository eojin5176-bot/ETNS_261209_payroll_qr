from flask import Blueprint, render_template
from flask_login import login_required
from sqlalchemy import select

from ..extensions import db
from ..models import AuditReport, Inquiry, Upload
from flask_login import current_user

from ..services import clients as CL
from ..services import summary as S
from ..services.engine import latest_run, previous_period

bp = Blueprint("main", __name__)


@bp.route("/")
@login_required
def index():
    cur = CL.current_client(current_user)
    code = cur.code if cur else None
    scope = CL.scope_for(code)
    ps = S.periods()
    latest = None
    for p in reversed(ps):  # 이 고객사 급여가 있는 가장 최근 달
        if S.period_totals(p.id, scope)[0]["count"]:
            latest = p
            break
    data = None
    if latest:
        prev = previous_period(latest)
        run = latest_run(latest.id)
        data = dict(period=latest, prev=prev, run=run, confirmed=CL.is_confirmed(latest.id, code),
                    summary=S.analysis_summary(latest, prev, scope) if run else None)
    reports = db.session.scalars(select(AuditReport).where(AuditReport.client_code == code)
                                 .order_by(AuditReport.id.desc()).limit(5)).all()
    iq = select(Inquiry).order_by(Inquiry.id.desc())
    if scope is not None:
        iq = iq.where(Inquiry.emp_no.in_(scope))
    inquiries = db.session.scalars(iq.limit(5)).all()
    uploads = db.session.scalars(select(Upload).order_by(Upload.id.desc()).limit(5)).all()
    return render_template("dashboard.html", periods=ps, data=data, reports=reports, inquiries=inquiries,
                           uploads=uploads, stats=S.inquiry_stats(scope), cur=cur)
