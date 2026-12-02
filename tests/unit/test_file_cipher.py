import os
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.security.file_cipher import (
    decrypt_file,
    encrypt_file,
)


def test_file_envelope_roundtrip_and_fresh_nonce():
    key, owner, file = AESGCM.generate_key(bit_length=256), str(uuid4()), str(uuid4())
    data = "private report 健康资料".encode()
    a, b = encrypt_file(key, data, owner, file), encrypt_file(key, data, owner, file)
    assert data not in a
    assert a != b and a[4:16] != b[4:16]
    assert decrypt_file(key, a, owner, file) == data


@pytest.mark.parametrize(
    "change", ["key", "owner", "file", "nonce", "body", "tag", "header", "truncate"]
)
def test_file_tampering_or_identity_swap_is_rejected(change):
    key, owner, file = os.urandom(32), str(uuid4()), str(uuid4())
    envelope = bytearray(encrypt_file(key, b"private medical information", owner, file))
    if change == "key":
        key = os.urandom(32)
    elif change == "owner":
        owner = str(uuid4())
    elif change == "file":
        file = str(uuid4())
    elif change == "truncate":
        envelope = envelope[:20]
    else:
        index = {"nonce": 5, "body": 18, "tag": -1, "header": 0}[change]
        envelope[index] ^= 1
    with pytest.raises(AppError, match="完整性"):
        decrypt_file(key, bytes(envelope), owner, file)
