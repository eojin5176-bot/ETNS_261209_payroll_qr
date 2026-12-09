"""데이터베이스 표(테이블) 정의 — PRD 5장."""
from datetime import datetime

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def now():
    return datetime.now()


class User(db.Model, UserMixin):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    login_id = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    name = db.Column(db.String(50), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # ADMIN / AGENT / REVIEWER
    active = db.Column(db.Boolean, default=True)

    ROLE_NAMES = {"ADMIN": "급여 관리자", "AGENT": "응대 담당자", "REVIEWER": "검토자"}

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)

    @property
    def role_name(self):
        return self.ROLE_NAMES.get(self.role, self.role)


class Employee(db.Model):
    __tablename__ = "employees"
    emp_no = db.Column(db.String(10), primary_key=True)
    name = db.Column(db.String(50), nullable=False, index=True)
    gender = db.Column(db.String(5))
    birth_date = db.Column(db.String(10))
    birth6_hash = db.Column(db.String(256))
    division = db.Column(db.String(30))
    team = db.Column(db.String(30))
    grade = db.Column(db.String(20))
    position = db.Column(db.String(20))
    hire_date = db.Column(db.String(10))
    employment_type = db.Column(db.String(10))
    annual_salary = db.Column(db.Integer)
    perf_grade = db.Column(db.String(5))
    status = db.Column(db.String(10), default="재직")
    client_code = db.Column(db.String(10), index=True)  # 소속 고객사 (clients.code)
    email = db.Column(db.String(120))  # 급여명세서 메일 송부용 (임직원 이메일 명단 업로드로 등록)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)


class EmployeeAllowance(db.Model):
    """고정수당 세부(식대·교통비·직책수당 등) — 급여 상세 파일 기준."""
    __tablename__ = "employee_allowances"
    id = db.Column(db.Integer, primary_key=True)
    emp_no = db.Column(db.String(10), db.ForeignKey("employees.emp_no"), index=True)
    item_code = db.Column(db.String(20), nullable=False)
    amount = db.Column(db.Integer, default=0)


class PayPeriod(db.Model):
    __tablename__ = "pay_periods"
    id = db.Column(db.Integer, primary_key=True)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(10), default="업로드")  # 업로드 / 검수중 / 확정
    confirmed_at = db.Column(db.DateTime)
    confirmed_by = db.Column(db.String(50))
    __table_args__ = (db.UniqueConstraint("year", "month"),)

    @property
    def label(self):
        return f"{self.year}-{self.month:02d}"

    @property
    def label_kr(self):
        return f"{self.year}년 {self.month}월"


class PayItem(db.Model):
    """급여 항목 사전 (항목 의미·계산 방식 설명 포함)."""
    __tablename__ = "pay_item_master"
    code = db.Column(db.String(20), primary_key=True)
    name = db.Column(db.String(30), nullable=False)
    category = db.Column(db.String(10), nullable=False)  # 지급 / 차감 / 공제 / 합계 / 고정세부
    is_taxable = db.Column(db.Boolean, default=True)
    sort_order = db.Column(db.Integer, default=0)
    easy_desc = db.Column(db.Text)
    formula_desc = db.Column(db.Text)
    source_column = db.Column(db.String(50))


class PayrollSnapshot(db.Model):
    """사원×월 급여 1행 (중복 탐지를 위해 사원·월 고유 제약을 두지 않음)."""
    __tablename__ = "payroll_snapshot"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, db.ForeignKey("pay_periods.id"), index=True)
    emp_no = db.Column(db.String(10), index=True)
    name = db.Column(db.String(50))
    division = db.Column(db.String(30))
    team = db.Column(db.String(30))
    grade = db.Column(db.String(20))
    position = db.Column(db.String(20))
    total_pay = db.Column(db.Integer)
    total_deduct = db.Column(db.Integer)
    net_pay = db.Column(db.Integer)
    overtime_h = db.Column(db.Float)
    late_days = db.Column(db.Integer)
    absent_days = db.Column(db.Integer)
    upload_id = db.Column(db.Integer, db.ForeignKey("uploads.id"))


