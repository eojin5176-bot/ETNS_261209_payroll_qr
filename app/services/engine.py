"""F1·F2 분석 엔진 — 전월·당월 비교, 이상 탐지, 교차 검증, 원인 판별.

흐름: DB에서 두 달치 급여를 읽어 → 항목별 변동(variances) 계산
     → 탐지 규칙(anomalies) 적용 → 근태·인사 교차 검증 → 변동 원인(causes) 판별 → 저장
"""
import json
import time
from collections import Counter, defaultdict

import pandas as pd
from flask import current_app
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import delete, insert, select

from ..extensions import db
from ..models import (AnalysisRun, Anomaly, AttendanceDaily, Cause, CauseTemplate, DetectRule, PayItem,
                      PayPeriod, Variance)

PAY_ITEMS = ["BASE", "FIXED", "OT", "NIGHT", "HOLIDAY", "INCENTIVE", "NEWYEAR", "CHUSEOK", "PERF"]
DED_ITEMS = ["NP", "HI", "LTC", "EI", "IT", "LIT"]
ALL_ITEMS = PAY_ITEMS + ["ABSENT_DED", "TOTAL_PAY"] + DED_ITEMS + ["TOTAL_DED", "NET"]
NONTAX_ITEMS = ["MEAL", "TRANS", "CAR"]
NP_CAP = 270_000
# 성과급 연간 지급 범위 (연봉 대비) — docs/salary_structure.md 4.2
PERF_RANGE = {"이사": (0.10, 0.20), "부장": (0.08, 0.15), "차장": (0.05, 0.12), "과장": (0.05, 0.10),
              "대리": (0.03, 0.08), "주임": (0.02, 0.05), "사원": (0.0, 0.03)}


def won(v):
    try:
        return f"{int(round(v)):,}원"
    except (TypeError, ValueError):
        return "-"


def _h(v):
    """시간 표시: 13.0 → 13, 7.5 → 7.5"""
    v = float(v or 0)
    return int(v) if v.is_integer() else round(v, 1)


_jinja = SandboxedEnvironment(autoescape=False)
_jinja.globals["won"] = won


def render_tpl(tpl: str, **ctx) -> str:
    if not tpl:
        return ""
    try:
        return _jinja.from_string(tpl).render(**ctx).strip()
    except Exception as e:  # noqa: BLE001 — 관리자가 고친 템플릿 오류가 분석 전체를 멈추지 않게
        return f"[문구 템플릿 오류: {e}]"


# ---------------------------------------------------------------- 데이터 읽기
def _read(sql, params=None):
    return pd.read_sql_query(sql, db.engine, params=params)


def load_period_frame(period_id):
    """사원×항목 넓은 표 + 중복 정보를 돌려준다."""
    snaps = _read("SELECT * FROM payroll_snapshot WHERE period_id = ? ORDER BY id", (period_id,))
    lines = _read("SELECT snapshot_id, emp_no, item_code, amount FROM payroll_lines WHERE period_id = ?",
                  (period_id,))
    dup_rows = snaps[snaps.duplicated("emp_no", keep=False)]
    cnt = lines.groupby(["snapshot_id", "item_code"]).size()
    dup_items = cnt[cnt > 1].reset_index()
    first_snaps = snaps.drop_duplicates("emp_no", keep="first")
    wide = (lines[lines["snapshot_id"].isin(first_snaps["id"])]
            .drop_duplicates(["snapshot_id", "item_code"], keep="first")
            .pivot(index="emp_no", columns="item_code", values="amount"))
    wide = wide.reindex(columns=ALL_ITEMS).fillna(0).astype(int)
    meta = first_snaps.set_index("emp_no")[["name", "division", "team", "grade", "position",
                                            "overtime_h", "late_days", "absent_days"]]
    df = meta.join(wide, how="left").fillna({c: 0 for c in ALL_ITEMS})
    for c in ALL_ITEMS:
        df[c] = df[c].astype(int)
    lines_dup = dup_items.merge(snaps[["id", "emp_no"]], left_on="snapshot_id", right_on="id")
    return df, dup_rows, lines_dup


def _rules():
    return {r.code: r for r in db.session.scalars(select(DetectRule))}


