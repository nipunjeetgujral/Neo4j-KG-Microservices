from __future__ import annotations

import secrets
from collections.abc import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from kg_core.config import CredentialEntry

_security = HTTPBasic(auto_error=False)


def build_basic_auth_dependency(cred: CredentialEntry) -> Callable[[HTTPBasicCredentials | None], str]:
    def _verify(credentials: HTTPBasicCredentials | None = Depends(_security)) -> str:
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Basic"},
            )
        user_ok = secrets.compare_digest(
            credentials.username.encode("utf-8"), cred.username.encode("utf-8")
        )
        pass_ok = secrets.compare_digest(
            credentials.password.encode("utf-8"), cred.password.encode("utf-8")
        )
        if not (user_ok and pass_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials",
                headers={"WWW-Authenticate": "Basic"},
            )
        return credentials.username

    return _verify
