"""엑셀 업로드 → SQLite 적재.

원본 엑셀 파일은 읽기만 하고 절대 수정하지 않습니다.
같은 파일(내용 해시 동일)을 다시 올리면 적재를 막습니다.
"""
import hashlib
import hmac
import io

import pandas as pd
from flask import current_app
from sqlalchemy import delete, func, insert, select

from ..extensions import db
from ..models import (Client, AttendanceDaily, AttendanceMonthly, Employee, EmployeeAllowance, PayItem,
                      PayPeriod, PayrollLine, PayrollSnapshot, Upload)

DATA_TYPES = {
    "payroll": "월별 급여 (월별_인건비_이력_데이터)",
    "payroll_detail": "급여 상세·고정수당 세부 (임직원_급여_상세_데이터)",
    "hr": "인사·근태 정본 (직원_근태_인사_데이터)",
    "attendance": "출퇴근 로그 (출퇴근_로그_데이터)",
}
# 파일 유형 자동 판별용 시트 이름
SHEET_HINT = {"월별_지급내역": "payroll", "급여상세": "payroll_detail",
              "직원근태인사데이터": "hr", "출퇴근로그": "attendance"}
SAMPLE_FILES = {
    "hr": "직원_근태_인사_데이터.xlsx",
    "payroll_detail": "임직원_급여_상세_데이터.xlsx",
    "payroll": "월별_인건비_이력_데이터.xlsx",
    "attendance": "출퇴근_로그_데이터.xlsx",
}
HR_YEAR = 2025  # 인사 파일의 월별 근태 컬럼(1월_지각 등)이 가리키는 연도


class LoadError(Exception):
    pass


def birth6_hash(birth6: str) -> str:
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, birth6.encode(), hashlib.sha256).hexdigest()


def to_birth6(birth_date) -> str:
    s = str(birth_date)[:10].replace("-", "")
    return s[2:8] if len(s) >= 8 else ""


def _int(v):
    try:
        if pd.isna(v):
            return 0
        return int(round(float(v)))
    except (TypeError, ValueError):
        return 0


def detect_type(xls: pd.ExcelFile):
    for sheet in xls.sheet_names:
        if sheet in SHEET_HINT:
            return SHEET_HINT[sheet]
    return None


def load_file(file_bytes: bytes, file_name: str, data_type: str | None, user: str) -> dict:
    digest = hashlib.sha256(file_bytes).hexdigest()
    dup = db.session.scalar(select(Upload).where(Upload.file_hash == digest))
    if dup:
        raise LoadError(f"이미 적재된 파일입니다 (파일명: {dup.file_name}, "
                        f"{dup.uploaded_at:%Y-%m-%d %H:%M} 업로드). 같은 파일은 다시 올릴 수 없습니다.")
    try:
        xls = pd.ExcelFile(io.BytesIO(file_bytes))
    except Exception as e:  # noqa: BLE001
        raise LoadError(f"엑셀 파일을 읽을 수 없습니다: {e}") from e
    detected = detect_type(xls)
    data_type = data_type or detected
    if not data_type:
        raise LoadError("파일 유형을 알 수 없습니다. 업로드 화면에서 데이터 유형을 직접 선택해 주세요.")
    if detected and detected != data_type:
        raise LoadError(f"선택한 유형({DATA_TYPES[data_type]})과 파일 내용({DATA_TYPES[detected]})이 다릅니다.")

    from .clients import upload_client_code
    up = Upload(file_name=file_name, file_hash=digest, data_type=data_type, uploaded_by=user, row_count=0,
                client_code=upload_client_code())
    db.session.add(up)
    db.session.flush()
    loader = {"payroll": _load_payroll, "payroll_detail": _load_payroll_detail,
              "hr": _load_hr, "attendance": _load_attendance}[data_type]
    result = loader(xls, up)
    up.row_count = result["rows"]
    db.session.commit()
    result["data_type"] = DATA_TYPES[data_type]
    return result


def _require(df, cols, sheet):
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise LoadError(f"[{sheet}] 시트에 필요한 컬럼이 없습니다: {', '.join(missing)}")