# ---------------------------------------------------------------- F1 변동
def compute_variances(cur, prv, major_rate, major_amount):
    common = cur.index.intersection(prv.index)
    out = []
    for emp in common:
        c, p = cur.loc[emp], prv.loc[emp]
        for item in ALL_ITEMS:
            a, b = int(p[item]), int(c[item])
            if a == 0 and b == 0:
                continue
            diff = b - a
            rate = (diff / abs(a)) if a else None
            if diff == 0:
                tag = "변동없음"
            elif a == 0:
                tag = "신규발생"
            elif b == 0:
                tag = "소멸"
            else:
                tag = "증가" if diff > 0 else "감소"
            major = diff != 0 and (abs(diff) >= major_amount or rate is None or abs(rate) >= major_rate)
            out.append(dict(emp_no=emp, item_code=item, prev_amount=a, curr_amount=b, diff=diff,
                            diff_rate=rate, tag=tag, is_major=bool(major)))
    return out


# ---------------------------------------------------------------- F1 이상 탐지
def detect_anomalies(ctx):
    cur, prv, rules = ctx["cur"], ctx["prv"], ctx["rules"]
    emps, allow, month = ctx["employees"], ctx["allow"], ctx["month"]
    from .policies import BASE_RATES
    rt = ctx.get("rates") or dict(BASE_RATES, NP_CAP=NP_CAP)
    ctx_label = f"{month}월"
    found = []

    def add(code, emp, detail):
        r = rules.get(code)
        if r and r.enabled:
            found.append(dict(rule_code=code, category=r.category, severity=r.severity, emp_no=emp, detail=detail))

    def thr(code, default):
        r = rules.get(code)
        return r.threshold if r and r.threshold is not None else default

    # D01 / D02 — 중복
    for emp, g in ctx["dup_rows"].groupby("emp_no"):
        add("D01", emp, f"같은 달 급여 데이터가 {len(g)}행 입력되어 있습니다 (지급합계: "
                        f"{', '.join(won(v) for v in g['total_pay'])}).")
    item_names = ctx["item_names"]
    for _, r in ctx["dup_lines"].iterrows():
        add("D02", r["emp_no"], f"'{item_names.get(r['item_code'], r['item_code'])}' 항목이 {r[0]}번 입력되었습니다.")
    # D03 — 서로 다른 사원의 전 항목 금액 동일.
    # 같은 직급·같은 기본급·같은 초과근무시간이면 우연히 같을 수 있으므로,
    # 개인별로 달라야 정상인 값(인센티브·야간·휴일수당, 또는 근태상 초과근무시간)이 다른데도 금액이 같을 때만 탐지
    hr = ctx["hr_att"]
    vec = cur[cur["TOTAL_PAY"] > 0][ALL_ITEMS].apply(tuple, axis=1)
    for key, idx in vec.groupby(vec).groups.items():
        if len(idx) < 2:
            continue
        g = cur.loc[idx]
        personal = (g[["INCENTIVE", "NIGHT", "HOLIDAY"]] > 0).any(axis=None)
        hr_hours = {float(hr.loc[e, "overtime_h"]) for e in idx if e in hr.index}
        if personal or len(hr_hours) > 1:
            names = ", ".join(f"{e}({cur.loc[e, 'name']})" for e in idx)
            why = "개인별 변동 수당까지 같음" if personal else f"근태상 초과근무시간은 서로 다름({sorted(hr_hours)})"
            for e in idx:
                add("D03", e, f"전 항목 금액이 완전히 같은 사원이 있습니다: {names} — {why}")

    # M01 / M02 — 누락
    for emp in prv.index.difference(cur.index):
        status = emps.loc[emp, "status"] if emp in emps.index else "미등록"
        if status not in ("퇴사", "휴직"):  # 휴직(무급)은 급여가 없을 수 있음 — 인사 변동 화면에서 따로 확인
            add("M01", emp, f"전월에 급여가 있었으나 당월 급여 데이터가 없습니다 (인사 상태: {status}).")
    active = emps[emps["status"] == "재직"].index
    for emp in active.difference(cur.index).difference(prv.index):
        add("M02", emp, "인사 마스터에 재직 중이지만 전월·당월 모두 급여 데이터가 없습니다.")

    for emp, c in cur.iterrows():
        p = prv.loc[emp] if emp in prv.index else None
        # M03 필수 공제 0원
        zero = [item_names[i] for i in ["NP", "HI", "EI", "IT"] if c[i] == 0]
        if zero and c["TOTAL_PAY"] > 0:
            add("M03", emp, f"필수 공제 항목이 0원입니다: {', '.join(zero)}")
        # M04 고정수당 소멸
        if p is not None and p["FIXED"] > 0 and c["FIXED"] == 0 and p["grade"] == c["grade"] \
                and p["position"] == c["position"]:
            add("M04", emp, f"전월 고정수당 {won(p['FIXED'])}이 당월 0원인데 직급·직책 변동이 없습니다.")
        # M05 명절 상여 누락
        if month == 1 and c["NEWYEAR"] == 0:
            add("M05", emp, "1월(설날 상여 지급월)인데 설날상여가 0원입니다.")
        if month == 9 and c["CHUSEOK"] == 0:
            add("M05", emp, "9월(추석 상여 지급월)인데 추석상여가 0원입니다.")

        # A01 합계 불일치
        tol = thr("A01", 10)
        pay_sum = sum(int(c[i]) for i in PAY_ITEMS) - int(c["ABSENT_DED"])
        ded_sum = sum(int(c[i]) for i in DED_ITEMS)
        msgs = []
        if abs(pay_sum - c["TOTAL_PAY"]) > tol:
            msgs.append(f"지급합계 {won(c['TOTAL_PAY'])} ≠ 항목 합 {won(pay_sum)}")
        if abs(ded_sum - c["TOTAL_DED"]) > tol:
            msgs.append(f"공제합계 {won(c['TOTAL_DED'])} ≠ 항목 합 {won(ded_sum)}")
        if abs(c["TOTAL_PAY"] - c["TOTAL_DED"] - c["NET"]) > tol:
            msgs.append(f"실수령액 {won(c['NET'])} ≠ 지급−공제 {won(c['TOTAL_PAY'] - c['TOTAL_DED'])}")
        if msgs:
            add("A01", emp, " / ".join(msgs))
        # A02 실수령 음수
        if c["NET"] <= 0 or c["TOTAL_DED"] > c["TOTAL_PAY"]:
            add("A02", emp, f"실수령액 {won(c['NET'])}, 지급합계 {won(c['TOTAL_PAY'])}, 공제합계 {won(c['TOTAL_DED'])}")
        # A03 국민연금 상한 (급여 월의 기준소득월액 상한 × 요율, 규칙에 직접 넣은 값이 있으면 그 값)
        cap = thr("A03", rt["NP_CAP"])
        if c["NP"] > cap:
            add("A03", emp, f"국민연금 {won(c['NP'])}이 {ctx_label} 월 상한 {won(cap)}을 넘습니다.")
        # A04 4대보험 재계산
        if emp in allow.index:
            rate_tol = thr("A04", 0.01)
            taxable = c["TOTAL_PAY"] - sum(int(allow.loc[emp].get(i, 0)) for i in NONTAX_ITEMS)
            expect = {"NP": min(taxable * rt["NP"] / 100, rt["NP_CAP"]), "HI": taxable * rt["HI"] / 100,
                      "EI": taxable * rt["EI"] / 100, "LTC": c["HI"] * rt["LTC"] / 100}
            bad = []
            for i, e in expect.items():
                if abs(c[i] - e) > max(10, e * rate_tol):
                    bad.append(f"{item_names[i]} {won(c[i])} (재계산 {won(e)})")
            if bad:
                add("A04", emp, "과세소득 " + won(taxable) + f" 기준 {ctx_label} 요율로 재계산한 값과 다릅니다: "
                    + ", ".join(bad))
        # A05 지방소득세
        if abs(c["LIT"] - c["IT"] * 0.1) > thr("A05", 10):
            add("A05", emp, f"지방소득세 {won(c['LIT'])} ≠ 소득세의 10% {won(c['IT'] * 0.1)}")
        # A06 연장근로수당 공식
        exp_ot = c["BASE"] / 209 * 1.5 * float(c["overtime_h"] or 0)
        if (c["OT"] > 0 or exp_ot > 0) and abs(c["OT"] - exp_ot) > max(10, exp_ot * thr("A06", 0.05)):
            add("A06", emp, f"연장근로수당 {won(c['OT'])} ≠ 계산값 {won(exp_ot)} "
                            f"(기본급 {won(c['BASE'])} ÷ 209 × 1.5 × {c['overtime_h']}시간)")
        if p is not None:
            # A08 기본급 변동인데 직급 동일
            if c["BASE"] != p["BASE"] and c["grade"] == p["grade"]:
                add("A08", emp, f"기본급이 {won(p['BASE'])} → {won(c['BASE'])}로 바뀌었지만 직급({c['grade']}) 변동이 없습니다.")
        # A09 비영업 인센티브
        if c["INCENTIVE"] > 0 and c["division"] != "영업본부":
            add("A09", emp, f"{c['division']} 소속인데 영업인센티브 {won(c['INCENTIVE'])}이 지급되었습니다.")

    # A07 직급 내 이상치
    z_thr = thr("A07", 3.5)
    regular = cur["TOTAL_PAY"] - cur["NEWYEAR"] - cur["CHUSEOK"] - cur["PERF"]
    for grade, idx in cur.groupby("grade").groups.items():
        vals = regular.loc[idx]
        if len(vals) < 5 or vals.std() == 0:
            continue
        z = (vals - vals.mean()) / vals.std()
        for emp, zv in z[z.abs() > z_thr].items():
            add("A07", emp, f"{grade} 평균 정기지급액 {won(vals.mean())} 대비 {won(vals[emp])} (Z-score {zv:.1f})")
    return found


