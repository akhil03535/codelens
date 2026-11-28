import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials
from sqlalchemy.exc import OperationalError

from app.api import auth_routes
from app.auth.firebase_service import (
    FirebaseAuthService,
    _normalize_private_key,
    firebase_service,
)
from app.auth.jwt import (
    create_access_token,
    decode_token,
    get_current_user,
    verify_password,
)
from app.models.models import User
from app.schemas.schemas import GoogleAuthRequest


class ScalarResult:
    def __init__(self, value=None):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class SessionResult:
    def __init__(self, value=None, rowcount=None):
        self.value = value
        self.rowcount = rowcount

    def one_or_none(self):
        return self.value


class FakeDatabase:
    def __init__(self, results=(), commit_error=None):
        self.results = iter(results)
        self.added = None
        self.committed = False
        self.commit_error = commit_error

    async def execute(self, statement):
        return next(self.results)

    def add(self, value):
        self.added = value

    async def flush(self):
        pass

    async def commit(self):
        if self.commit_error:
            raise self.commit_error
        self.committed = True

    async def refresh(self, value):
        pass


def google_claims(**overrides):
    claims = {
        "uid": "firebase-user-12345678",
        "email": "ada@example.com",
        "email_verified": True,
        "name": "Ada Lovelace",
        "picture": "https://example.com/avatar.png",
        "firebase": {"sign_in_provider": "google.com"},
    }
    return {**claims, **overrides}


def prepare_auth_route(monkeypatch, claims):
    monkeypatch.setattr(auth_routes, "_validate_origin", lambda request: None)
    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", AsyncMock())
    monkeypatch.setattr(auth_routes, "_verified_google_claims", AsyncMock(return_value=claims))


def test_google_claims_require_verified_google_identity(monkeypatch):
    for claims in (
        google_claims(email_verified=False),
        google_claims(firebase={"sign_in_provider": "password"}),
    ):
        monkeypatch.setattr(firebase_service, "verify_token", lambda token, claims=claims: claims)
        with pytest.raises(HTTPException) as error:
            asyncio.run(auth_routes._verified_google_claims("firebase-id-token"))
        assert error.value.status_code == 401


def test_firebase_verifier_rejects_invalid_and_wrong_project_tokens(monkeypatch):
    monkeypatch.setattr(firebase_service, "_ensure_initialized", lambda: None)

    def reject_token(*args, **kwargs):
        raise ValueError("invalid token")

    monkeypatch.setattr(firebase_auth, "verify_id_token", reject_token)
    with pytest.raises(HTTPException) as invalid_error:
        firebase_service.verify_token("invalid")
    assert invalid_error.value.status_code == 401

    monkeypatch.setattr(
        firebase_auth,
        "verify_id_token",
        lambda *args, **kwargs: {"aud": "another-project", "iss": "wrong-issuer", "uid": "valid-uid"},
    )
    with pytest.raises(HTTPException) as project_error:
        firebase_service.verify_token("wrong-project")
    assert project_error.value.status_code == 401


def test_firebase_verifier_rejects_expired_id_tokens(monkeypatch):
    monkeypatch.setattr(firebase_service, "_ensure_initialized", lambda: None)

    def reject_expired_token(*args, **kwargs):
        raise firebase_auth.ExpiredIdTokenError("expired", ValueError("expired"))

    monkeypatch.setattr(firebase_auth, "verify_id_token", reject_expired_token)

    with pytest.raises(HTTPException) as error:
        firebase_service.verify_token("expired-firebase-token")

    assert error.value.status_code == 401
    assert "expired-firebase-token" not in error.value.detail


@pytest.mark.parametrize(
    ("missing_variable", "expected_variables"),
    (
        ("FIREBASE_PROJECT_ID", "FIREBASE_PROJECT_ID"),
        ("FIREBASE_PRIVATE_KEY", "FIREBASE_PRIVATE_KEY"),
        ("FIREBASE_CLIENT_EMAIL", "FIREBASE_CLIENT_EMAIL"),
    ),
)
def test_firebase_missing_configuration_is_reported_without_secrets(
    monkeypatch,
    caplog,
    missing_variable,
    expected_variables,
):
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    values = {
        "FIREBASE_PROJECT_ID": "test-project",
        "FIREBASE_PRIVATE_KEY": "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
        "FIREBASE_CLIENT_EMAIL": "firebase-adminsdk@test-project.iam.gserviceaccount.com",
    }
    values[missing_variable] = ""
    for name, value in values.items():
        monkeypatch.setattr(auth_routes.settings, name, value)

    service = FirebaseAuthService()
    with pytest.raises(HTTPException) as error:
        service._ensure_initialized()

    assert error.value.status_code == 503
    assert expected_variables in caplog.text
    assert "private-data" not in caplog.text


