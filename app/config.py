"""앱 설정 — 값은 .env 파일에서 읽어옵니다."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-secret")
    DB_PATH = Path(os.getenv("DB_PATH", BASE_DIR / "instance" / "payroll.db"))
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{DB_PATH.as_posix()}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 30 * 1024 * 1024  # 업로드 최대 30MB
    PERMANENT_SESSION_LIFETIME = 30 * 60  # 세션 30분
    SAMPLE_DATA_DIR = Path(os.getenv("SAMPLE_DATA_DIR", r"C:\workspace_claude\11_nextline_practice\data"))
    QR_BASE_URL = os.getenv("QR_BASE_URL", "http://127.0.0.1:5000").rstrip("/")
    QR_VALID_DAYS = int(os.getenv("QR_VALID_DAYS", "60"))
    # 관리 화면 로그인 시 비밀번호 확인 여부 (기본: 비밀번호 없이 계정 선택만으로 로그인)
    REQUIRE_PASSWORD = os.getenv("REQUIRE_PASSWORD", "false").lower() in ("1", "true", "yes")
    # 급여명세서 메일 송부 (Etners Mail Gate)
    MAIL_API_URL = os.getenv("MAIL_API_URL", "")  # 사내 Mail Gate 주소는 .env에
    MAIL_API_KEY = os.getenv("MAIL_API_KEY", "")
    NOTIFY_EMAIL = os.getenv("NOTIFY_EMAIL", "")  # 테스트 모드 수신 주소 (담당자 본인)
    MAIL_MODE = os.getenv("MAIL_MODE", "test").lower()  # test: 모두 담당자 본인에게 / live: 임직원에게
    MAIL_TEST_MAX = int(os.getenv("MAIL_TEST_MAX", "3"))
    MAIL_INTERVAL_SEC = float(os.getenv("MAIL_INTERVAL_SEC", "1.0"))
    # 브랜드: 서비스 운영사(우리 회사)와 고객사(급여를 맡긴 기업)
    # 시연 기준일 (예: 2025-12-18) — 시연 데이터(2025년)에 맞춰 마감 D-day·정책 알림을 계산. 비우면 오늘 날짜
    TODAY = (__import__("datetime").date.fromisoformat(os.getenv("DEMO_TODAY")) if os.getenv("DEMO_TODAY") else None)
    COMPANY_NAME = os.getenv("COMPANY_NAME", "Etners")
    CLIENT_NAME = os.getenv("CLIENT_NAME", "넥스트라인(주)")
    QR_MAX_FAIL = 5
    QR_LOCK_MINUTES = 30
    OUTPUT_DIR = BASE_DIR / "output"
    BACKUP_DIR = BASE_DIR / "backup"
    BACKUP_KEEP_DAYS = 30
    # 주요 변동 기준: 증감률 ±10% 이상 또는 증감액 ±10만 원 이상
    MAJOR_RATE = 0.10
    MAJOR_AMOUNT = 100_000