# ---------------------------------------------------------------- F2 교차 검증
def cross_check(ctx):
    cur, prv, rules = ctx["cur"], ctx["prv"], ctx["rules"]
    hr, log, emps, allow = ctx["hr_att"], ctx["log_att"], ctx["employees"], ctx["allow"]
    month = ctx["month"]
    found = []

    def add(code, emp, detail):
        r = rules.get(code)
        if r and r.enabled:
            found.append(dict(rule_code=code, category=r.category, severity=r.severity, emp_no=emp, detail=detail))

    def thr(code, default):
        r = rules.get(code)
        return r.threshold if r and r.threshold is not None else default

    for emp, c in cur.iterrows():
        a = hr.loc[emp] if emp in hr.index else None
        if a is not None:
            if abs(float(c["overtime_h"]) - float(a["overtime_h"])) > thr("X01", 0.5):
                add("X01", emp, f"급여 초과근무 {c['overtime_h']}시간 ↔ 근태(정본) {a['overtime_h']}시간")
            exp_ded = c["BASE"] / 21 * int(a["absent_days"])
            if (int(a["absent_days"]) > 0) != (c["ABSENT_DED"] > 0) or \
                    abs(c["ABSENT_DED"] - exp_ded) > max(10, exp_ded * thr("X02", 0.02)):
                add("X02", emp, f"결근공제 {won(c['ABSENT_DED'])} ↔ 근태 결근 {int(a['absent_days'])}일 "
                                f"(기대 공제 {won(exp_ded)})")
            if int(c["late_days"]) != int(a["late_days"]):
                add("X03", emp, f"급여 지각 {int(c['late_days'])}일 ↔ 근태 지각 {int(a['late_days'])}일")
        if emp in prv.index:
            p = prv.loc[emp]
            if (c["grade"] != p["grade"] or c["position"] != p["position"]) and \
                    c["BASE"] == p["BASE"] and c["FIXED"] == p["FIXED"]:
                add("X04", emp, f"{p['grade']}/{p['position']} → {c['grade']}/{c['position']} 변경됐으나 "
                                f"기본급·고정수당 변동이 없습니다.")
        if emp in emps.index:
            e = emps.loc[emp]
            hire = str(e["hire_date"] or "")
            if len(hire) >= 7 and int(hire[5:7]) == month and emp in prv.index and c["FIXED"] <= prv.loc[emp, "FIXED"]:
                add("X05", emp, f"입사기념월({hire})인데 고정수당(근속수당 포함)이 늘지 않았습니다.")
            if e["employment_type"] == "파견직" and emp in allow.index and allow.loc[emp].get("TRANS", 0) > 0:
                add("X06", emp, f"파견직에게 교통비 {won(allow.loc[emp]['TRANS'])}이 지급되고 있습니다.")
            rng = PERF_RANGE.get(c["grade"])
            if c["PERF"] > 0 and rng and e["annual_salary"]:
                ratio = c["PERF"] * 2 / e["annual_salary"]  # 7월·12월 2회 분할 지급 기준 연환산
                if ratio < rng[0] * 0.85 or ratio > rng[1] * 1.15:
                    add("X07", emp, f"성과급 연환산 {ratio:.1%} (연봉 {won(e['annual_salary'])}) — "
                                    f"{c['grade']} 기준 {rng[0]:.0%}~{rng[1]:.0%} 벗어남")
        if log is not None and emp in log.index:
            if abs(float(c["overtime_h"]) - float(log.loc[emp, "overtime_h"])) > thr("X08", 2):
                add("X08", emp, f"급여 초과근무 {c['overtime_h']}시간 ↔ 출퇴근 로그 {log.loc[emp, 'overtime_h']}시간")
    return found