@pytest.mark.parametrize(
    ("private_key", "expected"),
    (
        (
            r"-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
            "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
        ),
        (
            "-----BEGIN PRIVATE KEY-----\r\nprivate-data\r\n-----END PRIVATE KEY-----",
            "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
        ),
        (
            r"-----BEGIN PRIVATE KEY-----\\nprivate-data\\n-----END PRIVATE KEY-----",
            "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
        ),
    ),
)
def test_private_key_newline_normalization_preserves_pem(private_key, expected):
    assert _normalize_private_key(private_key) == expected


def test_malformed_private_key_is_rejected_without_logging_key(monkeypatch, caplog):
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PROJECT_ID", "test-project")
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PRIVATE_KEY", "sensitive-malformed-key")
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_CLIENT_EMAIL",
        "firebase-adminsdk@test-project.iam.gserviceaccount.com",
    )

    with pytest.raises(HTTPException) as error:
        FirebaseAuthService()._ensure_initialized()

    assert error.value.status_code == 503
    assert "stage=pem_validation" in caplog.text
    assert "not a complete PEM private key" in caplog.text
    assert "sensitive-malformed-key" not in caplog.text


def test_firebase_admin_project_mismatch_is_logged_without_project_ids(monkeypatch, caplog):
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PROJECT_ID", "expected-project")
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_PRIVATE_KEY",
        "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
    )
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_CLIENT_EMAIL",
        "firebase-adminsdk@expected-project.iam.gserviceaccount.com",
    )

    service = FirebaseAuthService()
    service._app = SimpleNamespace(project_id="unexpected-project")
    with pytest.raises(HTTPException) as error:
        service._ensure_initialized()

    assert error.value.status_code == 503
    assert "Firebase Admin project mismatch" in caplog.text
    assert "expected-project" not in caplog.text
    assert "unexpected-project" not in caplog.text


def test_firebase_service_account_project_must_match_configured_project(monkeypatch, caplog):
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PROJECT_ID", "expected-project")
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_PRIVATE_KEY",
        "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
    )
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_CLIENT_EMAIL",
        "firebase-adminsdk@other-project.iam.gserviceaccount.com",
    )

    with pytest.raises(HTTPException) as error:
        FirebaseAuthService()._ensure_initialized()

    assert error.value.status_code == 503
    assert "service-account project mismatch" in caplog.text
    assert "expected-project" not in caplog.text
    assert "other-project" not in caplog.text


def test_firebase_admin_initializes_once_with_normalized_key_under_concurrency(monkeypatch):
    import firebase_admin

    project_id = "test-project"
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PROJECT_ID", project_id)
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_PRIVATE_KEY",
        r"-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
    )
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_CLIENT_EMAIL",
        f"firebase-adminsdk@{project_id}.iam.gserviceaccount.com",
    )

    app = SimpleNamespace(project_id=project_id)
    get_app = Mock(side_effect=ValueError("default app is not initialized"))
    certificate = Mock(return_value=object())
    initialize_app = Mock(return_value=app)
    monkeypatch.setattr(firebase_admin, "get_app", get_app)
    monkeypatch.setattr(firebase_admin, "initialize_app", initialize_app)
    monkeypatch.setattr(credentials, "Certificate", certificate)

    service = FirebaseAuthService()
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _: service._ensure_initialized(), range(16)))

    assert get_app.call_count == 1
    assert initialize_app.call_count == 1
    assert certificate.call_args.args[0]["private_key"] == (
        "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----"
    )


def test_firebase_certificate_rejection_is_logged_without_exception_detail(monkeypatch, caplog):
    import firebase_admin

    project_id = "test-project"
    client_email = f"firebase-adminsdk@{project_id}.iam.gserviceaccount.com"
    private_key = "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----"
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PROJECT_ID", project_id)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PRIVATE_KEY", private_key)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_CLIENT_EMAIL", client_email)
    monkeypatch.setattr(
        firebase_admin,
        "get_app",
        Mock(side_effect=ValueError("not initialized")),
    )
    monkeypatch.setattr(
        credentials,
        "Certificate",
        Mock(side_effect=ValueError(f"failed to parse {private_key} {client_email} {project_id}")),
    )

    with pytest.raises(HTTPException) as error:
        FirebaseAuthService()._ensure_initialized()

    assert error.value.status_code == 503
    assert "stage=certificate" in caplog.text
    assert "ValueError" in caplog.text
    assert "failed to parse" in caplog.text
    assert "Traceback (most recent call last)" in caplog.text
    assert "private-data" not in caplog.text
    assert client_email not in caplog.text
    assert project_id not in caplog.text


