"""Authentication endpoints (`POST /api/v1/auth/token`, `GET /api/v1/auth/me`)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from datapulse_api.auth import (
    DEFAULT_TOKEN_TTL_SECONDS,
    AuthenticatedUser,
    UserRole,
    create_access_token,
    require_role,
    verify_password,
)
from datapulse_api.deps import DbSession, SettingsDep
from datapulse_core.db.tables import User

router = APIRouter(prefix="/auth", tags=["auth"])


class TokenRequest(BaseModel):
    """Email and password credentials for obtaining a JWT access token."""

    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, Field(min_length=3, max_length=320)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class UserProfile(BaseModel):
    """Public profile of an authenticated console user."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    email: str
    display_name: str
    role: UserRole


class TokenResponse(BaseModel):
    """JWT bearer token response returned by `POST /api/v1/auth/token`."""

    model_config = ConfigDict(frozen=True)

    access_token: str
    token_type: str = "bearer"
    expires_in: int = DEFAULT_TOKEN_TTL_SECONDS
    user: UserProfile


@router.post("/token", response_model=TokenResponse)
def issue_token(
    body: TokenRequest,
    session: DbSession,
    settings: SettingsDep,
) -> TokenResponse:
    """Authenticate an active user by email and password and return a signed JWT."""
    normalized_email = body.email.strip().lower()
    user = session.scalar(select(User).where(User.email == normalized_email))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    role: UserRole = user.role  # type: ignore[assignment]
    token = create_access_token(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=role,
        secret=settings.jwt_secret.get_secret_value(),
    )
    return TokenResponse(
        access_token=token,
        user=UserProfile(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=role,
        ),
    )


@router.get("/me", response_model=UserProfile)
def current_user_profile(
    user: Annotated[AuthenticatedUser, Depends(require_role("viewer"))],
) -> UserProfile:
    """Return the identity and role of the currently authenticated user."""
    return UserProfile(
        id=user.user_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
    )