# ---------------------------------------------------------------- F2 원인 판별
def determine_causes(ctx):
    cur, prv, tpls = ctx["cur"], ctx["prv"], ctx["templates"]
    emps, month, absent_dates = ctx["employees"], ctx["month"], ctx["absent_dates"]
    out = []

    def add(emp, code, item, effect, **kw):
        t = tpls.get(code)
        base = dict(month=month, **kw)
        msg = render_tpl(t.employee_msg_tpl, **base) if t else ""
        script = render_tpl(t.agent_script_tpl, **base) if t else ""
        evidence = {k: v for k, v in kw.items() if isinstance(v, (int, float, str))}
        evidence["agent_script"] = script
        out.append(dict(emp_no=emp, cause_code=code, item_code=item, amount_effect=int(effect),
                        message=msg, evidence=json.dumps(evidence, ensure_ascii=False)))

    for emp in cur.index.intersection(prv.index):
        c, p = cur.loc[emp], prv.loc[emp]
        d = {i: int(c[i]) - int(p[i]) for i in ALL_ITEMS}
        if all(v == 0 for v in d.values()):
            continue
        explained = 0
        promoted = c["grade"] != p["grade"] or c["position"] != p["position"]

        d_time = d["OT"] + d["NIGHT"] + d["HOLIDAY"]
        if d_time:
            add(emp, "C01", "OT", d_time, prev_h=_h(p["overtime_h"]), curr_h=_h(c["overtime_h"]), diff=d_time)
            explained += d_time
        if d["ABSENT_DED"] or c["ABSENT_DED"]:
            dates = absent_dates.get(emp, [])
            date_txt = f"({', '.join(x[5:].replace('-', '/') for x in dates)})" if dates else ""
            add(emp, "C02", "ABSENT_DED", -d["ABSENT_DED"], days=int(c["absent_days"]), dates=date_txt,
                amount=int(c["ABSENT_DED"]), prev_amount=int(p["ABSENT_DED"]), prev_days=int(p["absent_days"]))
            explained -= d["ABSENT_DED"]
        for code_item, nm in [("NEWYEAR", "설날 상여"), ("CHUSEOK", "추석 상여")]:
            if d[code_item]:
                add(emp, "C03", code_item, d[code_item], name=nm, amount=d[code_item])
                explained += d[code_item]
        if d["PERF"]:
            pg = emps.loc[emp, "perf_grade"] if emp in emps.index else None
            add(emp, "C04", "PERF", d["PERF"], amount=d["PERF"], perf_grade=pg or "")
            explained += d["PERF"]
        if d["INCENTIVE"]:
            add(emp, "C05", "INCENTIVE", d["INCENTIVE"], diff=d["INCENTIVE"])
            explained += d["INCENTIVE"]
        if promoted:
            parts = []
            if c["grade"] != p["grade"]:
                parts.append(f"{p['grade']}→{c['grade']} 승진")
            if c["position"] != p["position"]:
                parts.append(f"직책 변경({p['position']}→{c['position']})")
            diff = d["BASE"] + d["FIXED"]
            add(emp, "C06", "BASE", diff, change=", ".join(parts), diff=diff)
            explained += diff
        elif d["FIXED"]:
            add(emp, "C07", "FIXED", d["FIXED"], diff=d["FIXED"])
            explained += d["FIXED"]
        if d["TOTAL_DED"]:
            add(emp, "C08", "TOTAL_DED", -d["TOTAL_DED"], diff=d["TOTAL_DED"])
            explained -= d["TOTAL_DED"]

        unexplained = []
        if d["BASE"] and not promoted:
            unexplained.append(f"기본급 {won(d['BASE'])}")
            explained += d["BASE"]
        residual = d["NET"] - explained
        if abs(residual) > 1000:
            unexplained.append(f"설명되지 않는 실수령 차이 {won(residual)}")
        if unexplained:
            add(emp, "C99", "NET", residual if abs(residual) > 1000 else d["BASE"], items=", ".join(unexplained))
    return out