def test_firebase_admin_reuses_app_if_another_initializer_wins_race(monkeypatch):
    import firebase_admin

    project_id = "test-project"
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_AUTH_ENABLED", True)
    monkeypatch.setattr(auth_routes.settings, "FIREBASE_PROJECT_ID", project_id)
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_PRIVATE_KEY",
        "-----BEGIN PRIVATE KEY-----\nprivate-data\n-----END PRIVATE KEY-----",
    )
    monkeypatch.setattr(
        auth_routes.settings,
        "FIREBASE_CLIENT_EMAIL",
        f"firebase-adminsdk@{project_id}.iam.gserviceaccount.com",
    )

    app = SimpleNamespace(project_id=project_id)
    get_app = Mock(side_effect=[ValueError("not initialized"), app])
    monkeypatch.setattr(firebase_admin, "get_app", get_app)
    monkeypatch.setattr(credentials, "Certificate", Mock(return_value=object()))
    initialize_app = Mock(side_effect=ValueError("default app already exists"))
    monkeypatch.setattr(firebase_admin, "initialize_app", initialize_app)

    FirebaseAuthService()._ensure_initialized()

    assert get_app.call_count == 2
    initialize_app.assert_called_once()


def test_firebase_service_error_logs_do_not_include_token_or_exception_text(
    monkeypatch,
    caplog,
):
    from firebase_admin import exceptions as firebase_exceptions

    monkeypatch.setattr(firebase_service, "_ensure_initialized", lambda: None)

    def fail_verification(*args, **kwargs):
        raise firebase_exceptions.FirebaseError(
            "internal",
            "sensitive-verifier-detail",
        )

    monkeypatch.setattr(firebase_auth, "verify_id_token", fail_verification)
    token = "sensitive-firebase-token"

    with pytest.raises(HTTPException) as error:
        firebase_service.verify_token(token)

    assert error.value.status_code == 503
    assert "Firebase token verification failed" in caplog.text
    assert "FirebaseError" in caplog.text
    assert token not in caplog.text
    assert "sensitive-verifier-detail" not in caplog.text


def test_google_login_creates_user_without_trusting_browser_profile(monkeypatch):
    prepare_auth_route(monkeypatch, google_claims())
    db = FakeDatabase([ScalarResult(), ScalarResult()])
    expected_response = object()
    monkeypatch.setattr(auth_routes, "_login_response", AsyncMock(return_value=expected_response))

    result = asyncio.run(
        auth_routes.google_login(
            GoogleAuthRequest(id_token="firebase-id-token"),
            Response(),
            None,
            db,
        )
    )

    assert result is expected_response
    assert isinstance(db.added, User)
    assert db.added.firebase_uid == "firebase-user-12345678"
    assert db.added.email == "ada@example.com"
    assert db.added.full_name == "Ada Lovelace"
    assert db.added.profile_picture == "https://example.com/avatar.png"
    assert db.added.hashed_password is None
    assert db.added.is_verified is True


def test_google_login_does_not_auto_link_existing_email(monkeypatch):
    prepare_auth_route(monkeypatch, google_claims())
    existing_user = User(id="existing", email="ada@example.com", username="ada", hashed_password="hash")
    db = FakeDatabase([ScalarResult(), ScalarResult(existing_user)])

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            auth_routes.google_login(
                GoogleAuthRequest(id_token="firebase-id-token"),
                Response(),
                None,
                db,
            )
        )

    assert error.value.status_code == 409
    assert db.added is None


def test_existing_google_user_signs_in(monkeypatch):
    prepare_auth_route(monkeypatch, google_claims())
    existing_user = User(
        id="existing",
        email="ada@example.com",
        username="ada",
        firebase_uid="firebase-user-12345678",
        auth_provider="google",
        is_active=True,
    )
    db = FakeDatabase([ScalarResult(existing_user)])
    expected_response = object()
    login_response = AsyncMock(return_value=expected_response)
    monkeypatch.setattr(auth_routes, "_login_response", login_response)

    result = asyncio.run(
        auth_routes.google_login(
            GoogleAuthRequest(id_token="firebase-id-token"),
            Response(),
            None,
            db,
        )
    )

    assert result is expected_response
    login_response.assert_awaited_once()


def test_link_google_requires_matching_verified_email(monkeypatch):
    prepare_auth_route(monkeypatch, google_claims(email="different@example.com"))
    user = User(id="existing", email="ada@example.com", username="ada", hashed_password="hash")
    db = FakeDatabase([ScalarResult()])

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            auth_routes.link_google_account(
                GoogleAuthRequest(id_token="firebase-id-token"),
                None,
                user,
                db,
            )
        )

    assert error.value.status_code == 409
    assert user.firebase_uid is None
    assert not db.committed


