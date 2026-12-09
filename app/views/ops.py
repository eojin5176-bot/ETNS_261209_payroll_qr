"""고객사 관리 — 마감·진행 현황, 인사 변동, 기준·특이사항(변경 이력)."""
from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from ..extensions import db
from ..models import ClientNote, Employee, HrEvent, PayPeriod
from ..services import clients as CL
from ..services import ops as O
from . import roles_required

bp = Blueprint("ops", __name__, url_prefix="/ops")


def _period(label):
    if label:
        try:
            y, m = map(int, label.split("-"))
        except ValueError:
            abort(404)
        return db.session.scalar(select(PayPeriod).where(PayPeriod.year == y, PayPeriod.month == m)) or abort(404)
    return O.work_period()


def _day(v, lo=1, hi=31):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


# ── ② 마감·진행 현황 ─────────────────────────────────────
@bp.route("/schedule")
@roles_required("ADMIN", "REVIEWER")
def schedule():
    period = _period(request.args.get("label"))
    periods = db.session.scalars(select(PayPeriod).order_by(PayPeriod.year.desc(), PayPeriod.month.desc())).all()
    rows = O.board(CL.my_clients(current_user), period) if period else []
    db.session.commit()  # 일정이 없던 고객사의 기본 일정 저장
    counts = [sum(1 for r in rows if r["pg"]["stage"] == i) for i in range(len(O.STEPS) + 1)]
    return render_template("ops_schedule.html", rows=rows, period=period, periods=periods, steps=O.STEPS,
                           counts=counts, today=O.today(), edit=request.args.get("edit"))


@bp.route("/schedule/<code>", methods=["POST"])
@roles_required("ADMIN")
def schedule_save(code):
    if not any(c.code == code for c in CL.my_clients(current_user)):
        abort(403)
    s = O.schedule(code)
    sub, pay = _day(request.form.get("submit_day")), _day(request.form.get("pay_day"))
    if not sub or not pay:
        flash("날짜는 1~31 사이 숫자로 입력해 주세요 (31 = 말일).", "error")
        return redirect(url_for("ops.schedule", edit=code))
    before = O.schedule_text(s)
    s.submit_day, s.pay_day = sub, pay
    s.pay_next_month = request.form.get("pay_next_month") == "on"
    s.contact = (request.form.get("contact") or "").strip()[:100]
    s.updated_by = current_user.name
    after = O.schedule_text(s)
    if before != after:
        O.log_change("급여 일정", CL.client_name_of_code(code), "수정", before, after, client_code=code,
                     reason=(request.form.get("reason") or "").strip()[:200], user=current_user.name)
    db.session.commit()
    flash(f"{CL.client_name_of_code(code)} 급여 일정을 저장했습니다: {after}", "success")
    return redirect(url_for("ops.schedule", label=request.form.get("label") or None))


# ── ③ 인사 변동 ──────────────────────────────────────────
@bp.route("/hr")
@roles_required("ADMIN", "REVIEWER")
def hr():
    cur = CL.current_client(current_user)
    if not cur:
        abort(404)
    rows = O.events(cur.code)
    st = request.args.get("state", "")
    counts = {k: sum(1 for r in rows if r["state"] == k) for k in ("미반영", "반영됨", "대기", "확인 완료")}
    if st:
        rows = [r for r in rows if r["state"] == st]
    typ = request.args.get("type", "")
    if typ:
        rows = [r for r in rows if r["ev"].event_type == typ]
    period = _period(request.args.get("label"))
    periods = db.session.scalars(select(PayPeriod).order_by(PayPeriod.year.desc(), PayPeriod.month.desc())).all()
    return render_template("ops_hr.html", cur=cur, rows=rows, counts=counts, state=st, type=typ,
                           types=O.EVENT_TYPES, susp=O.unregistered(cur.code, period) if period else [],
                           period=period, periods=periods, today=O.today())


@bp.route("/hr/add", methods=["POST"])
@roles_required("ADMIN")
def hr_add():
    cur = CL.current_client(current_user)
    f = request.form
    q = (f.get("emp") or "").strip()
    emp = db.session.get(Employee, q.upper()) or db.session.scalar(
        select(Employee).where(Employee.name == q, Employee.client_code == cur.code))
    typ, d = f.get("event_type"), (f.get("event_date") or "").strip()
    try:
        datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        d = None
    if not emp or emp.client_code != cur.code:
        flash(f"'{q}' 직원을 {cur.name}에서 찾지 못했습니다. 사번(예: EMP0012)이나 정확한 이름을 넣어 주세요.", "error")
    elif typ not in O.EVENT_TYPES or not d:
        flash("변동 종류와 날짜(YYYY-MM-DD)를 확인해 주세요.", "error")
    else:
        ev = HrEvent(client_code=cur.code, emp_no=emp.emp_no, name=emp.name, event_type=typ, event_date=d,
                     note=(f.get("note") or "").strip()[:200], created_by=current_user.name)
        db.session.add(ev)
        db.session.flush()
        emp.status = O.status_from_events(emp.emp_no) or emp.status
        O.log_change("인사 변동", f"{emp.name}({emp.emp_no})", "등록", "", f"{typ} {d}", client_code=cur.code,
                     user=current_user.name)
        db.session.commit()
        st, msg, _ = O.check_event(ev)
        flash(f"{emp.name} {typ}({d})을 등록했습니다. 급여 반영 확인: {st} — {msg}",
              "success" if st != "미반영" else "error")
    return redirect(url_for("ops.hr"))