# ---------------------------------------------------------------- 실행
def build_context(period, prev):
    cur, dup_rows, dup_lines = load_period_frame(period.id)
    prv, _, _ = load_period_frame(prev.id)
    employees = _read("SELECT * FROM employees").set_index("emp_no")
    allow = _read("SELECT emp_no, item_code, amount FROM employee_allowances")
    allow = allow.pivot_table(index="emp_no", columns="item_code", values="amount", aggfunc="first") \
        if len(allow) else pd.DataFrame()
    hr = _read("SELECT * FROM attendance_monthly WHERE source='HR' AND year=? AND month=?",
               (period.year, period.month)).drop_duplicates("emp_no").set_index("emp_no")
    log = _read("SELECT * FROM attendance_monthly WHERE source='LOG' AND year=? AND month=?",
                (period.year, period.month)).drop_duplicates("emp_no").set_index("emp_no")
    from .policies import rates_for
    rates = rates_for(period.year, period.month)
    prefix = f"{period.year}-{period.month:02d}-"
    absent = defaultdict(list)
    for r in db.session.execute(select(AttendanceDaily.emp_no, AttendanceDaily.date)
                                .where(AttendanceDaily.date.like(prefix + "%"), AttendanceDaily.status == "결근")
                                .order_by(AttendanceDaily.date)):
        absent[r.emp_no].append(r.date)
    return dict(cur=cur, prv=prv, dup_rows=dup_rows, dup_lines=dup_lines, employees=employees, allow=allow,
                hr_att=hr, log_att=log if len(log) else None, month=period.month, rules=_rules(),
                item_names={i.code: i.name for i in db.session.scalars(select(PayItem))},
                templates={t.cause_code: t for t in db.session.scalars(select(CauseTemplate))},
                absent_dates=absent, rates=rates)


