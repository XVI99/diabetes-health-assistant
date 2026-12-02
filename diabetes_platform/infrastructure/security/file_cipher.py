"""Versioned AES-256-GCM envelope for one immutable personal file."""

import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from diabetes_platform.core.errors import AppError

MAX_FILE_BYTES = 8 * 1024 * 1024
MAGIC = b"DHF1"


def file_aad(owner_id: str, file_id: str) -> bytes:
    # Canonical, authenticated identity binding; it is NOT an authorization check.
    return json.dumps(
        {"version": 1, "owner_id": owner_id, "file_id": file_id},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def encrypt_file(key: bytes, content: bytes, owner_id: str, file_id: str) -> bytes:
    if len(key) != 32:
        raise AppError("文件密钥格式异常", 503)
    nonce = os.urandom(12)
    return (
        MAGIC + nonce + AESGCM(key).encrypt(nonce, content, file_aad(owner_id, file_id))
    )


def decrypt_file(key: bytes, envelope: bytes, owner_id: str, file_id: str) -> bytes:
    if len(key) != 32 or len(envelope) < 32 or envelope[:4] != MAGIC:
        raise AppError("个人文件完整性验证失败", 409)
    try:
        return AESGCM(key).decrypt(
            envelope[4:16], envelope[16:], file_aad(owner_id, file_id)
        )
    except InvalidTag:
        raise AppError("个人文件完整性验证失败", 409) from None
