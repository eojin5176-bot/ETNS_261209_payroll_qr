"""F2-3 검수 리포트 — 요약 계산과 엑셀 파일 생성."""
import json
from datetime import datetime

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select

from ..extensions import db
from ..models import Anomaly, AuditReport, Cause, Client, PayrollSnapshot, ReportHistory
from . import clients as CL
from . import summary as S

HEAD_FILL = PatternFill("solid", fgColor="C45C14")
HEAD_FONT = Font(bold=True, color="FFFFFF")
THIN = Side(style="thin", color="D0D0D0")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
SEV_FILL = {"높음": "FDE2E2", "중간": "FFF1D6", "낮음": "EEF2F7"}


def _table(ws, start_row, headers, rows, widths=None):
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=start_row, column=j, value=h)
        c.fill, c.font, c.border = HEAD_FILL, HEAD_FONT, BORDER
        c.alignment = Alignment(horizontal="center", vertical="center")
    for i, r in enumerate(rows, start_row + 1):
        for j, v in enumerate(r, 1):
            c = ws.cell(row=i, column=j, value=v)
            c.border = BORDER
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                c.number_format = "#,##0"
            c.alignment = Alignment(vertical="top", wrap_text=isinstance(v, str) and len(v) > 30)
    if widths:
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    return start_row + len(rows)


def _meta(period_id, scope=None):
    out = {}
    q = select(PayrollSnapshot).where(PayrollSnapshot.period_id == period_id)
    if scope is not None:
        q = q.where(PayrollSnapshot.emp_no.in_(scope))
    for r in db.session.scalars(q.order_by(PayrollSnapshot.id)):
        out.setdefault(r.emp_no, r)
    return out


