"""세법·정책 변경 알림 — 목록, 시행 시점, 고객사별 영향 추정."""
import csv
import json
from datetime import date, datetime

from flask import current_app
from sqlalchemy import func, select

from ..extensions import db
from ..models import PayPeriod, PayrollLine, PayrollSnapshot, PolicyChange, PolicyRead

CATEGORIES = ["세법", "4대보험", "최저임금", "노동법", "기타"]
IMPACTS = {"NONE": "자동 계산 없음 (안내만)", "MIN_WAGE": "최저임금 미달 직원 찾기", "RATE": "보험료율 변경",
           "LTC": "장기요양 비율 변경", "NP_CAP": "국민연금 상한 변경"}
ALERT_BEFORE_DAYS = 60   # 시행 60일 전부터 알림
ALERT_AFTER_DAYS = 31    # 시행 후 한 달까지 알림
DATA_RATE = {"NP": 4.5, "HI": 3.545, "EI": 0.9}  # 업로드된 급여 데이터(2025년)에 적용된 직원 부담 요율(%)


# 기본 요율 — 실습 급여 데이터(2025년)를 만들 때 쓴 값. 이후 변경은 '세법·정책 변경'에서 시행일 순서로 덮어쓴다.
BASE_RATES = dict(NP=4.5, HI=3.545, EI=0.9, LTC=12.81, NP_CAP_INCOME=6_000_000)
# 실습 급여 데이터(2025년)는 위 기본 요율로 만들어졌으므로, 이 날짜 전 급여 월에는 기본 목록의 변경을 쓰지 않는다.
# (화면에서 직접 등록한 변경은 날짜와 관계없이 반영) — 실제 운영 데이터만 쓴다면 date(2000, 1, 1)로 바꾸면 된다.
DATA_BASE_UNTIL = date(2026, 1, 1)
RATE_NAMES = dict(NP="국민연금", HI="건강보험", EI="고용보험")
DATA_RATE_EI = 0.9


def rates_for(year, month):
    """그 급여 월(1일 기준)에 적용되는 직원 부담 요율과, 반영된 변경 목록."""
    day = date(year, month, 1)
    r = dict(BASE_RATES)
    used = []
    q = select(PolicyChange).where(PolicyChange.effective_date <= day, PolicyChange.apply_check.is_(True),
                                   PolicyChange.impact.in_(("RATE", "LTC", "NP_CAP"))) \
        .order_by(PolicyChange.effective_date, PolicyChange.id)
    for p in db.session.scalars(q):
        if day < DATA_BASE_UNTIL and p.created_by == "기본 목록":
            continue
        prm = json.loads(p.params or "{}")
        try:
            if p.impact == "RATE" and prm.get("item") in RATE_NAMES:
                r[prm["item"]] = float(prm["to"])
            elif p.impact == "LTC":
                r["LTC"] = float(prm["to"])
            elif p.impact == "NP_CAP":
                r["NP_CAP_INCOME"] = int(prm["to_cap"])
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        used.append(p)
    r["NP_CAP"] = round(r["NP_CAP_INCOME"] * r["NP"] / 100)
    r["used"] = used
    return r


def rates_basis(year, month):
    return "실습 데이터 기준 요율" if date(year, month, 1) < DATA_BASE_UNTIL else "법정 요율"


def rates_text(r):
    return (f"국민연금 {r['NP']:g}% (월 상한 {r['NP_CAP']:,}원) · 건강보험 {r['HI']:g}% · "
            f"장기요양 건보료의 {r['LTC']:g}% · 고용보험 {r['EI']:g}%")


def _d(v):
    return datetime.strptime(v, "%Y-%m-%d").date() if v else None


def seed_policies(overwrite=False):
    """seeds/policy_changes.csv의 기본 목록을 넣는다 (이미 있는 항목은 건드리지 않음)."""
    path = current_app.config["BASE_DIR"] / "seeds" / "policy_changes.csv"
    if not path.exists():
        return 0
    n = 0
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            p = db.session.scalar(select(PolicyChange).where(PolicyChange.key == r["key"]))
            if p and not overwrite:
                continue
            p = p or PolicyChange(key=r["key"], created_by="기본 목록")
            p.category, p.title, p.before, p.after = r["category"], r["title"], r["before"], r["after"]
            p.effective_date, p.checked_on = _d(r["effective_date"]), _d(r["checked_on"])
            p.easy_desc, p.impact, p.params = r["easy_desc"], r["impact"] or "NONE", r["params"] or "{}"
            p.source_name, p.source_url, p.verified = r["source_name"], r["source_url"], r["verified"] == "1"
            p.apply_check = r.get("apply_check", "1") != "0"
            db.session.add(p)
            n += 1
    db.session.commit()
    return n


def today():
    return current_app.config.get("TODAY") or date.today()


def state(p):
    """('예정'|'시행중'|'지난', 남은 일수 또는 지난 일수)"""
    d = (p.effective_date - today()).days
    if d > 0:
        return "예정", d
    return ("시행중" if -d <= ALERT_AFTER_DAYS else "지난"), -d