class PayrollLine(db.Model):
    """급여 항목 데이터 (세로형: 사원×월×항목 1행)."""
    __tablename__ = "payroll_lines"
    id = db.Column(db.Integer, primary_key=True)
    snapshot_id = db.Column(db.Integer, db.ForeignKey("payroll_snapshot.id", ondelete="CASCADE"), index=True)
    period_id = db.Column(db.Integer, index=True)
    emp_no = db.Column(db.String(10))
    item_code = db.Column(db.String(20))
    amount = db.Column(db.Integer, default=0)
    __table_args__ = (db.Index("ix_line_period_emp_item", "period_id", "emp_no", "item_code"),)


class AttendanceMonthly(db.Model):
    __tablename__ = "attendance_monthly"
    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(10))  # HR(인사 정본) / LOG(출퇴근 로그)
    emp_no = db.Column(db.String(10), index=True)
    year = db.Column(db.Integer)
    month = db.Column(db.Integer)
    work_days = db.Column(db.Integer)
    absent_days = db.Column(db.Integer)
    late_days = db.Column(db.Integer)
    avg_late_min = db.Column(db.Float)
    overtime_h = db.Column(db.Float)
    remote_days = db.Column(db.Integer)


class AttendanceDaily(db.Model):
    __tablename__ = "attendance_daily"
    id = db.Column(db.Integer, primary_key=True)
    emp_no = db.Column(db.String(10), index=True)
    date = db.Column(db.String(10), index=True)
    weekday = db.Column(db.String(2))
    check_in = db.Column(db.String(5))
    check_out = db.Column(db.String(5))
    is_late = db.Column(db.Boolean)
    late_min = db.Column(db.Integer)
    overtime_h = db.Column(db.Float)
    status = db.Column(db.String(10))
    note = db.Column(db.String(100))


class Upload(db.Model):
    __tablename__ = "uploads"
    id = db.Column(db.Integer, primary_key=True)
    file_name = db.Column(db.String(200))
    file_hash = db.Column(db.String(64), unique=True)
    data_type = db.Column(db.String(20))
    row_count = db.Column(db.Integer)
    uploaded_by = db.Column(db.String(50))
    uploaded_at = db.Column(db.DateTime, default=now)
    client_code = db.Column(db.String(10))


class DetectRule(db.Model):
    __tablename__ = "detect_rules"
    code = db.Column(db.String(5), primary_key=True)
    category = db.Column(db.String(10))  # 중복 / 누락 / 이상금액 / 교차검증
    name = db.Column(db.String(200))
    severity = db.Column(db.String(5))  # 높음 / 중간 / 낮음
    threshold = db.Column(db.Float)
    enabled = db.Column(db.Boolean, default=True)
    note = db.Column(db.String(200))


class AnalysisRun(db.Model):
    __tablename__ = "analysis_runs"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, db.ForeignKey("pay_periods.id"))
    prev_period_id = db.Column(db.Integer, db.ForeignKey("pay_periods.id"))
    run_at = db.Column(db.DateTime, default=now)
    run_by = db.Column(db.String(50))
    elapsed_sec = db.Column(db.Float)
    period = db.relationship("PayPeriod", foreign_keys=[period_id])
    prev_period = db.relationship("PayPeriod", foreign_keys=[prev_period_id])


class Variance(db.Model):
    __tablename__ = "variances"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, index=True)
    prev_period_id = db.Column(db.Integer)
    emp_no = db.Column(db.String(10), index=True)
    item_code = db.Column(db.String(20))
    prev_amount = db.Column(db.Integer)
    curr_amount = db.Column(db.Integer)
    diff = db.Column(db.Integer)
    diff_rate = db.Column(db.Float)
    tag = db.Column(db.String(10))
    is_major = db.Column(db.Boolean, default=False)


class Anomaly(db.Model):
    __tablename__ = "anomalies"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, index=True)
    emp_no = db.Column(db.String(10), index=True)
    rule_code = db.Column(db.String(5))
    category = db.Column(db.String(10))
    severity = db.Column(db.String(5))
    detail = db.Column(db.Text)
    status = db.Column(db.String(10), default="미확인")  # 미확인 / 확인중 / 정상 / 수정필요
    comment = db.Column(db.Text)
    handled_by = db.Column(db.String(50))
    handled_at = db.Column(db.DateTime)


class Cause(db.Model):
    __tablename__ = "causes"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, index=True)
    emp_no = db.Column(db.String(10), index=True)
    cause_code = db.Column(db.String(5))
    item_code = db.Column(db.String(20))
    amount_effect = db.Column(db.Integer)
    message = db.Column(db.Text)
    evidence = db.Column(db.Text)  # JSON 문자열