def _load_hr(xls, up):
    df = pd.read_excel(xls, sheet_name="직원근태인사데이터")
    _require(df, ["사원번호", "성명", "생년월일", "부서", "팀", "직급", "직책", "입사일", "고용형태"], "직원근태인사데이터")
    df = df[df["사원번호"].astype(str).str.startswith("EMP")]
    existing = {e.emp_no: e for e in db.session.scalars(select(Employee))}
    for _, r in df.iterrows():
        emp = existing.get(r["사원번호"])
        if emp is None:
            from .clients import upload_client_code
            emp = Employee(emp_no=r["사원번호"], client_code=upload_client_code())
        emp.name = r["성명"]
        emp.gender = r.get("성별")
        emp.birth_date = str(r["생년월일"])[:10]
        emp.birth6_hash = birth6_hash(to_birth6(r["생년월일"]))
        emp.division, emp.team = r["부서"], r["팀"]
        emp.grade = r["직급"]
        emp.position = r["직책"] if pd.notna(r["직책"]) else None
        emp.hire_date = str(r["입사일"])[:10]
        emp.employment_type = r["고용형태"]
        emp.annual_salary = _int(r.get("연봉(원)"))
        emp.perf_grade = r.get("종합_성과등급") if pd.notna(r.get("종합_성과등급")) else None
        from .ops import status_from_events
        emp.status = status_from_events(emp.emp_no) or "재직"  # 등록된 퇴사·휴직은 유지
        db.session.add(emp)
    # 월별 근태(정본) — 지각/결근/초과근무
    db.session.execute(delete(AttendanceMonthly).where(AttendanceMonthly.source == "HR",
                                                       AttendanceMonthly.emp_no.in_(df["사원번호"].tolist())))
    rows = []
    for _, r in df.iterrows():
        for m in range(1, 13):
            if f"{m}월_결근" not in df.columns:
                continue
            rows.append(dict(source="HR", emp_no=r["사원번호"], year=HR_YEAR, month=m,
                             absent_days=_int(r.get(f"{m}월_결근")), late_days=_int(r.get(f"{m}월_지각")),
                             overtime_h=float(r.get(f"{m}월_초과근무(h)") or 0)))
    if rows:
        db.session.execute(insert(AttendanceMonthly), rows)
    return {"rows": len(df), "message": f"임직원 {len(df)}명, 월별 근태 {len(rows)}건을 적재했습니다."}


def _load_payroll_detail(xls, up):
    df = pd.read_excel(xls, sheet_name="급여상세")
    df = df[df["사원번호"].astype(str).str.startswith("EMP")]
    items = db.session.scalars(select(PayItem).where(PayItem.category == "고정세부")).all()
    _require(df, ["사원번호"] + [i.source_column for i in items], "급여상세")
    db.session.execute(delete(EmployeeAllowance).where(EmployeeAllowance.emp_no.in_(df["사원번호"].tolist())))
    rows = [dict(emp_no=r["사원번호"], item_code=i.code, amount=_int(r[i.source_column]))
            for _, r in df.iterrows() for i in items]
    db.session.execute(insert(EmployeeAllowance), rows)
    return {"rows": len(df), "message": f"임직원 {len(df)}명의 고정수당 세부 {len(rows)}건을 적재했습니다."}


def _load_payroll(xls, up):
    df = pd.read_excel(xls, sheet_name="월별_지급내역")
    items = db.session.scalars(select(PayItem).where(PayItem.category != "고정세부")).all()
    meta_cols = ["연도", "월", "사원번호", "성명", "본부", "팀", "직급", "직책",
                 "초과근무시간(h)", "지각일수", "결근일수"]
    _require(df, meta_cols + [i.source_column for i in items], "월별_지급내역")
    df = df[df["사원번호"].astype(str).str.startswith("EMP")]
    from . import clients as CL
    code = CL.upload_client_code()
    cname = db.session.get(Client, code).name if db.session.get(Client, code) else code
    owners = dict(db.session.execute(select(Employee.emp_no, Employee.client_code).where(
        Employee.emp_no.in_(df["사원번호"].unique().tolist()))).all())
    other = sorted({c for c in owners.values() if c and c != code})
    if other:
        names = ", ".join(db.session.get(Client, c).name if db.session.get(Client, c) else c for c in other)
        raise LoadError(f"이 파일에 다른 고객사({names}) 직원이 들어 있습니다. 위쪽 메뉴에서 업로드할 고객사를 "
                        f"확인해 주세요. (지금 선택: {cname})")
    scope = CL.emp_nos(code)

    next_snap = (db.session.scalar(select(func.max(PayrollSnapshot.id))) or 0) + 1
    periods_loaded = []
    for (y, m), g in df.groupby(["연도", "월"]):
        period = db.session.scalar(select(PayPeriod).where(PayPeriod.year == int(y), PayPeriod.month == int(m)))
        if period and CL.is_confirmed(period.id, code):
            raise LoadError(f"{cname} {period.label_kr} 급여는 이미 확정되어 덮어쓸 수 없습니다.")
        if not period:
            period = PayPeriod(year=int(y), month=int(m))
            db.session.add(period)
            db.session.flush()
        else:  # 같은 고객사·같은 월 재업로드 → 그 고객사 데이터만 교체 (다른 고객사는 그대로)
            mine = list(scope | set(g["사원번호"].tolist()))
            db.session.execute(delete(PayrollLine).where(PayrollLine.period_id == period.id,
                                                         PayrollLine.emp_no.in_(mine)))
            db.session.execute(delete(PayrollSnapshot).where(PayrollSnapshot.period_id == period.id,
                                                             PayrollSnapshot.emp_no.in_(mine)))
            if period.status == "확정":  # 새 고객사 데이터가 들어오면 다시 검수 대상
                period.status = "검수중"
        snaps, lines = [], []
        for _, r in g.iterrows():
            sid = next_snap
            next_snap += 1
            snaps.append(dict(id=sid, period_id=period.id, emp_no=r["사원번호"], name=r["성명"],
                              division=r["본부"], team=r["팀"], grade=r["직급"],
                              position=r["직책"] if pd.notna(r["직책"]) else None,
                              total_pay=_int(r["월_지급합계(원)"]), total_deduct=_int(r["월_공제합계(원)"]),
                              net_pay=_int(r["월_실수령액(원)"]), overtime_h=float(r["초과근무시간(h)"] or 0),
                              late_days=_int(r["지각일수"]), absent_days=_int(r["결근일수"]), upload_id=up.id))
            for it in items:
                lines.append(dict(snapshot_id=sid, period_id=period.id, emp_no=r["사원번호"],
                                  item_code=it.code, amount=_int(r[it.source_column])))
        db.session.execute(insert(PayrollSnapshot), snaps)
        db.session.execute(insert(PayrollLine), lines)
        periods_loaded.append(period.label)
    return {"rows": len(df), "periods": periods_loaded, "client": code,
            "message": f"{cname} 급여 {len(df)}건 ({', '.join(periods_loaded)})을 적재했습니다."}


