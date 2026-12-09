import io
from datetime import datetime
from urllib.parse import urlencode

import pandas as pd
from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy import func, select

from ..extensions import db
from ..models import Anomaly, Cause, PayrollSnapshot, Variance
from ..services import clients as CL
from ..services import summary as S
from ..services.engine import latest_run, previous_period, run_analysis
from . import roles_required

bp = Blueprint("analysis", __name__)
PAGE = 100


def _periods_or_404(label):
    period = S.period_by_label(label)
    if not period:
        abort(404)
    prev_label = request.args.get("prev")
    prev = S.period_by_label(prev_label) if prev_label else previous_period(period)
    run = latest_run(period.id)
    if run and not prev_label:
        prev = run.prev_period
    return period, prev, run


def _meta(period_id):
    """사원 정보(이름·본부·팀·직급) — 첫 행 기준."""
    rows = db.session.execute(select(PayrollSnapshot.emp_no, PayrollSnapshot.name, PayrollSnapshot.division,
                                     PayrollSnapshot.team, PayrollSnapshot.grade)
                              .where(PayrollSnapshot.period_id == period_id).order_by(PayrollSnapshot.id)).all()
    out = {}
    for r in rows:
        out.setdefault(r.emp_no, r)
    return out


@bp.route("/analysis")
@roles_required("ADMIN", "REVIEWER")
def pick():
    ps = S.periods()
    if not ps:
        flash("먼저 급여 데이터를 업로드해 주세요.", "info")
        return redirect(url_for("upload.index"))
    return redirect(url_for("analysis.view", label=ps[-1].label))


@bp.route("/analysis/run", methods=["POST"])
@roles_required("ADMIN")
def run():
    period, prev = S.period_by_label(request.form.get("period")), S.period_by_label(request.form.get("prev"))
    if not period or not prev or period.id == prev.id:
        flash("당월과 전월을 서로 다르게 선택해 주세요.", "error")
        return redirect(request.referrer or url_for("analysis.pick"))
    cur = CL.current_client(current_user)
    if cur and CL.is_confirmed(period.id, cur.code):
        flash(f"{cur.name} {period.label_kr}는 확정되어 다시 분석할 수 없습니다.", "error")
        return redirect(url_for("analysis.view", label=period.label))
    try:
        res = run_analysis(period.id, prev.id, current_user.login_id)
        flash(f"{period.label_kr} vs {prev.label_kr} 분석 완료 ({res['elapsed']}초): 변동 {res['variances']:,}건, "
              f"이상·불일치 {res['anomalies']:,}건, 원인 판별 {res['causes']:,}건", "success")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("analysis.view", label=period.label))