class CauseTemplate(db.Model):
    __tablename__ = "cause_templates"
    cause_code = db.Column(db.String(5), primary_key=True)
    name = db.Column(db.String(50))
    employee_msg_tpl = db.Column(db.Text)
    agent_script_tpl = db.Column(db.Text)
    check_points = db.Column(db.Text)
    follow_up = db.Column(db.Text)


class AuditReport(db.Model):
    __tablename__ = "audit_reports"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, db.ForeignKey("pay_periods.id"))
    prev_period_id = db.Column(db.Integer)
    version = db.Column(db.Integer, default=1)
    status = db.Column(db.String(10), default="작성")  # 작성 / 검토요청 / 반려 / 확정
    summary_json = db.Column(db.Text)
    file_path = db.Column(db.String(300))
    created_by = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now)
    reviewer_comment = db.Column(db.Text)
    approved_by = db.Column(db.String(50))
    approved_at = db.Column(db.DateTime)
    client_code = db.Column(db.String(10), index=True)  # 고객사별 리포트
    auto = db.Column(db.Boolean, default=False)  # 업로드 후 자동 생성 여부
    period = db.relationship("PayPeriod")


class ReportHistory(db.Model):
    __tablename__ = "report_history"
    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey("audit_reports.id"), index=True)
    action = db.Column(db.String(20))
    actor = db.Column(db.String(50))
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now)


class QrToken(db.Model):
    __tablename__ = "qr_tokens"
    token = db.Column(db.String(64), primary_key=True)
    emp_no = db.Column(db.String(10), index=True)
    period_id = db.Column(db.Integer, index=True)
    created_at = db.Column(db.DateTime, default=now)
    expires_at = db.Column(db.DateTime)
    revoked = db.Column(db.Boolean, default=False)
    fail_count = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.DateTime)


class Inquiry(db.Model):
    __tablename__ = "inquiries"
    id = db.Column(db.Integer, primary_key=True)
    emp_no = db.Column(db.String(10), index=True)
    period_id = db.Column(db.Integer)
    channel = db.Column(db.String(10))  # 전화 / 메신저 / 이메일 / QR폼
    type = db.Column(db.String(20))
    question = db.Column(db.Text)
    answer = db.Column(db.Text)
    status = db.Column(db.String(10), default="접수")  # 접수 / 답변완료 / 정정필요
    agent_name = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now)
    closed_at = db.Column(db.DateTime)


class AccessLog(db.Model):
    __tablename__ = "access_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor = db.Column(db.String(80))
    emp_no = db.Column(db.String(10))
    action = db.Column(db.String(50))
    ip = db.Column(db.String(45))
    success = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now)


class MailLog(db.Model):
    """급여명세서·QR 메일 송부 기록."""
    __tablename__ = "mail_logs"
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.String(32), index=True)
    period_id = db.Column(db.Integer, index=True)
    emp_no = db.Column(db.String(10), index=True)
    to_addr = db.Column(db.String(120))
    mode = db.Column(db.String(10))  # 테스트 / 실제
    status = db.Column(db.String(10), default="대기")  # 대기 / 성공 / 실패 / 건너뜀
    error = db.Column(db.String(300))
    sent_by = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now)
    sent_at = db.Column(db.DateTime)


class Client(db.Model):
    """고객사 — Etners에 급여 업무를 맡긴 기업."""
    __tablename__ = "clients"
    code = db.Column(db.String(10), primary_key=True)
    name = db.Column(db.String(60), nullable=False)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=now)


class UserClient(db.Model):
    """담당자 ↔ 담당 고객사."""
    __tablename__ = "user_clients"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, index=True)
    client_code = db.Column(db.String(10), index=True)


class ClientPeriod(db.Model):
    """고객사별 급여 월 확정 상태 (리포트 승인 시 기록)."""
    __tablename__ = "client_periods"
    id = db.Column(db.Integer, primary_key=True)
    period_id = db.Column(db.Integer, index=True)
    client_code = db.Column(db.String(10), index=True)
    status = db.Column(db.String(10), default="확정")
    confirmed_at = db.Column(db.DateTime)
    confirmed_by = db.Column(db.String(50))