def run_analysis(period_id, prev_period_id, user="system"):
    t0 = time.time()
    period, prev = db.session.get(PayPeriod, period_id), db.session.get(PayPeriod, prev_period_id)
    if not period or not prev:
        raise ValueError("대상 월을 찾을 수 없습니다.")
    if period.status == "확정":
        raise ValueError(f"{period.label_kr}는 확정되어 다시 분석할 수 없습니다.")
    ctx = build_context(period, prev)
    cfg = current_app.config
    variances = compute_variances(ctx["cur"], ctx["prv"], cfg["MAJOR_RATE"], cfg["MAJOR_AMOUNT"])
    anomalies = detect_anomalies(ctx) + cross_check(ctx)
    causes = determine_causes(ctx)

    # 기존 처리 상태(정상/수정필요 + 의견)는 같은 사원·규칙이면 이어받는다
    keep = {(a.emp_no, a.rule_code, a.detail): a for a in
            db.session.scalars(select(Anomaly).where(Anomaly.period_id == period_id, Anomaly.status != "미확인"))}
    for tbl in (Variance, Anomaly, Cause):
        db.session.execute(delete(tbl).where(tbl.period_id == period_id))
    for v in variances:
        v.update(period_id=period_id, prev_period_id=prev_period_id)
    for a in anomalies:
        a["period_id"] = period_id
        old = keep.get((a["emp_no"], a["rule_code"], a["detail"]))
        if old:
            a.update(status=old.status, comment=old.comment, handled_by=old.handled_by, handled_at=old.handled_at)
    for c in causes:
        c["period_id"] = period_id
    if variances:
        db.session.execute(insert(Variance), variances)
    if anomalies:
        db.session.execute(insert(Anomaly), anomalies)
    if causes:
        db.session.execute(insert(Cause), causes)
    period.status = "검수중"
    run = AnalysisRun(period_id=period_id, prev_period_id=prev_period_id, run_by=user,
                      elapsed_sec=round(time.time() - t0, 2))
    db.session.add(run)
    db.session.commit()
    return dict(variances=len(variances), anomalies=len(anomalies), causes=len(causes),
                elapsed=run.elapsed_sec, by_rule=Counter(a["rule_code"] for a in anomalies))


def previous_period(period):
    y, m = (period.year, period.month - 1) if period.month > 1 else (period.year - 1, 12)
    return db.session.scalar(select(PayPeriod).where(PayPeriod.year == y, PayPeriod.month == m))


def latest_run(period_id):
    return db.session.scalar(select(AnalysisRun).where(AnalysisRun.period_id == period_id)
                             .order_by(AnalysisRun.id.desc()))