def _load_attendance(xls, up):
    log = pd.read_excel(xls, sheet_name="출퇴근로그")
    _require(log, ["사원번호", "날짜", "요일", "출근시각", "퇴근시각", "지각여부", "지각분", "초과근무(h)", "근태구분"],
             "출퇴근로그")
    log["날짜"] = pd.to_datetime(log["날짜"]).dt.strftime("%Y-%m-%d")
    dates = log["날짜"].unique().tolist()
    db.session.execute(delete(AttendanceDaily).where(AttendanceDaily.date.in_(dates)))
    rows = [dict(emp_no=r["사원번호"], date=r["날짜"], weekday=r["요일"],
                 check_in=None if pd.isna(r["출근시각"]) else str(r["출근시각"])[:5],
                 check_out=None if pd.isna(r["퇴근시각"]) else str(r["퇴근시각"])[:5],
                 is_late=str(r["지각여부"]).upper() == "Y", late_min=_int(r["지각분"]),
                 overtime_h=float(r["초과근무(h)"] or 0), status=r["근태구분"],
                 note=None if pd.isna(r.get("비고")) else str(r.get("비고")))
            for _, r in log.iterrows()]
    db.session.execute(insert(AttendanceDaily), rows)
    year = int(dates[0][:4]) if dates else HR_YEAR
    msg = f"출퇴근 기록 {len(rows)}건 ({min(dates)} ~ {max(dates)})을 적재했습니다."
    if "월별_개인요약" in xls.sheet_names:
        s = pd.read_excel(xls, sheet_name="월별_개인요약")
        months = s["월"].unique().tolist()
        db.session.execute(delete(AttendanceMonthly).where(AttendanceMonthly.source == "LOG",
                                                           AttendanceMonthly.year == year,
                                                           AttendanceMonthly.month.in_(months)))
        mrows = [dict(source="LOG", emp_no=r["사원번호"], year=year, month=_int(r["월"]),
                      work_days=_int(r["출근일"]), absent_days=_int(r["결근일"]), late_days=_int(r["지각일"]),
                      avg_late_min=float(r["평균지각분"] or 0), overtime_h=float(r["총초과근무"] or 0),
                      remote_days=_int(r["재택일"])) for _, r in s.iterrows()]
        db.session.execute(insert(AttendanceMonthly), mrows)
        msg += f" 월별 요약 {len(mrows)}건 포함."
    return {"rows": len(rows), "message": msg}


def load_sample_data(user="system") -> list[str]:
    """넥스트라인 실습 데이터 폴더의 엑셀 4종을 순서대로 적재."""
    from flask import g

    from .clients import DEFAULT_CODE
    g.upload_client = DEFAULT_CODE  # 실습 데이터는 항상 넥스트라인
    base = current_app.config["SAMPLE_DATA_DIR"]
    msgs = []
    for dtype in ["hr", "payroll_detail", "payroll", "attendance"]:
        path = base / SAMPLE_FILES[dtype]
        if not path.exists():
            msgs.append(f"[건너뜀] 파일 없음: {path}")
            continue
        try:
            res = load_file(path.read_bytes(), path.name, dtype, user)
            msgs.append(f"[완료] {res['message']}")
        except LoadError as e:
            db.session.rollback()
            msgs.append(f"[건너뜀] {path.name}: {e}")
    return msgs