class PolicyChange(db.Model):
    """세법·4대보험·최저임금 등 급여에 영향을 주는 제도 변경 (seeds/policy_changes.csv + 화면에서 추가)."""
    __tablename__ = "policy_changes"
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(40), unique=True)
    category = db.Column(db.String(20))  # 세법 / 4대보험 / 최저임금 / 노동법 / 기타
    title = db.Column(db.String(200))
    effective_date = db.Column(db.Date, index=True)
    before = db.Column(db.String(200))
    after = db.Column(db.String(200))
    easy_desc = db.Column(db.Text)
    impact = db.Column(db.String(20), default="NONE")  # MIN_WAGE / RATE / LTC / NP_CAP / NONE
    params = db.Column(db.Text, default="{}")
    source_name = db.Column(db.String(100))
    source_url = db.Column(db.String(300))
    verified = db.Column(db.Boolean, default=False)  # 공식 자료로 확인했는지
    apply_check = db.Column(db.Boolean, default=True)  # 급여 검수(4대보험 재계산 규칙)에 반영할지
    checked_on = db.Column(db.Date)
    created_by = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now)


class PolicyRead(db.Model):
    __tablename__ = "policy_reads"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, index=True)
    policy_id = db.Column(db.Integer, index=True)
    read_at = db.Column(db.DateTime, default=now)


class ClientSchedule(db.Model):
    """고객사별 급여 일정 — 자료 제출 기한과 급여 지급일 (매달 같은 날)."""
    __tablename__ = "client_schedules"
    client_code = db.Column(db.String(10), primary_key=True)
    submit_day = db.Column(db.Integer, default=10)  # 급여 월의 며칠까지 자료를 받는지 (31 = 말일)
    pay_day = db.Column(db.Integer, default=25)  # 지급일 (31 = 말일)
    pay_next_month = db.Column(db.Boolean, default=False)  # 다음 달에 지급 (예: 11월분을 12월 10일에)
    contact = db.Column(db.String(100))  # 고객사 급여 담당자 (이름·연락 방법)
    updated_by = db.Column(db.String(50))
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)


class HrEvent(db.Model):
    """인사 변동 — 입사·퇴사·휴직·복직. 급여 반영 여부는 services/ops.py가 급여 데이터로 확인."""
    __tablename__ = "hr_events"
    id = db.Column(db.Integer, primary_key=True)
    client_code = db.Column(db.String(10), index=True)
    emp_no = db.Column(db.String(10), index=True)
    name = db.Column(db.String(50))
    event_type = db.Column(db.String(5))  # 입사 / 퇴사 / 휴직 / 복직
    event_date = db.Column(db.String(10))  # YYYY-MM-DD
    note = db.Column(db.String(200))
    source = db.Column(db.String(10), default="직접 등록")  # 직접 등록 / 인사자료
    done = db.Column(db.Boolean, default=False)  # 담당자가 '처리 완료'로 확인
    created_by = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=now)


class ClientNote(db.Model):
    """고객사별 급여 산정 기준·수당·공제 기준·업무 특이사항."""
    __tablename__ = "client_notes"
    id = db.Column(db.Integer, primary_key=True)
    client_code = db.Column(db.String(10), index=True)
    category = db.Column(db.String(10))  # 산정 기준 / 수당 기준 / 공제 기준 / 업무 특이사항
    title = db.Column(db.String(100))
    content = db.Column(db.Text)
    effective_from = db.Column(db.String(10))  # 적용 시작 (YYYY-MM)
    active = db.Column(db.Boolean, default=True)
    updated_by = db.Column(db.String(50))
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)


class ChangeLog(db.Model):
    """설정·기준 변경 이력 (누가 언제 무엇을 어떻게 바꿨는지)."""
    __tablename__ = "change_logs"
    id = db.Column(db.Integer, primary_key=True)
    client_code = db.Column(db.String(10), index=True)  # 공통 설정이면 비움
    target = db.Column(db.String(20))  # 급여 일정 / 기준·특이사항 / 탐지 규칙 / 급여 항목 설명 / 인사 변동
    target_name = db.Column(db.String(120))
    action = db.Column(db.String(10))  # 등록 / 수정 / 보관 / 삭제
    before = db.Column(db.Text)
    after = db.Column(db.Text)
    reason = db.Column(db.String(200))
    changed_by = db.Column(db.String(50))
    changed_at = db.Column(db.DateTime, default=now)