def build_summary(period, prev, scope=None):
    s = S.analysis_summary(period, prev, scope)
    s["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    return s


def client_label(code):
    c = db.session.get(Client, code) if code else None
    return c.name if c else ""


def report_path(report):
    from flask import current_app
    p = report.period
    out = current_app.config["OUTPUT_DIR"] / "reports"
    out.mkdir(parents=True, exist_ok=True)
    tag = f"_{report.client_code}" if report.client_code else ""
    return out / f"{report.created_at:%Y-%m-%d}_급여검수리포트{tag}_{p.year}{p.month:02d}_v{report.version}.xlsx"


def save_report(period, run, code, user, auto=False):
    """고객사·월 검수 리포트 초안 만들기. 아직 확정 전 초안이 있으면 최신 검수 결과로 새로 고친다."""
    from sqlalchemy import func
    scope = CL.scope_for(code)
    last = db.session.scalar(select(AuditReport).where(AuditReport.period_id == period.id,
                                                       AuditReport.client_code == code)
                             .order_by(AuditReport.version.desc()))
    summary = json.dumps(build_summary(period, run.prev_period, scope), ensure_ascii=False)
    if last and last.status in ("작성", "반려", "검토요청") and auto:
        was = last.status
        last.summary_json, last.prev_period_id, last.created_at = summary, run.prev_period_id, datetime.now()
        last.status, last.auto = "작성", True
        db.session.add(ReportHistory(report_id=last.id, action="자동 갱신", actor=user,
                                     comment="데이터 업로드로 검수 결과를 다시 반영" +
                                             (" — 검토요청을 다시 해 주세요" if was == "검토요청" else "")))
        db.session.flush()
        last.file_path = str(build_excel(last, report_path(last)))
        return last, False
    ver = (db.session.scalar(select(func.max(AuditReport.version)).where(
        AuditReport.period_id == period.id, AuditReport.client_code == code)) or 0) + 1
    r = AuditReport(period_id=period.id, prev_period_id=run.prev_period_id, version=ver, status="작성",
                    created_by=user, created_at=datetime.now(), client_code=code, auto=auto,
                    summary_json=summary)
    db.session.add(r)
    db.session.flush()
    db.session.add(ReportHistory(report_id=r.id, action="자동 작성" if auto else "작성", actor=user))
    db.session.flush()
    r.file_path = str(build_excel(r, report_path(r)))
    return r, True


def build_excel(report, path):
    period = report.period
    prev = db.session.get(type(period), report.prev_period_id)
    s = json.loads(report.summary_json)
    rules, items = S.rules_map(), S.item_map()
    scope = CL.scope_for(report.client_code)
    meta = _meta(period.id, scope)
    wb = Workbook()

    # 1. 표지
    ws = wb.active
    ws.title = "1.표지"
    ws["B2"] = "급여 검수 리포트"
    ws["B2"].font = Font(size=20, bold=True, color="C45C14")
    rows = [("고객사", client_label(report.client_code) or "-"),
            ("대상 월", period.label_kr), ("비교 월", prev.label_kr if prev else "-"),
            ("리포트 버전", f"v{report.version}"), ("상태", report.status),
            ("생성 일시", s["generated_at"]), ("작성자", report.created_by),
            ("검토자(승인)", report.approved_by or ""), ("승인 일시", f"{report.approved_at:%Y-%m-%d %H:%M}"
                                                         if report.approved_at else ""),
            ("검토자 서명", "")]
    for i, (k, v) in enumerate(rows, 4):
        ws.cell(row=i, column=2, value=k).font = Font(bold=True)
        ws.cell(row=i, column=3, value=v).border = BORDER
    ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 18, 40
    ws.row_dimensions[13].height = 40

    # 2. 요약
    ws = wb.create_sheet("2.요약")
    cur, prv = s["cur"], s.get("prv") or {}
    sm = [("인원(명)", prv.get("count"), cur.get("count")), ("총 지급", prv.get("pay"), cur.get("pay")),
          ("총 공제", prv.get("ded"), cur.get("ded")), ("총 실수령", prv.get("net"), cur.get("net"))]
    _table(ws, 1, ["구분", "전월", "당월", "증감"],
           [(k, a, b, (b or 0) - (a or 0)) for k, a, b in sm], [16, 18, 18, 18])
    ws.cell(row=7, column=1, value="이상 탐지·교차검증 건수").font = Font(bold=True)
    _table(ws, 8, ["심각도", "건수"], [(k, v) for k, v in s["severity"].items()])
    ws.cell(row=8, column=4, value=f"원인 미상(C99) 사원: {s['c99_emps']}명").font = Font(bold=True, color="C0392B")

    # 3. 차트
    ws = wb.create_sheet("3.차트")
    _table(ws, 1, ["본부", "전월 지급", "당월 지급"], [(d["name"], d["prv"], d["cur"]) for d in s["divisions"]],
           [14, 18, 18])
    n = len(s["divisions"])
    ch = BarChart()
    ch.title, ch.y_axis.title = "본부별 지급총액 (전월 vs 당월)", "원"
    ch.add_data(Reference(ws, min_col=2, max_col=3, min_row=1, max_row=n + 1), titles_from_data=True)
    ch.set_categories(Reference(ws, min_col=1, min_row=2, max_row=n + 1))
    ch.height, ch.width = 8, 16
    ws.add_chart(ch, "E2")
    r0 = n + 4
    item_rows = [(items[k].name, v) for k, v in s["item_diff"].items()
                 if k in items and items[k].category in ("지급", "차감", "공제") and v]
    _table(ws, r0, ["항목", "증감액"], item_rows)
    if item_rows:
        ch2 = BarChart()
        ch2.type, ch2.title = "bar", "항목별 증감액 (전사 합계)"
        ch2.add_data(Reference(ws, min_col=2, min_row=r0, max_row=r0 + len(item_rows)), titles_from_data=True)
        ch2.set_categories(Reference(ws, min_col=1, min_row=r0 + 1, max_row=r0 + len(item_rows)))
        ch2.height, ch2.width, ch2.legend = 9, 16, None
        ws.add_chart(ch2, "E20")
    r1 = r0 + len(item_rows) + 3
    cause_rows = [(f"{k} {S.CAUSE_NAMES[k]}", v) for k, v in s["causes"].items()]
    _table(ws, r1, ["원인", "건수"], cause_rows)
    ws.freeze_panes = None

    def anomaly_rows(cat_filter):
        rows = db.session.scalars(select(Anomaly).where(Anomaly.period_id == period.id)).all()
        rows = [a for a in rows if cat_filter(a.category) and (scope is None or a.emp_no in scope)]
        rows.sort(key=lambda a: (S.SEVERITY_ORDER.get(a.severity, 9), a.rule_code, a.emp_no))
        return [(a.severity, a.rule_code, rules[a.rule_code].name if a.rule_code in rules else "", a.emp_no,
                 getattr(meta.get(a.emp_no), "name", ""), getattr(meta.get(a.emp_no), "division", ""),
                 a.detail, a.status, a.comment or "", a.handled_by or "") for a in rows]

    heads = ["심각도", "규칙", "규칙명", "사번", "성명", "본부", "내용", "처리상태", "처리의견", "처리자"]
    widths = [8, 7, 36, 10, 9, 12, 60, 10, 30, 10]
    for title, flt in [("4.이상탐지", lambda c: c != "교차검증"), ("5.교차검증", lambda c: c == "교차검증")]:
        ws = wb.create_sheet(title)
        data = anomaly_rows(flt)
        _table(ws, 1, heads, data, widths)
        for i, r in enumerate(data, 2):
            ws.cell(row=i, column=1).fill = PatternFill("solid", fgColor=SEV_FILL.get(r[0], "FFFFFF"))

    # 6. 개인별 주요 변동 및 원인
    ws = wb.create_sheet("6.개인별변동원인")
    causes = [c for c in db.session.scalars(select(Cause).where(Cause.period_id == period.id))
              if scope is None or c.emp_no in scope]
    causes.sort(key=lambda c: (c.cause_code != "C99", c.emp_no, c.cause_code))
    rows = [(c.emp_no, getattr(meta.get(c.emp_no), "name", ""), getattr(meta.get(c.emp_no), "division", ""),
             c.cause_code, S.CAUSE_NAMES.get(c.cause_code, ""), c.amount_effect,
             c.message or json.loads(c.evidence or "{}").get("agent_script", "")) for c in causes]
    _table(ws, 1, ["사번", "성명", "본부", "원인코드", "원인", "실수령 영향(원)", "설명"], rows,
           [10, 9, 12, 9, 16, 15, 90])

    # 7. 검토 의견 및 승인 이력
    ws = wb.create_sheet("7.승인이력")
    hist = db.session.scalars(select(ReportHistory).where(ReportHistory.report_id == report.id)
                              .order_by(ReportHistory.id)).all()
    _table(ws, 1, ["일시", "처리", "처리자", "의견"],
           [(f"{h.created_at:%Y-%m-%d %H:%M}", h.action, h.actor, h.comment or "") for h in hist], [18, 12, 12, 60])
    wb.save(path)
    return path
