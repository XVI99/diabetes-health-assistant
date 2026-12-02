"""Run separately from the web app. Never imports Settings or reads application .env."""

import argparse
import os
from pathlib import Path

import uvicorn
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from diabetes_platform.core.config import ROOT
from diabetes_platform.infrastructure.security.key_service import create_key_app


def default_key_home():
    return (
        Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".local/share")))
        / "DiabetesLearn"
        / "private-file-keys"
    )


def main():
    parser = argparse.ArgumentParser(
        description="独立运行个人文件密钥服务；生产环境须使用独立账号/主机隔离"
    )
    parser.add_argument(
        "--personal-db", type=Path, default=ROOT / "artifacts/personal.sqlite"
    )
    parser.add_argument("--key-home", type=Path, default=default_key_home())
    parser.add_argument("--port", type=int, default=18120)
    parser.add_argument(
        "--initialize", action="store_true", help="首次创建随机主密钥；绝不覆盖已有密钥"
    )
    args = parser.parse_args()
    home = args.key_home.resolve()
    if home == ROOT or ROOT in home.parents:
        parser.error("密钥目录必须位于应用项目之外")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    master = home / "master.key"
    if args.initialize and not master.exists() and (home / "vault.sqlite").exists():
        parser.error("已有密钥库但主密钥丢失；请恢复原密钥，禁止生成新密钥覆盖恢复机会")
    if args.initialize:
        try:
            descriptor = os.open(master, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(AESGCM.generate_key(bit_length=256))
        except FileExistsError:
            pass  # Never rotate by accident: existing data depends on this key.
    if not master.is_file() or len(master.read_bytes()) != 32:
        parser.error("缺少有效主密钥；首次启动使用--initialize，已有数据须恢复原密钥")
    if not args.personal_db.is_file():
        parser.error("个人数据库不存在；先启动一次主应用建表")
    app = create_key_app(args.personal_db, home / "vault.sqlite", master.read_bytes())
    # Loopback only for this development launcher; remote deployment requires TLS.
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
