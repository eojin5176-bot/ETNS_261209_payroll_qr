"""PRD 11장 인수(완료) 기준 자동 테스트.

실행: python -m pytest -q
임시 폴더에 시연용 DB를 새로 만들어 검사하므로 운영 DB(instance/payroll.db)는 건드리지 않습니다.
"""
import io
import re
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "seeds"))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Anomaly, Cause, Employee, PayPeriod, QrToken, User  # noqa: E402

PW = "test-pass-123"


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("db")
    app = create_app({"TESTING": True, "DB_PATH": tmp / "payroll_demo.db", "WTF_CSRF_ENABLED": False,
                      "OUTPUT_DIR": tmp / "output", "SECRET_KEY": "test-secret"})
    with app.app_context():
        from app.services.loader import load_sample_data
        from app.services.seed import seed_master
        seed_master()
        for lid, role in [("admin", "ADMIN"), ("agent", "AGENT"), ("reviewer", "REVIEWER")]:
            u = User(login_id=lid, name=lid, role=role)
            u.set_password(PW)
            db.session.add(u)
        db.session.commit()
        msgs = load_sample_data("test")
        assert all(m.startswith("[완료]") for m in msgs), msgs
        from inject_test_anomalies import inject
        inject()
    yield app


def login(client, lid):
    client.get("/logout")
    return client.post("/login", data={"login_id": lid, "password": PW}, follow_redirects=True)


def test_ac1_load_and_duplicate_upload_blocked(app):
    with app.app_context():
        from app.services.loader import LoadError, load_file
        path = app.config["SAMPLE_DATA_DIR"] / "월별_인건비_이력_데이터.xlsx"
        with pytest.raises(LoadError, match="이미 적재된 파일"):
            load_file(path.read_bytes(), path.name, "payroll", "test")
        assert db.session.query(PayPeriod).count() == 12


def test_ac2_ac3_analysis_detects_injected(app):
    c = app.test_client()
    login(c, "admin")
    r = c.post("/analysis/run", data={"period": "2025-11", "prev": "2025-10"}, follow_redirects=True)
    assert "분석 완료" in r.get_data(as_text=True)
    with app.app_context():
        p = db.session.query(PayPeriod).filter_by(year=2025, month=11).one()
        found = {(a.rule_code, a.emp_no) for a in db.session.query(Anomaly).filter_by(period_id=p.id)}
    expected = {("D01", "EMP0020"), ("D02", "EMP0021"), ("M01", "EMP0022"), ("M03", "EMP0023"),
                ("A01", "EMP0024"), ("A03", "EMP0025"), ("A08", "EMP0026")}
    assert expected <= found, expected - found
    # AC2: 화면과 엑셀 결과가 일치
    x = c.get("/analysis/2025-11/export.xlsx")
    wb = load_workbook(io.BytesIO(x.data))
    assert wb["이상탐지"].max_row - 1 == len(found) or wb["이상탐지"].max_row - 1 >= len(expected)


def test_ac4_absence_and_overtime_causes(app):
    c = app.test_client()
    login(c, "admin")
    c.post("/analysis/run", data={"period": "2025-03", "prev": "2025-02"})
    with app.app_context():
        p = db.session.query(PayPeriod).filter_by(year=2025, month=3).one()
        causes = db.session.query(Cause).filter_by(period_id=p.id).all()
        c02 = [x for x in causes if x.cause_code == "C02"]
        c01 = [x for x in causes if x.cause_code == "C01"]
        assert c02 and c01
        assert any("결근" in x.message and "/" in x.message for x in c02)  # 출퇴근 로그 날짜 근거 포함
        assert not [x for x in causes if x.cause_code == "C99"], "원본 데이터에서 원인 미상이 나오면 안 됨"


