"""Authentication, JWT, CSRF, Cookie, Rate-Limiting, and RBAC helpers for AAROH."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from functools import wraps
import hmac
import os
import secrets
import time
from typing import Callable
import uuid

from flask import g, jsonify, request
import jwt

try:
    from .operations_repository import (
        AuthenticationError,
        ForbiddenError,
        NotFoundError,
    )
except ImportError:
    from operations_repository import (
        AuthenticationError,
        ForbiddenError,
        NotFoundError,
    )

REFRESH_COOKIE_NAME = "aaroh_refresh_token"
CSRF_COOKIE_NAME = "aaroh_csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"


class AuthConfig:
    """Environment-driven auth, cookie, and CORS configuration."""

    def __init__(self) -> None:
        self.env = os.getenv("AAROH_ENV", "development").strip().lower()
        self.is_production = self.env == "production"

        raw_secret = os.getenv("AAROH_JWT_SECRET", "").strip()
        if self.is_production:
            if len(raw_secret) < 32 or raw_secret.startswith("replace-with"):
                raise RuntimeError(
                    "AAROH_JWT_SECRET must be configured with at least 32 characters in production."
                )
            self.jwt_secret = raw_secret
        else:
            if len(raw_secret) >= 32 and not raw_secret.startswith("replace-with"):
                self.jwt_secret = raw_secret
            else:
                # Ephemeral per-process secret for local development/testing only
                self.jwt_secret = secrets.token_urlsafe(48)

        raw_origins = os.getenv(
            "AAROH_CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173",
        )
        self.cors_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]

        raw_secure = os.getenv("AAROH_COOKIE_SECURE", "").strip().lower()
        if raw_secure in ("true", "1", "yes"):
            self.cookie_secure = True
        elif raw_secure in ("false", "0", "no"):
            if self.is_production:
                raise RuntimeError("AAROH_COOKIE_SECURE cannot be false in production.")
            self.cookie_secure = False
        else:
            self.cookie_secure = self.is_production

        self.cookie_samesite = os.getenv("AAROH_COOKIE_SAMESITE", "Lax").strip() or "Lax"
        if self.cookie_samesite not in ("Lax", "Strict", "None"):
            raise RuntimeError("AAROH_COOKIE_SAMESITE must be Lax, Strict, or None.")
        if self.cookie_samesite == "None" and not self.cookie_secure:
            raise RuntimeError("SameSite=None requires Secure cookies.")

        self.access_token_minutes = int(os.getenv("AAROH_ACCESS_TOKEN_MINUTES", "15"))
        self.refresh_token_days = int(os.getenv("AAROH_REFRESH_TOKEN_DAYS", "7"))


class LoginRateLimiter:
    """In-memory sliding-window login failure limiter per IP and identifier."""

    def __init__(self, max_attempts: int = 5, window_seconds: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> None:
        q = self._attempts[key]
        cutoff = now - self.window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            self._attempts.pop(key, None)

    def is_limited(self, key: str) -> bool:
        now = time.monotonic()
        self._prune(key, now)
        return len(self._attempts.get(key, ())) >= self.max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        self._prune(key, now)
        self._attempts[key].append(now)

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)


def issue_access_token(user: dict, config: AuthConfig) -> str:
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=config.access_token_minutes)
    payload = {
        "sub": user["user_id"],
        "username": user["username"],
        "role": user["role"],
        "token_type": "access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, config.jwt_secret, algorithm="HS256")


def issue_refresh_token(user: dict, config: AuthConfig) -> tuple[str, str, str]:
    now = datetime.now(timezone.utc)
    exp = now + timedelta(days=config.refresh_token_days)
    token_id = uuid.uuid4().hex
    payload = {
        "sub": user["user_id"],
        "token_type": "refresh",
        "jti": token_id,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    raw_token = jwt.encode(payload, config.jwt_secret, algorithm="HS256")
    return raw_token, token_id, exp.isoformat(timespec="seconds")


def decode_and_verify_jwt(raw_token: str, expected_type: str, config: AuthConfig) -> dict:
    try:
        payload = jwt.decode(
            raw_token,
            config.jwt_secret,
            algorithms=["HS256"],
            options={"require": ["exp", "iat", "sub", "jti", "token_type"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError("Invalid token.") from exc

    if payload.get("token_type") != expected_type:
        raise AuthenticationError("Invalid token type.")
    return payload


def set_auth_cookies(response, raw_refresh_token: str, csrf_token: str, config: AuthConfig) -> None:
    max_age = config.refresh_token_days * 24 * 3600
    response.set_cookie(
        REFRESH_COOKIE_NAME,
        raw_refresh_token,
        max_age=max_age,
        httponly=True,
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,
        path="/api/auth",
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        max_age=max_age,
        httponly=False,
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,
        path="/",
    )


def clear_auth_cookies(response, config: AuthConfig) -> None:
    response.delete_cookie(
        REFRESH_COOKIE_NAME,
        path="/api/auth",
        httponly=True,
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,
    )
    response.delete_cookie(
        CSRF_COOKIE_NAME,
        path="/",
        httponly=False,
        secure=config.cookie_secure,
        samesite=config.cookie_samesite,
    )


def verify_csrf_for_cookie_request(config: AuthConfig) -> None:
    """Enforce double-submit CSRF token and Origin validation on cookie endpoints."""
    origin = request.headers.get("Origin")
    if origin and origin not in config.cors_origins:
        raise ForbiddenError("Origin not allowed for CSRF-protected endpoint.")

    cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME, "")
    header_csrf = request.headers.get(CSRF_HEADER_NAME, "")
    if not cookie_csrf or not header_csrf or not hmac.compare_digest(cookie_csrf, header_csrf):
        raise ForbiddenError("CSRF validation failed.")


def make_auth_decorators(get_repo: Callable, get_config: Callable):
    """Build Flask decorators bound dynamically to the active repository and config."""

    def require_auth(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            auth_header = request.headers.get("Authorization", "")
            if not auth_header.startswith("Bearer "):
                return jsonify({"success": False, "error": "Authentication required."}), 401
            token = auth_header[7:].strip()
            if not token:
                return jsonify({"success": False, "error": "Authentication required."}), 401

            try:
                payload = decode_and_verify_jwt(token, "access", get_config())
                user = get_repo().get_user(payload["sub"])
            except (AuthenticationError, NotFoundError) as exc:
                return jsonify({"success": False, "error": str(exc)}), 401

            if user["status"] != "ACTIVE":
                return jsonify({"success": False, "error": "Account is disabled."}), 401

            g.current_user = user
            g.token_claims = payload
            return fn(*args, **kwargs)

        return wrapper

    def require_roles(*allowed_roles: str):
        def decorator(fn):
            @wraps(fn)
            @require_auth
            def wrapper(*args, **kwargs):
                user = g.current_user
                if user["role"] not in allowed_roles:
                    return jsonify({
                        "success": False,
                        "error": "Insufficient permissions for this operation.",
                    }), 403
                return fn(*args, **kwargs)

            return wrapper

        return decorator

    return require_auth, require_roles
