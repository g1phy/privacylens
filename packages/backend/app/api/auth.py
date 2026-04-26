"""
POST /v1/auth/login — exchange username/password for a Bearer JWT.
GET  /v1/auth/me    — echo the current caller's identity (requires auth).

Login always reads from the `users` table, so it only works with
STORAGE_BACKEND=db. In tests we skip the login path entirely by setting
AUTH_DEV_MODE=true (the deps.get_current_identity fallback takes over).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select

from app.core.auth import create_access_token, verify_password
from app.core.db import db_session
from app.deps import Identity, get_current_identity
from app.models.db import User

router = APIRouter(tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    tenant_id: str
    username: str
    role: str


class IdentityResponse(BaseModel):
    user_id: str
    tenant_id: str


@router.post("/auth/login", response_model=LoginResponse)
async def login(body: LoginRequest) -> LoginResponse:
    with db_session() as session:
        user: User | None = session.execute(
            select(User).where(User.username == body.username)
        ).scalar_one_or_none()

        if user is None or not verify_password(body.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid username or password",
            )

        user_id = str(user.id)
        token = create_access_token(
            user_id=user_id,
            tenant_id=user.tenant_id,
            username=user.username,
            role=user.role,
        )
        return LoginResponse(
            access_token=token,
            user_id=user_id,
            tenant_id=user.tenant_id,
            username=user.username,
            role=user.role,
        )


@router.get("/auth/me", response_model=IdentityResponse)
async def me(identity: Identity = Depends(get_current_identity)) -> IdentityResponse:
    return IdentityResponse(user_id=identity.user_id, tenant_id=identity.tenant_id)