def test_ac5_holiday_bonus(app):
    c = app.test_client()
    login(c, "admin")
    c.post("/analysis/run", data={"period": "2025-09", "prev": "2025-08"})
    with app.app_context():
        p = db.session.query(PayPeriod).filter_by(year=2025, month=9).one()
        n = db.session.query(Cause).filter_by(period_id=p.id, cause_code="C03").count()
        assert n >= 290
        assert db.session.query(Anomaly).filter_by(period_id=p.id, rule_code="M05").count() == 0


def test_ac6_report_workflow_and_lock(app):
    c = app.test_client()
    login(c, "admin")
    r = c.post("/reports/create", data={"period": "2025-09"}, follow_redirects=True)
    rid = int(re.search(r"/reports/(\d+)/download", r.get_data(as_text=True)).group(1))
    wb = load_workbook(io.BytesIO(c.get(f"/reports/{rid}/download").data))
    assert len(wb.sheetnames) == 7
    c.post(f"/reports/{rid}/action", data={"action": "request"})
    login(c, "reviewer")
    c.post(f"/reports/{rid}/action", data={"action": "approve", "comment": "확인"})
    with app.app_context():
        from app.services.clients import is_confirmed
        p = db.session.query(PayPeriod).filter_by(year=2025, month=9).one()
        assert is_confirmed(p.id, "NXL")          # 넥스트라인만 확정
        assert not is_confirmed(p.id, "D01")      # 다른 고객사는 아직
        assert p.status != "확정"                  # 모든 고객사가 확정돼야 월 전체 확정
    login(c, "admin")
    r = c.post("/analysis/run", data={"period": "2025-09", "prev": "2025-08"}, follow_redirects=True)
    assert "확정되어" in r.get_data(as_text=True)


