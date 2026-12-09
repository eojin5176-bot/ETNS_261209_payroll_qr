"""세법·정책 변경 알림 화면."""
import json
from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import PolicyChange
from ..services import clients as CL
from ..services import policies as P
from . import roles_required

bp = Blueprint("policy", __name__, url_prefix="/policies")
ORDER = {"예정": 0, "시행중": 1, "지난": 2}


@bp.route("/")
@login_required
def index():
    cur = CL.current_client(current_user)
    scope = CL.emp_nos(cur.code) if cur else set()
    data = P.latest_lines(scope)
    show = request.args.get("show", "")
    seen = P.read_ids(current_user)
    rows, n_past = [], 0
    for p in P.all_policies():
        st, days = P.state(p)
        if st == "지난":
            n_past += 1
            if show != "all":
                continue
        rows.append(dict(p=p, state=st, days=days, read=p.id in seen, impact=P.impact(p, scope, data)))
    rows.sort(key=lambda r: (ORDER[r["state"]], r["days"] if r["state"] == "예정" else r["days"]))
    edit = db.session.get(PolicyChange, int(request.args["edit"])) if request.args.get("edit", "").isdigit() else None
    return render_template("policies.html", rows=rows, cur=cur, period=data[0], show=show, n_past=n_past,
                           today=P.today(), categories=P.CATEGORIES, impacts=P.IMPACTS, edit=edit,
                           eparams=json.loads(edit.params or "{}") if edit else {},
                           before_days=P.ALERT_BEFORE_DAYS)


@bp.route("/<int:pid>/read", methods=["POST"])
@login_required
def read(pid):
    P.mark_read(current_user, pid)
    return redirect((request.referrer or url_for("policy.index")).split("#")[0] + f"#p{pid}")


@bp.route("/read-all", methods=["POST"])
@login_required
def read_all():
    for a in P.alerts(current_user):
        P.mark_read(current_user, a["p"].id)
    flash("알림을 모두 확인 처리했습니다.", "success")
    return redirect(request.referrer or url_for("policy.index"))


def _num(v):
    return (v or "").replace(",", "").strip()


@bp.route("/save", methods=["POST"])
@roles_required("ADMIN")
def save():
    f = request.form
    pid = f.get("id")
    if pid:
        p = db.session.get(PolicyChange, int(pid)) or abort(404)
    else:
        p = PolicyChange(key=f"USER_{datetime.now():%Y%m%d%H%M%S}", created_by=current_user.name)
    try:
        p.effective_date = datetime.strptime(f.get("effective_date", ""), "%Y-%m-%d").date()
    except ValueError:
        flash("시행일을 정확히 넣어 주세요.", "error")
        return redirect(url_for("policy.index", show="all"))
    p.title = f.get("title", "").strip()
    if not p.title:
        flash("제목을 넣어 주세요.", "error")
        return redirect(url_for("policy.index", show="all"))
    p.category = f.get("category") if f.get("category") in P.CATEGORIES else "기타"
    p.before, p.after = f.get("before", "").strip(), f.get("after", "").strip()
    p.easy_desc = f.get("easy_desc", "").strip()
    p.source_name, p.source_url = f.get("source_name", "").strip(), f.get("source_url", "").strip()
    p.verified = f.get("verified") == "1"
    p.apply_check = f.get("apply_check") == "1"
    p.checked_on = P.today()
    p.impact = f.get("impact") if f.get("impact") in P.IMPACTS else "NONE"
    params = {}
    try:
        if p.impact == "MIN_WAGE":
            h = int(_num(f.get("p_hourly")))
            params = dict(hourly=h, monthly=h * 209)
        elif p.impact == "RATE":
            params = {"item": f.get("p_item") or "NP", "from": float(_num(f.get("p_from"))),
                      "to": float(_num(f.get("p_to")))}
        elif p.impact == "LTC":
            params = {"from": float(_num(f.get("p_from"))), "to": float(_num(f.get("p_to"))),
                      "hi_rate": float(_num(f.get("p_hi")) or 3.595)}
        elif p.impact == "NP_CAP":
            params = dict(from_cap=int(_num(f.get("p_from"))), to_cap=int(_num(f.get("p_to"))),
                          rate=float(_num(f.get("p_rate")) or 4.75))
    except (TypeError, ValueError):
        flash("자동 계산에 필요한 숫자가 비어 있거나 잘못되어, 계산 없이 안내만 저장했습니다.", "info")
        p.impact, params = "NONE", {}
    p.params = json.dumps(params, ensure_ascii=False)
    db.session.add(p)
    db.session.commit()
    flash(f"'{p.title}'을(를) 저장했습니다. 시행 {P.ALERT_BEFORE_DAYS}일 전부터 대시보드에 알림이 뜹니다.", "success")
    _recheck_notice(p)
    return redirect(url_for("policy.index", show="all") + f"#p{p.id}")


@bp.route("/<int:pid>/delete", methods=["POST"])
@roles_required("ADMIN")
def delete(pid):
    p = db.session.get(PolicyChange, pid) or abort(404)
    db.session.delete(p)
    db.session.commit()
    flash("삭제했습니다.", "info")
    return redirect(url_for("policy.index", show="all"))


def _recheck_notice(p):
    """이미 검수한, 아직 확정 안 된 달 중 시행일 이후 달 → 다시 검수하라고 안내."""
    if not (p.apply_check and p.impact in ("RATE", "LTC", "NP_CAP")):
        return
    from ..services import summary as S
    from ..services.engine import latest_run
    from datetime import date
    months = [x.label_kr for x in S.periods() if date(x.year, x.month, 1) >= p.effective_date
              and x.status != "확정" and latest_run(x.id)]
    if months:
        flash(f"이 요율은 {', '.join(months)} 검수에 영향을 줍니다. 비교·이상 탐지에서 '다시 실행'하면 새 요율로 검수됩니다.", "info")