def test_link_google_updates_existing_password_account(monkeypatch):
    prepare_auth_route(monkeypatch, google_claims())
    user = User(
        id="existing",
        email="ada@example.com",
        username="ada",
        hashed_password="existing-password-hash",
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    db = FakeDatabase([ScalarResult()])

    result = asyncio.run(
        auth_routes.link_google_account(
            GoogleAuthRequest(id_token="firebase-id-token"),
            None,
            user,
            db,
        )
    )

    assert user.firebase_uid == "firebase-user-12345678"
    assert result.auth_provider == "password+google"
    assert result.profile_picture == "https://example.com/avatar.png"
    assert db.committed


def test_refresh_rotates_cookie_and_returns_session_bound_access_token(monkeypatch):
    monkeypatch.setattr(auth_routes, "_validate_origin", lambda request: None)
    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", AsyncMock())
    old_token = "old-refresh-token"
    session = auth_routes.AuthRefreshSession(
        id="session-id",
        user_id="user-id",
        token_hash=auth_routes._token_digest(old_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    user = User(
        id="user-id",
        email="ada@example.com",
        username="ada",
        auth_provider="password",
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    db = FakeDatabase([SessionResult((session, user)), SessionResult(rowcount=1)])
    request = type(
        "Request",
        (),
        {
            "cookies": {auth_routes.REFRESH_COOKIE_NAME: old_token},
            "url": SimpleNamespace(scheme="https"),
            "headers": {},
        },
    )()
    response = Response()

    result = asyncio.run(auth_routes.refresh_session(request, response, db))

    assert decode_token(result.access_token)["sid"] == "session-id"
    assert response.headers["set-cookie"].startswith("codelens_refresh=")
    assert "httponly" in response.headers["set-cookie"].lower()
    assert db.committed


def test_refresh_rejects_missing_session_record(monkeypatch):
    monkeypatch.setattr(auth_routes, "_validate_origin", lambda request: None)
    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", AsyncMock())
    request = type(
        "Request",
        (),
        {"cookies": {auth_routes.REFRESH_COOKIE_NAME: "unknown-refresh-token"}},
    )()

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            auth_routes.refresh_session(
                request,
                Response(),
                FakeDatabase([SessionResult(None)]),
            )
        )

    assert error.value.status_code == 401
    assert error.value.detail == "Refresh session is invalid or expired"


def test_refresh_commit_failure_does_not_issue_rotated_cookie(monkeypatch):
    monkeypatch.setattr(auth_routes, "_validate_origin", lambda request: None)
    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", AsyncMock())
    refresh_token = "old-refresh-token"
    session = auth_routes.AuthRefreshSession(
        id="session-id",
        user_id="user-id",
        token_hash=auth_routes._token_digest(refresh_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    user = User(
        id="user-id",
        email="ada@example.com",
        username="ada",
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    db = FakeDatabase(
        [
            SessionResult((session, user)),
            SessionResult(rowcount=1),
        ],
        commit_error=OperationalError("commit", {}, RuntimeError("database unavailable")),
    )
    request = type(
        "Request",
        (),
        {"cookies": {auth_routes.REFRESH_COOKIE_NAME: refresh_token}},
    )()
    response = Response()

    with pytest.raises(OperationalError):
        asyncio.run(auth_routes.refresh_session(request, response, db))

    assert "set-cookie" not in response.headers
    assert not db.committed


def test_logout_clears_refresh_cookie_and_commits_revocation(monkeypatch):
    monkeypatch.setattr(auth_routes, "_validate_origin", lambda request: None)
    request = type(
        "Request",
        (),
        {
            "cookies": {auth_routes.REFRESH_COOKIE_NAME: "refresh-token"},
            "url": SimpleNamespace(scheme="https"),
            "headers": {},
        },
    )()
    db = FakeDatabase([ScalarResult()])
    response = Response()

    result = asyncio.run(auth_routes.logout(request, response, db))

    assert result == {"status": "signed_out"}
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert db.committed


def test_revoked_access_session_is_rejected():
    token = create_access_token("user-id", "ada@example.com", session_id="revoked-session")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    db = FakeDatabase([ScalarResult()])

    with pytest.raises(HTTPException) as error:
        asyncio.run(get_current_user(credentials, db))

    assert error.value.status_code == 401


def test_google_only_users_cannot_authenticate_with_password():
    assert verify_password("not-a-password", None) is False


def test_access_token_contains_refresh_session_identifier():
    token = create_access_token("user-id", "ada@example.com", session_id="session-id")
    assert decode_token(token)["sid"] == "session-id"
