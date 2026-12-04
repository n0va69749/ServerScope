from __future__ import annotations

import base64
import secrets

from cryptography.fernet import Fernet, InvalidToken


PRO_MONTHLY_PRICE = 4900
PRO_MONTHLY_DAYS = 30
PRO_MONTHLY_ORDER_NAME = "ServerScope Pro 월간 이용권"


def create_order_id() -> str:
    """Return a high-entropy Toss-compatible order ID."""
    return secrets.token_urlsafe(24)


def toss_basic_auth(secret_key: str) -> str:
    if not secret_key:
        raise ValueError("토스페이먼츠 시크릿 키가 설정되지 않았습니다.")
    token = base64.b64encode(f"{secret_key}:".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def ensure_test_credentials(client_key: str, secret_key: str, mode: str) -> None:
    """Fail closed: this development phase must never accept live credentials."""
    if mode.strip().lower() != "test":
        raise ValueError("현재 결제 연동은 테스트 모드에서만 사용할 수 있습니다.")
    if not client_key.startswith("test_") or not secret_key.startswith("test_"):
        raise ValueError("토스페이먼츠 테스트 API 키를 설정해 주세요.")


def verify_pro_monthly_amount(amount: int) -> bool:
    return type(amount) is int and amount == PRO_MONTHLY_PRICE


def _fernet(encryption_key: str) -> Fernet:
    if not encryption_key:
        raise ValueError("BILLING_ENCRYPTION_KEY 설정이 필요합니다.")
    try:
        return Fernet(encryption_key.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        raise ValueError("BILLING_ENCRYPTION_KEY 형식이 올바르지 않습니다.") from exc


def encrypt_billing_key(billing_key: str, encryption_key: str) -> str:
    if not billing_key:
        raise ValueError("빌링키가 비어 있습니다.")
    return _fernet(encryption_key).encrypt(billing_key.encode("utf-8")).decode("ascii")


def decrypt_billing_key(encrypted_billing_key: str, encryption_key: str) -> str:
    try:
        return _fernet(encryption_key).decrypt(encrypted_billing_key.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise ValueError("저장된 빌링키를 복호화할 수 없습니다.") from exc
