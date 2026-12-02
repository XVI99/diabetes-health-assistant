"""Offline operator command; never expose role assignment as public signup."""

import argparse

from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.database.personal import PersonalStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", required=True)
    parser.add_argument("--role", choices=["user", "admin"], required=True)
    args = parser.parse_args()
    store = PersonalStore(Settings(mode="demo").personal_db)
    try:
        store.set_role(args.username, args.role)
        print("已更新指定账号角色；角色发生变化时原登录失效，请重新登录。")
    finally:
        store.close()


if __name__ == "__main__":
    main()