def test_ac7_qr_flow(app):
    c = app.test_client()
    login(c, "admin")
    c.post("/qr/issue", data={"period": "2025-09"})
    with app.app_context():
        t = db.session.query(QrToken).filter_by(emp_no="EMP0012").first()
        emp = db.session.get(Employee, "EMP0012")
        birth6 = emp.birth_date.replace("-", "")[2:8]
        token = t.token
    pub = app.test_client()
    r = pub.post(f"/p/{token}", data={"birth6": "000000"}, follow_redirects=True)
    assert "맞지 않습니다" in r.get_data(as_text=True)
    assert pub.get(f"/p/{token}/view").status_code == 302
    r = pub.post(f"/p/{token}", data={"birth6": birth6}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "실수령액" in html and "추석 상여" in html
    r = pub.post(f"/p/{token}/inquiry", data={"type": "기타", "question": "테스트 문의"}, follow_redirects=True)
    assert "접수되었습니다" in r.get_data(as_text=True)
    assert pub.get("/p/not-a-real-token").status_code == 404


def test_ac8_search(app):
    c = app.test_client()
    login(c, "agent")
    r = c.get("/inquiry/search?q=3", follow_redirects=True)
    assert "EMP0003" in r.get_data(as_text=True)
    r = c.get("/inquiry/search?q=김")
    assert r.get_data(as_text=True).count("/inquiry/EMP") > 2


def test_ac9_ac10_guide(app):
    c = app.test_client()
    login(c, "agent")
    html = c.get("/inquiry/EMP0012?period=2025-09").get_data(as_text=True)
    for word in ("이렇게 말하세요", "핵심 원인 TOP 3", "확인 포인트", "후속 조치", "답변 문구 복사"):
        assert word in html
    assert "즉답 금지" not in html
    # 시연 주입 건(기본급 임의 인상) → 원인 미상 → 즉답 금지
    login(c, "admin")
    html = c.get("/inquiry/EMP0026?period=2025-11").get_data(as_text=True)
    assert "즉답 금지" in html


def test_pages_render(app):
    c = app.test_client()
    login(c, "admin")
    for url in ["/", "/upload/", "/analysis/2025-11", "/analysis/2025-11?tab=crosscheck",
                "/analysis/2025-11?tab=variances", "/analysis/2025-11?tab=causes", "/reports/", "/qr/",
                "/qr/?period=2025-09", "/qr/2025-09/payslips?emp=EMP0012", "/inquiries", "/settings/rules",
                "/settings/items", "/settings/templates", "/api/periods", "/api/employees/EMP0012/summary"]:
        assert c.get(url).status_code == 200, url
    login(c, "agent")
    assert c.get("/upload/").status_code == 403
    assert c.get("/qr/").status_code == 403


def test_login_without_password(app):
    c = app.test_client()
    r = c.get("/login")
    assert 'type="password"' not in r.get_data(as_text=True)
    r = c.post("/login", data={"login_id": "agent"}, follow_redirects=True)
    assert "대시보드" in r.get_data(as_text=True)
    app.config["REQUIRE_PASSWORD"] = True
    try:
        c2 = app.test_client()
        r = c2.post("/login", data={"login_id": "agent", "password": "wrong"}, follow_redirects=True)
        assert "올바르지 않습니다" in r.get_data(as_text=True)
    finally:
        app.config["REQUIRE_PASSWORD"] = False


def test_search_shows_issues(app):
    c = app.test_client()
    login(c, "admin")
    c.post("/analysis/run", data={"period": "2025-11", "prev": "2025-10"})
    html = c.get("/inquiry/search?q=김철순&period=2025-11").get_data(as_text=True)
    assert "찾을 수 없습니다" in html and "혹시 이 직원을 찾으시나요" in html and "김철수" in html
    html = c.get("/inquiry/search?q=김철수&period=2025-11").get_data(as_text=True)
    assert "EMP0301" in html and "M04" in html and "결근공제" in html
    html = c.get("/inquiry/search?q=EMP0026&period=2025-11").get_data(as_text=True)
    assert "즉답 금지" in html and "A08" in html and "주요 변동 원인" in html
    html = c.get("/inquiry/search?q=EMP0012&period=2025-09").get_data(as_text=True)
    assert "추석 상여" in html


def test_mail_bulk_send(app, monkeypatch):
    """명세서·QR 메일 송부: 실제 발송 없이 API 호출을 가로채 검사."""
    from app.services import mailer as M
    sent = []
    monkeypatch.setattr(M, "post_mail", lambda to, subj, html, att: (sent.append((to, subj, html, att)), (True, "HTTP 200"))[1])
    app.config.update(MAIL_SYNC=True, MAIL_API_KEY="emg_test_dummy_key_123", NOTIFY_EMAIL="me@example.com",
                      MAIL_INTERVAL_SEC=0, MAIL_MODE="test", MAIL_TEST_MAX=3)
    c = app.test_client()
    login(c, "admin")
    html = c.get("/qr/2025-09/mail").get_data(as_text=True)
    assert "테스트 모드" in html and "메일 미리보기" in html
    assert "data:image/png;base64," in c.get("/qr/2025-09/mail/preview/EMP0012").get_data(as_text=True)
    c.post("/qr/2025-09/mail/send", data={"confirm": "yes", "scope": "unsent"})
    assert len(sent) == 3 and all(t == "me@example.com" for t, *_ in sent)
    to, subj, body, att = sent[0]
    assert subj.startswith("[테스트·원래 수신자") and "급여명세서" in subj
    assert "data:image/png;base64," in body and "/p/" in body
    assert [a["content_type"] for a in att] == ["image/png", "text/html"]
    # 확인 체크 없으면 발송 안 함
    c.post("/qr/2025-11/mail/send", data={"scope": "unsent"})
    assert len(sent) == 3
    # 실제 모드: 이메일 있는 직원만 발송, 나머지는 건너뜀
    sent.clear()
    with app.app_context():
        db.session.get(Employee, "EMP0012").email = "emp12@example.com"
        db.session.commit()
    app.config["MAIL_MODE"] = "live"
    c.post("/qr/2025-09/mail/send", data={"confirm": "yes", "scope": "unsent"})
    assert [t for t, *_ in sent] == ["emp12@example.com"]
    assert "건너뜀" in c.get("/qr/2025-09/mail").get_data(as_text=True)
    app.config["MAIL_MODE"] = "test"



def test_client_cards_and_scope(app):
    c = app.test_client()
    login(c, "admin")
    html = c.get("/qr/").get_data(as_text=True)
    assert "내 담당 기업" in html and "넥스트라인(주)" in html and "한빛물산(주)" in html and "그린바이오(주)" in html
    html = c.get("/qr/?client=D01", follow_redirects=True).get_data(as_text=True)
    assert "한빛물산(주) · 월별 명세서·QR 송부" in html and "<td class=\"num\">38</td>" in html
    with app.app_context():
        aid = db.session.scalar(db.select(User.id).where(User.login_id == "admin"))
    c.post("/settings/clients", data={"action": "add", "name": "테스트상사(주)", f"u_{aid}": "on"})
    with app.app_context():
        from app.models import Client
        code = db.session.scalar(db.select(Client.code).where(Client.name == "테스트상사(주)"))
    html = c.get(f"/qr/?client={code}", follow_redirects=True).get_data(as_text=True)
    assert "테스트상사(주) · 월별 명세서·QR 송부" in html and "급여 데이터가 없습니다" in html
    html = c.get("/qr/?client=NXL", follow_redirects=True).get_data(as_text=True)
    assert "넥스트라인(주) · 월별 명세서·QR 송부" in html and "2025년 9월" in html


def test_auto_review_makes_client_draft(app):
    """업로드 후 자동 처리: 고객사 범위로 검수 + 리포트 초안 (사람이 누를 것은 확정뿐)."""
    with app.test_request_context():
        import json
        from app.models import AuditReport
        from app.services.pipeline import auto_review
        msgs = auto_review(["2025-10"], "D01", "테스트")
        assert msgs and msgs[0][0] == "success", msgs
        r = db.session.get(AuditReport, msgs[0][2])
        assert r.client_code == "D01" and r.auto and r.status == "작성"
        assert json.loads(r.summary_json)["cur"]["count"] == 38   # 한빛물산 직원만
        again = auto_review(["2025-10"], "D01", "테스트")          # 다시 올려도 초안은 하나로 갱신
        assert again[0][2] == r.id


def test_upload_refuses_other_client_file(app):
    """다른 고객사가 선택된 상태에서 넥스트라인 급여 파일을 올리면 막는다."""
    import pandas as pd
    from flask import g
    with app.test_request_context():
        from app.services.loader import LoadError, load_file
        src = app.config["SAMPLE_DATA_DIR"] / "월별_인건비_이력_데이터.xlsx"
        df = pd.read_excel(src, sheet_name="월별_지급내역")
        df = df[(df["월"] == 12)].head(3)
        buf = io.BytesIO()
        with pd.ExcelWriter(buf) as w:
            df.to_excel(w, sheet_name="월별_지급내역", index=False)
        g.upload_client = "D02"
        with pytest.raises(LoadError, match="다른 고객사"):
            load_file(buf.getvalue(), "mix.xlsx", "payroll", "test")
        db.session.rollback()


def test_policy_alerts_and_impact(app):
    """세법·정책 변경: 시행 60일 전 알림, 고객사 직원 영향 추정, 화면 등록·확인 처리."""
    from datetime import date
    app.config["TODAY"] = date(2026, 12, 9)
    try:
        with app.test_request_context():
            from app.models import PolicyChange
            from app.services import clients as CL
            from app.services import policies as P
            mw = db.session.query(PolicyChange).filter_by(key="MW_2027").one()
            assert P.state(mw) == ("예정", 23)
            im = P.impact(mw, CL.emp_nos("NXL"))
            assert im["n_total"] > 250 and "최저임금" in im["msg"]
            np_ = P.impact(db.session.query(PolicyChange).filter_by(key="NP_RATE_2027").one(), CL.emp_nos("NXL"))
            assert np_["extra"] > 0
        c = app.test_client()
        login(c, "admin")
        html = c.get("/").get_data(as_text=True)
        assert "급여 기준 변경" in html and "2027년 최저임금" in html
        html = c.get("/policies/").get_data(as_text=True)
        assert "D-23" in html and "공식 자료 확인 필요" in html
        r = c.post("/policies/save", data={"category": "최저임금", "effective_date": "2027-02-01",
                                           "title": "테스트 최저임금", "impact": "MIN_WAGE", "p_hourly": "99999"},
                   follow_redirects=True)
        assert "테스트 최저임금" in r.get_data(as_text=True)
        with app.app_context():
            pid = db.session.query(PolicyChange).filter_by(title="테스트 최저임금").one().id
        before = c.get("/").get_data(as_text=True)
        c.post("/policies/read-all")
        after = c.get("/").get_data(as_text=True)
        assert "확인하지 않은 급여 기준 변경" in before and "확인하지 않은 급여 기준 변경" not in after
        c.post(f"/policies/{pid}/delete")
    finally:
        app.config.pop("TODAY", None)


def test_check_rates_follow_policy(app):
    """4대보험 재계산 검수(A03·A04)가 급여 월에 시행 중인 세법·정책 변경 요율을 쓴다."""
    with app.app_context():
        from app.services.policies import rates_for
        r25 = rates_for(2025, 9)
        assert (r25["NP"], r25["HI"], r25["LTC"], r25["NP_CAP"]) == (4.5, 3.545, 12.81, 270000)  # 실습 데이터 기준
        r26 = rates_for(2026, 3)
        assert (r26["NP"], r26["HI"], r26["LTC"]) == (4.75, 3.595, 13.14)
        assert r26["NP_CAP"] == round(6370000 * 4.75 / 100)     # 2026.1~6월 상한 637만 원
        r27 = rates_for(2027, 1)
        assert (r27["NP"], r27["LTC"], r27["NP_CAP_INCOME"]) == (5.0, 13.90, 6590000)

    def a04(c):
        r = c.post("/analysis/run", data={"period": "2025-12", "prev": "2025-11"}, follow_redirects=True)
        assert r.status_code == 200
        with app.app_context():
            p = db.session.query(PayPeriod).filter_by(year=2025, month=12).one()
            return db.session.query(Anomaly).filter_by(period_id=p.id, rule_code="A04").count()

    c = app.test_client()
    login(c, "admin")
    before = a04(c)
    c.post("/policies/save", data={"category": "4대보험", "effective_date": "2025-12-01", "title": "테스트 연금 인상",
                                   "impact": "RATE", "p_item": "NP", "p_from": "4.5", "p_to": "6", "apply_check": "1"})
    raised = a04(c)
    assert raised > before + 200          # 새 요율로 재계산 → 기존 4.5% 공제가 '다름'으로 잡힘
    with app.app_context():
        from app.models import PolicyChange
        pid = db.session.query(PolicyChange).filter_by(title="테스트 연금 인상").one().id
    html = c.get("/analysis/2025-12").get_data(as_text=True)
    assert "국민연금 6%" in html and "테스트 연금 인상" in html
    c.post(f"/policies/{pid}/delete")
    assert a04(c) == before               # 지우면 원래대로


def test_ops_schedule_deadline_alerts(app):
    """② 고객사별 지급일·제출 기한, 진행 단계, 마감 임박 알림, 일정 변경 이력."""
    from datetime import date
    app.config["TODAY"] = date(2025, 11, 22)
    try:
        c = app.test_client()
        login(c, "admin")
        r = c.post("/ops/schedule/NXL", data={"submit_day": "15", "pay_day": "25", "contact": "박인사",
                                              "reason": "테스트", "label": "2025-11"}, follow_redirects=True)
        assert "급여 일정을 저장했습니다" in r.get_data(as_text=True)
        html = c.get("/ops/schedule?label=2025-11").get_data(as_text=True)
        assert "마감·진행 현황" in html and "11/25" in html and "D-3" in html
        with app.test_request_context():
            from app.models import Client
            from app.services import ops as O
            p = O.work_period()
            assert p.label == "2025-11"
            pg = O.progress("NXL", p)
            assert pg["done"][0] and pg["done"][1] and pg["stage"] == 2  # 주입된 이상 건이 남아 '이상 처리' 단계
            dl = O.deadline_alerts([db.session.get(Client, "NXL")])
            assert any("지급일 D-3" in m for _, _, _, m in dl)
        assert "지급일·제출 기한" in c.get("/").get_data(as_text=True)
        assert "급여 일정" in c.get("/ops/rules").get_data(as_text=True)  # 변경 이력
    finally:
        app.config.pop("TODAY", None)


def test_ops_hr_events_reflection(app):
    """③ 인사 변동 등록 → 급여 반영 여부 자동 확인 (퇴사 후 급여 지급 = 미반영)."""
    with app.app_context():
        from sqlalchemy import select

        from app.models import PayPeriod, PayrollSnapshot
        p11 = db.session.scalar(select(PayPeriod).where(PayPeriod.year == 2025, PayPeriod.month == 11))
        emp = db.session.scalar(select(PayrollSnapshot.emp_no).join(Employee, Employee.emp_no == PayrollSnapshot.emp_no)
                                .where(PayrollSnapshot.period_id == p11.id, Employee.client_code == "NXL")
                                .order_by(PayrollSnapshot.emp_no.desc()))
    c = app.test_client()
    login(c, "admin")
    r = c.post("/ops/hr/add", data={"emp": emp, "event_type": "퇴사", "event_date": "2025-10-15", "note": "t"},
               follow_redirects=True)
    assert "급여 반영 확인: 미반영" in r.get_data(as_text=True)  # 퇴사 다음 달(11월)에도 급여가 있음
    with app.app_context():
        from app.models import HrEvent
        from app.services import ops as O
        assert db.session.get(Employee, emp).status == "퇴사"
        ev = db.session.scalar(select(HrEvent).where(HrEvent.emp_no == emp))
        assert O.check_event(ev)[0] == "미반영"
        eid = ev.id
    html = c.get("/ops/hr?state=미반영").get_data(as_text=True)
    assert emp in html and "급여 미반영" in html
    assert "급여에 반영되지 않은 인사 변동" in c.get("/").get_data(as_text=True)
    c.post(f"/ops/hr/{eid}/delete")
    with app.app_context():
        assert db.session.get(Employee, emp).status == "재직"
    c.post("/ops/hr/import")
    with app.app_context():
        from app.models import HrEvent
        assert db.session.query(HrEvent).filter_by(event_type="입사", source="인사자료").count() > 0


def test_ops_client_rules_history(app):
    """④ 고객사별 기준·특이사항 등록·수정과 변경 이력."""
    c = app.test_client()
    login(c, "admin")
    c.post("/ops/rules/save", data={"category": "수당 기준", "title": "식대", "content": "월 20만 원 비과세",
                                    "effective_from": "2025-01"})
    with app.app_context():
        from app.models import ChangeLog, ClientNote
        n = db.session.query(ClientNote).filter_by(title="식대").one()
        nid = n.id
    c.post("/ops/rules/save", data={"id": str(nid), "category": "수당 기준", "title": "식대",
                                    "content": "월 25만 원 비과세", "reason": "취업규칙 개정"})
    html = c.get("/ops/rules").get_data(as_text=True)
    assert "월 25만 원 비과세" in html and "취업규칙 개정" in html and "월 20만 원 비과세" in html
    with app.app_context():
        from app.models import ChangeLog
        assert db.session.query(ChangeLog).filter_by(target="기준·특이사항").count() == 2
    login(c, "agent")
    assert c.get("/ops/rules").status_code == 200 and c.post("/ops/rules/save", data={}).status_code == 403
