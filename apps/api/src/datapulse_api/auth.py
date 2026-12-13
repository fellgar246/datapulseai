"""JWT (HS256) authentication, scrypt password hashing, and RBAC dependencies (§7.4.2).

Endpoints declare the minimum role they need with `require_role()`:

- `viewer`: read everything except the audit log.
- `engineer`: `viewer`, plus edit rules, use the SQL assistant, force
  investigations and control the simulator.
- `approver`: `engineer`, plus approve, reject and manually resolve.
- `admin`: everything, including the audit log and user management.
- `pipeline`: only send lineage events (separate service token).
"""

import base64
import hashlib
import hmac
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status

from datapulse_api.deps import get_settings
from datapulse_core.settings import Settings

__all__ = [
    "DEFAULT_TOKEN_TTL_SECONDS",
    "AuthenticatedUser",
    "Role",
    "UserRole",
    "create_access_token",
    "decode_access_token",
    "get_current_user",
    "hash_password",
    "require_role",
    "verify_password",
]

UserRole = Literal["viewer", "engineer", "approver", "admin"]
Role = Literal["viewer", "engineer", "approver", "admin", "pipeline"]

_ROLE_RANK: dict[UserRole, int] = {
    "viewer": 1,
    "engineer": 2,
    "approver": 3,
    "admin": 4,
}
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
DEFAULT_TOKEN_TTL_SECONDS = 3600


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Identity extracted from a verified HS256 JWT access token."""

    user_id: UUID
    email: str
    display_name: str
    role: UserRole


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def hash_password(password: str) -> str:
    """Hash `password` with scrypt and a random 16-byte salt."""
    if not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return (
        f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}"
        f"${_b64url_encode(salt)}${_b64url_encode(derived)}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify `password` against a stored scrypt hash in constant time."""
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = _b64url_decode(parts[4])
        expected = _b64url_decode(parts[5])
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(derived, expected)


def create_access_token(
    *,
    user_id: UUID,
    email: str,
    display_name: str,
    role: UserRole,
    secret: str,
    expires_in: int = DEFAULT_TOKEN_TTL_SECONDS,
    now: datetime | None = None,
) -> str:
    """Sign an HS256 JWT access token for an authenticated user."""
    issued = now or datetime.now(UTC)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "email": email,
        "name": display_name,
        "role": role,
        "iat": int(issued.timestamp()),
        "exp": int((issued + timedelta(seconds=expires_in)).timestamp()),
    }
    encoded_header = _b64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    encoded_payload = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{encoded_header}.{encoded_payload}.{_b64url_encode(signature)}"


def decode_access_token(
    token: str,
    *,
    secret: str,
    now: datetime | None = None,
) -> AuthenticatedUser:
    """Verify an HS256 JWT signature and expiration and return the `AuthenticatedUser`."""
    segments = token.split(".")
    if len(segments) != 3:
        raise ValueError("malformed token")
    encoded_header, encoded_payload, encoded_sig = segments

    try:
        raw_header: object = json.loads(_b64url_decode(encoded_header))
        raw_payload: object = json.loads(_b64url_decode(encoded_payload))
        provided_sig = _b64url_decode(encoded_sig)
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid token encoding") from exc

    if not isinstance(raw_header, dict) or not isinstance(raw_payload, dict):
        raise ValueError("invalid token payload")
    header = cast(dict[str, Any], raw_header)
    payload = cast(dict[str, Any], raw_payload)
    if header.get("alg") != "HS256":
        raise ValueError("unsupported token algorithm")

    signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise ValueError("invalid token signature")

    exp = payload.get("exp")
    current_ts = int((now or datetime.now(UTC)).timestamp())
    if not isinstance(exp, int) or exp <= current_ts:
        raise ValueError("token expired")

    role = payload.get("role")
    if role not in _ROLE_RANK:
        raise ValueError("invalid token role")

    sub = payload.get("sub")
    email = payload.get("email")
    name = payload.get("name")
    if not isinstance(sub, str) or not isinstance(email, str) or not isinstance(name, str):
        raise ValueError("missing token claims")

    try:
        user_id = UUID(sub)
    except ValueError as exc:
        raise ValueError("invalid subject claim") from exc

    return AuthenticatedUser(
        user_id=user_id,
        email=email,
        display_name=name,
        role=role,
    )


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedUser:
    """Extract and verify the Bearer JWT from the `Authorization` header."""
    header = request.headers.get("authorization")
    if not header:
        raise _unauthorized("missing authentication token")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized("invalid authorization header")
    try:
        return decode_access_token(token.strip(), secret=settings.jwt_secret.get_secret_value())
    except ValueError:
        raise _unauthorized("invalid or expired authentication token") from None


def require_role(role: Role) -> Callable[..., AuthenticatedUser | None]:
    """Return a FastAPI dependency that enforces at least `role` on the request."""
    if role == "pipeline":
        # OpenLineage collector validates its own service token (`DATAPULSE_OPENLINEAGE_TOKEN`).
        def pipeline_dependency() -> None:
            return None

        pipeline_dependency.__name__ = "require_pipeline"
        return pipeline_dependency

    minimum_rank = _ROLE_RANK[role]

    def dependency(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    ) -> AuthenticatedUser:
        if _ROLE_RANK[user.role] < minimum_rank:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"role {role!r} or higher is required",
            )
        return user

    dependency.__name__ = f"require_{role}"
    return dependency
