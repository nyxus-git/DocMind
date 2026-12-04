from datetime import timedelta
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.exceptions import DocMindException
from app.models.entities import Base, EmailOtp, User, utc_now
from app.models.enums import UserStatus
from app.services.auth import AuthService


class _FakeEmailProvider:
    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []

    async def send_email(self, to_email: str, subject: str, html_content: str, text_content=None) -> bool:
        self.sent.append((to_email, subject, text_content or ""))
        return True

    async def send_verification_email(self, to_email: str, verification_link: str) -> bool:
        return True

    async def send_password_reset_email(self, to_email: str, reset_link: str) -> bool:
        return True

    async def send_member_invite_email(self, to_email: str, inviter_email: str, workspace_name: str, invite_link: str) -> bool:
        return True

    async def send_employee_credentials_email(self, to_email: str, company_name: str, portal_link: str, password: str, admin_email: str, role_label: str = "Employee") -> bool:
        return True


@pytest.mark.asyncio
async def test_email_otp_verify_and_login_flow():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            mailer = _FakeEmailProvider()
            svc = AuthService(session, email_provider=mailer)

            user, _, _ = await svc.register("otpuser@acme.com", "Password123!")
            await session.commit()

            # Registration should have queued a 6-digit verify_email OTP
            assert any("Verification Code" in subj for _, subj, _ in mailer.sent)

            # Send fresh verify_email OTP and verify it activates user + returns JWT
            code = await svc.send_email_otp("otpuser@acme.com", purpose="verify_email")
            assert code is not None and len(code) == 6 and code.isdigit()

            # Wrong OTP increments attempts and fails
            with pytest.raises(DocMindException) as exc_wrong:
                await svc.verify_email_otp("otpuser@acme.com", "000000" if code != "000000" else "111111", purpose="verify_email")
            assert exc_wrong.value.code == "INVALID_OTP"

            # Correct OTP succeeds, verifies user, and consumes OTP
            token_resp, refresh_tok, user_dto = await svc.verify_email_otp("otpuser@acme.com", code, purpose="verify_email")
            assert token_resp.access_token
            assert refresh_tok
            assert user_dto.verified is True

            # Reusing the same OTP must fail
            with pytest.raises(DocMindException):
                await svc.verify_email_otp("otpuser@acme.com", code, purpose="verify_email")

            # Login via Email OTP
            login_code = await svc.send_email_otp("otpuser@acme.com", purpose="login")
            assert login_code is not None
            tok2, _, _ = await svc.verify_email_otp("otpuser@acme.com", login_code, purpose="login")
            assert tok2.access_token
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_email_otp_expiration_and_max_attempts():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            mailer = _FakeEmailProvider()
            svc = AuthService(session, email_provider=mailer)
            user = User(email="lock@acme.com", password_hash="hash", status=UserStatus.ACTIVE.value, verified_at=utc_now())
            session.add(user)
            await session.commit()

            code = await svc.send_email_otp("lock@acme.com", purpose="login")
            assert code is not None

            # Exhaust 5 attempts
            bad = "000000" if code != "000000" else "999999"
            for _ in range(5):
                with pytest.raises(DocMindException):
                    await svc.verify_email_otp("lock@acme.com", bad, purpose="login")

            with pytest.raises(DocMindException) as exc_max:
                await svc.verify_email_otp("lock@acme.com", code, purpose="login")
            assert exc_max.value.code == "OTP_MAX_ATTEMPTS"

            # Expired OTP check
            code2 = await svc.send_email_otp("lock@acme.com", purpose="login")
            res = await session.execute(
                select(EmailOtp).where(EmailOtp.email == "lock@acme.com", EmailOtp.consumed_at.is_(None)).order_by(EmailOtp.created_at.desc()).limit(1)
            )
            otp_row = res.scalar_one()
            otp_row.expires_at = utc_now() - timedelta(minutes=1)
            await session.flush()

            with pytest.raises(DocMindException) as exc_exp:
                await svc.verify_email_otp("lock@acme.com", code2 or "123456", purpose="login")
            assert exc_exp.value.code == "OTP_EXPIRED"
    finally:
        await engine.dispose()

