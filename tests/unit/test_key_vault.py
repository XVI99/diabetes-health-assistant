import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from diabetes_platform.infrastructure.database.personal import PersonalStore
from diabetes_platform.infrastructure.security.key_service import create_key_app


def test_vault_restart_requires_same_master_key(tmp_path):
    personal = tmp_path / "personal.sqlite"
    store = PersonalStore(personal)
    store.close()
    key = AESGCM.generate_key(bit_length=256)
    path = tmp_path / "vault.sqlite"
    with TestClient(create_key_app(personal, path, key)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/health").headers["Cache-Control"] == "no-store"
    with TestClient(create_key_app(personal, path, key)) as client:
        assert client.get("/health").status_code == 200
    with pytest.raises(ValueError, match="主密钥"):
        create_key_app(personal, path, AESGCM.generate_key(bit_length=256))
