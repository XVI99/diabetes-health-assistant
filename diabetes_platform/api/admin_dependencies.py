"""One management role; write operations retain origin and CSRF checks."""
# ruff: noqa: B008 - FastAPI dependency declarations.

from fastapi import Depends

from diabetes_platform.api.identity_dependencies import current_user, writable_user
from diabetes_platform.core.errors import AppError


def admin(user=Depends(current_user)):
    if user["role"] != "admin":
        raise AppError("需要管理员权限", 403)
    return user


def writable_admin(user=Depends(writable_user)):
    return admin(user)