@bp.route("/hr/<int:eid>/<act>", methods=["POST"])
@roles_required("ADMIN")
def hr_act(eid, act):
    ev = db.session.get(HrEvent, eid) or abort(404)
    if not any(c.code == ev.client_code for c in CL.my_clients(current_user)):
        abort(403)
    if act == "done":
        ev.done = not ev.done
        O.log_change("인사 변동", f"{ev.name}({ev.emp_no})", "수정", "", f"{ev.event_type} {ev.event_date} — "
                     + ("확인 완료" if ev.done else "확인 완료 취소"), client_code=ev.client_code, user=current_user.name)
    elif act == "delete":
        O.log_change("인사 변동", f"{ev.name}({ev.emp_no})", "삭제", f"{ev.event_type} {ev.event_date}", "",
                     client_code=ev.client_code, user=current_user.name)
        db.session.delete(ev)
        db.session.flush()
        emp = db.session.get(Employee, ev.emp_no)
        if emp:
            emp.status = O.status_from_events(emp.emp_no) or "재직"
    else:
        abort(404)
    db.session.commit()
    return redirect(request.referrer or url_for("ops.hr"))


@bp.route("/hr/import", methods=["POST"])
@roles_required("ADMIN")
def hr_import():
    cur = CL.current_client(current_user)
    n = O.import_hires(cur.code, current_user.name)
    flash(f"인사 자료의 입사일로 입사 {n}건을 등록했습니다." if n else "새로 불러올 입사 정보가 없습니다.", "success")
    return redirect(url_for("ops.hr"))


# ── ④ 기준·특이사항 + 변경 이력 ────────────────────────────
@bp.route("/rules")
@login_required
def rules():
    cur = CL.current_client(current_user)
    if not cur:
        abort(404)
    edit = db.session.get(ClientNote, int(request.args["edit"])) if request.args.get("edit", "").isdigit() else None
    if edit and edit.client_code != cur.code:
        edit = None
    return render_template("ops_rules.html", cur=cur, notes=O.notes(cur.code), cats=O.NOTE_CATEGORIES,
                           sched=O.schedule_text(O.schedule(cur.code)), edit=edit,
                           history=O.history(cur.code), names=O.client_names(),
                           archived=[n for v in O.notes(cur.code, True).values() for n in v if not n.active])


@bp.route("/rules/save", methods=["POST"])
@roles_required("ADMIN")
def rules_save():
    cur = CL.current_client(current_user)
    f = request.form
    cat, title, content = f.get("category"), (f.get("title") or "").strip()[:100], (f.get("content") or "").strip()
    eff = (f.get("effective_from") or "").strip()[:7]
    if cat not in O.NOTE_CATEGORIES or not title or not content:
        flash("구분·제목·내용을 모두 입력해 주세요.", "error")
        return redirect(url_for("ops.rules"))
    nid = f.get("id")
    if nid and nid.isdigit():
        n = db.session.get(ClientNote, int(nid))
        if not n or n.client_code != cur.code:
            abort(404)
        before = f"[{n.category}] {n.title}: {n.content}" + (f" (적용 {n.effective_from}~)" if n.effective_from else "")
        n.category, n.title, n.content, n.effective_from = cat, title, content, eff
        n.updated_by = current_user.name
        action = "수정"
    else:
        n = ClientNote(client_code=cur.code, category=cat, title=title, content=content, effective_from=eff,
                       updated_by=current_user.name)
        db.session.add(n)
        before, action = "", "등록"
    after = f"[{cat}] {title}: {content}" + (f" (적용 {eff}~)" if eff else "")
    if before != after:
        O.log_change("기준·특이사항", title, action, before, after, client_code=cur.code,
                     reason=(f.get("reason") or "").strip()[:200], user=current_user.name)
    db.session.commit()
    flash(f"'{title}'을(를) {action}했습니다. 변경 이력에 남았습니다.", "success")
    return redirect(url_for("ops.rules"))


@bp.route("/rules/<int:nid>/toggle", methods=["POST"])
@roles_required("ADMIN")
def rules_toggle(nid):
    cur = CL.current_client(current_user)
    n = db.session.get(ClientNote, nid)
    if not n or n.client_code != cur.code:
        abort(404)
    n.active = not n.active
    O.log_change("기준·특이사항", n.title, "다시 사용" if n.active else "보관",
                 f"[{n.category}] {n.title}: {n.content}", "", client_code=cur.code, user=current_user.name)
    db.session.commit()
    return redirect(url_for("ops.rules"))