def all_policies():
    return db.session.scalars(select(PolicyChange).order_by(PolicyChange.effective_date.desc(), PolicyChange.id)).all()


def read_ids(user):
    return set(db.session.scalars(select(PolicyRead.policy_id).where(PolicyRead.user_id == user.id)))


def alerts(user):
    """지금 알려야 할 변경 (시행 60일 전 ~ 시행 후 31일), 읽음 여부 포함."""
    seen = read_ids(user)
    out = []
    for p in all_policies():
        st, days = state(p)
        if (st == "예정" and days <= ALERT_BEFORE_DAYS) or st == "시행중":
            out.append(dict(p=p, state=st, days=days, read=p.id in seen))
    out.sort(key=lambda x: (x["read"], x["p"].effective_date))
    return out


def mark_read(user, pid):
    if not db.session.scalar(select(func.count(PolicyRead.id)).where(PolicyRead.user_id == user.id,
                                                                     PolicyRead.policy_id == pid)):
        db.session.add(PolicyRead(user_id=user.id, policy_id=pid))
        db.session.commit()


# ── 영향 추정 ──
def latest_lines(scope):
    """고객사 직원의 가장 최근 달 급여 (사원별 항목 금액)."""
    if not scope:
        return None, {}
    pid = db.session.scalar(select(PayrollSnapshot.period_id).join(PayPeriod, PayPeriod.id == PayrollSnapshot.period_id)
                            .where(PayrollSnapshot.emp_no.in_(scope))
                            .order_by(PayPeriod.year.desc(), PayPeriod.month.desc()).limit(1))
    if not pid:
        return None, {}
    first = {}
    for s in db.session.scalars(select(PayrollSnapshot).where(PayrollSnapshot.period_id == pid,
                                                              PayrollSnapshot.emp_no.in_(scope))
                                .order_by(PayrollSnapshot.id)):
        first.setdefault(s.emp_no, s)
    amt = {e: {"_name": s.name, "_total": s.total_pay} for e, s in first.items()}
    by_sid = {s.id: e for e, s in first.items()}
    for ln in db.session.scalars(select(PayrollLine).where(PayrollLine.snapshot_id.in_(list(by_sid)))):
        amt[by_sid[ln.snapshot_id]][ln.item_code] = ln.amount or 0
    return db.session.get(PayPeriod, pid), amt


def impact(p, scope, data=None):
    """선택한 고객사의 최근 급여로 이 변경의 영향을 어림한다 (정확한 계산이 아닌 규모 파악용)."""
    if p.impact == "NONE":
        return None
    period, amt = data or latest_lines(scope)
    if not amt:
        return dict(empty=True)
    prm = json.loads(p.params or "{}")
    res = dict(period=period, n_total=len(amt), affected=[], extra=0)
    if p.impact == "MIN_WAGE":
        line = prm["monthly"]
        for e, a in amt.items():
            base = a.get("BASE", 0) + a.get("FIXED", 0)
            if base and base < line:
                res["affected"].append(dict(emp=e, name=a["_name"], now=base, gap=line - base))
        res["extra"] = sum(x["gap"] for x in res["affected"])
        res["msg"] = (f"기본급+고정수당이 새 최저임금(월 {line:,}원)보다 적은 직원 {len(res['affected'])}명"
                      + (f" · 맞추려면 월 {res['extra']:,}원 더 필요" if res["affected"] else " — 조정할 직원 없음"))
        res["level"] = "high" if res["affected"] else "ok"
    elif p.impact == "RATE":
        item, f, t = prm["item"], prm["from"], prm["to"]
        n = 0
        for a in amt.values():
            if a.get(item):
                n += 1
                res["extra"] += round(a[item] / DATA_RATE.get(item, f) * (t - f))
        res["msg"] = f"직원 {n}명 공제액 증가 · 직원 부담 월 약 {res['extra']:,}원 (회사 부담도 같은 금액 증가)"
        res["level"] = "warn"
    elif p.impact == "LTC":
        f, t, hr = prm["from"], prm["to"], prm["hi_rate"]
        n = 0
        for a in amt.values():
            if a.get("HI"):
                n += 1
                res["extra"] += round(a["HI"] / DATA_RATE["HI"] * hr / 100 * (t - f))
        res["msg"] = f"직원 {n}명 장기요양보험료 증가 · 직원 부담 월 약 {res['extra']:,}원 (회사도 같은 금액)"
        res["level"] = "warn"
    elif p.impact == "NP_CAP":
        lo, hi, rate = prm["from_cap"], prm["to_cap"], prm["rate"]
        for e, a in amt.items():
            inc = a["_total"] or 0
            if inc > lo:
                res["affected"].append(dict(emp=e, name=a["_name"], now=inc, gap=round((min(inc, hi) - lo) * rate / 100)))
        res["extra"] = sum(x["gap"] for x in res["affected"])
        res["msg"] = (f"월 {lo // 10000:,}만 원 넘게 받는 직원 {len(res['affected'])}명 · 국민연금 직원 부담 월 약 "
                      f"{res['extra']:,}원 증가")
        res["level"] = "warn" if res["affected"] else "ok"
    res["affected"].sort(key=lambda x: -x["gap"])
    return res