@bp.route("/analysis/<label>")
@roles_required("ADMIN", "REVIEWER")
def view(label):
    period, prev, run = _periods_or_404(label)
    tab = request.args.get("tab", "anomalies")
    f = {k: request.args.get(k, "") for k in ("severity", "rule", "division", "grade", "status", "q", "cause")}
    page = max(int(request.args.get("page", 1) or 1), 1)
    items = S.item_map()
    ctx = dict(period=period, prev=prev, run=run, periods=S.periods(), tab=tab, f=f, page=page,
               rules=S.rules_map(), items=items, cause_names=S.CAUSE_NAMES,
               qs=urlencode({k: v for k, v in request.args.items() if k != "page"}),
               items_js={k: dict(n=i.name, o=i.sort_order) for k, i in items.items()
                         if i.category in ("지급", "차감", "공제")})
    cur = CL.current_client(current_user)
    code = cur.code if cur else None
    scope = CL.scope_for(code)
    ctx["locked"] = period.status == "확정" or CL.is_confirmed(period.id, code)
    ctx["pstatus"] = "확정" if ctx["locked"] else period.status
    ctx["cur"] = cur
    from ..services.policies import rates_for, rates_text
    rt = rates_for(period.year, period.month)
    ctx["rates"], ctx["rates_txt"] = rt, rates_text(rt)
    if not run:
        return render_template("analysis.html", **ctx, summary=None)
    ctx["summary"] = S.analysis_summary(period, prev, scope)
    meta = {k: v for k, v in (_meta(period.id) or {}).items() if scope is None or k in scope}
    ctx["meta"] = meta
    ctx["divisions"] = sorted({m.division for m in meta.values() if m.division})
    ctx["grades"] = sorted({m.grade for m in meta.values() if m.grade})

    def emp_filter(emp_list):
        out = []
        for e in emp_list:
            if scope is not None and e not in scope:
                continue
            m = meta.get(e)
            if f["division"] and (not m or m.division != f["division"]):
                continue
            if f["grade"] and (not m or m.grade != f["grade"]):
                continue
            if f["q"] and f["q"] not in e and (not m or f["q"] not in m.name):
                continue
            out.append(e)
        return set(out)

    if tab in ("anomalies", "crosscheck"):
        q = select(Anomaly).where(Anomaly.period_id == period.id)
        q = q.where(Anomaly.category == "교차검증") if tab == "crosscheck" else q.where(Anomaly.category != "교차검증")
        if f["severity"]:
            q = q.where(Anomaly.severity == f["severity"])
        if f["rule"]:
            q = q.where(Anomaly.rule_code == f["rule"])
        if f["status"]:
            q = q.where(Anomaly.status == f["status"])
        rows = db.session.scalars(q).all()
        keep = emp_filter({a.emp_no for a in rows})
        rows = sorted([a for a in rows if a.emp_no in keep],
                      key=lambda a: (S.SEVERITY_ORDER.get(a.severity, 9), a.rule_code, a.emp_no))
    elif tab == "variances":
        q = select(Variance).where(Variance.period_id == period.id, Variance.diff != 0)
        if request.args.get("all") != "1":
            q = q.where(Variance.is_major.is_(True))
        if f["rule"]:  # 변동 탭에서는 항목 코드 필터로 사용
            q = q.where(Variance.item_code == f["rule"])
        rows = db.session.scalars(q).all()
        keep = emp_filter({v.emp_no for v in rows})
        rows = sorted([v for v in rows if v.emp_no in keep], key=lambda v: -abs(v.diff))
    else:  # causes
        q = select(Cause).where(Cause.period_id == period.id)
        if f["cause"]:
            q = q.where(Cause.cause_code == f["cause"])
        rows = db.session.scalars(q).all()
        keep = emp_filter({c.emp_no for c in rows})
        rows = sorted([c for c in rows if c.emp_no in keep],
                      key=lambda c: (c.cause_code != "C99", c.emp_no, c.cause_code))
    ctx["total"] = len(rows)
    ctx["pages"] = max((len(rows) - 1) // PAGE + 1, 1)
    ctx["rows"] = rows[(page - 1) * PAGE: page * PAGE]
    return render_template("analysis.html", **ctx)


@bp.route("/anomalies/<int:aid>", methods=["POST"])
@roles_required("ADMIN", "REVIEWER")
def update_anomaly(aid):
    a = db.session.get(Anomaly, aid) or abort(404)
    status = request.form.get("status")
    if status not in ("미확인", "확인중", "정상", "수정필요"):
        abort(400)
    if status == "정상" and not request.form.get("comment", "").strip():
        flash("'정상' 처리 시 사유를 꼭 적어 주세요.", "error")
    else:
        a.status = status
        a.comment = request.form.get("comment", "").strip() or a.comment
        a.handled_by, a.handled_at = current_user.name, datetime.now()
        db.session.commit()
        flash(f"{a.emp_no} [{a.rule_code}] 처리 상태를 '{status}'(으)로 변경했습니다.", "success")
    return redirect(request.referrer or url_for("analysis.pick"))


@bp.route("/analysis/<label>/export.xlsx")
@roles_required("ADMIN", "REVIEWER")
def export(label):
    period, prev, run = _periods_or_404(label)
    if not run:
        abort(404)
    meta, items, rules = _meta(period.id), S.item_map(), S.rules_map()
    cur = CL.current_client(current_user)
    scope = CL.scope_for(cur.code if cur else None)
    keep = (lambda e: True) if scope is None else (lambda e: e in scope)

    def m(e, attr):
        return getattr(meta.get(e), attr, "") if meta.get(e) else ""

    an = [dict(심각도=a.severity, 규칙=a.rule_code, 분류=a.category, 규칙명=rules[a.rule_code].name,
               사번=a.emp_no, 성명=m(a.emp_no, "name"), 본부=m(a.emp_no, "division"), 내용=a.detail,
               처리상태=a.status, 처리의견=a.comment)
          for a in db.session.scalars(select(Anomaly).where(Anomaly.period_id == period.id)) if keep(a.emp_no)]
    va = [dict(사번=v.emp_no, 성명=m(v.emp_no, "name"), 본부=m(v.emp_no, "division"), 직급=m(v.emp_no, "grade"),
               항목=items[v.item_code].name, 전월=v.prev_amount, 당월=v.curr_amount, 증감액=v.diff,
               증감률=v.diff_rate, 구분=v.tag, 주요변동="Y" if v.is_major else "")
          for v in db.session.scalars(select(Variance).where(Variance.period_id == period.id, Variance.diff != 0))
          if keep(v.emp_no)]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        pd.DataFrame(an).to_excel(w, sheet_name="이상탐지", index=False)
        pd.DataFrame(va).to_excel(w, sheet_name="항목별변동", index=False)
    buf.seek(0)
    name = f"{datetime.now():%Y-%m-%d}_급여변동분석_{cur.code if cur else ''}_{period.year}{period.month:02d}.xlsx"
    return send_file(buf, as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.app_template_global()
def anomaly_count(period_id):
    return db.session.scalar(select(func.count()).select_from(Anomaly).where(Anomaly.period_id == period_id))
