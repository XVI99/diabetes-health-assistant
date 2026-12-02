"""Identity policy: passwords are derived, session secrets are random."""
# 模块说明：身份领域服务——密码用"派生"方式存储（PBKDF2 慢哈希），会话密钥用"纯随机"生成。

import hashlib  # 标准库：PBKDF2-HMAC-SHA256 慢哈希派生密码摘要
import hmac  # 标准库：hmac.compare_digest 恒定时间比较，防时序攻击
import secrets  # 标准库：密码学安全的随机数（盐、令牌）

from diabetes_platform.core.errors import AppError  # 项目自定义应用异常（携带 HTTP 状态码）


def hash_password(password):  # 把明文密码转成可存储的哈希串（注册时用）
    # 盐（salt）是什么：一段随机数据，与密码拼接后再哈希，让哈希结果既依赖密码也依赖盐。
    # 彩虹表（rainbow table）是什么：攻击者预先算好的"明文 -> 哈希"巨型对照表——把常见密码
    # 和其哈希批量算好存下来，拿到库里的哈希后直接反查明文（"123456"、"password" 这类
    # 弱密码几秒内出结果）。若不用盐，同一密码永远哈希成同一值，彩虹表一查一个准。
    # 加盐为什么能破彩虹表：
    #   1. 盐是随机生成的——同样的密码每次注册哈希结果都不同，预计算表无法覆盖所有盐值
    #      （16 字节盐有 2^128 种可能，穷举建表不可行）；
    #   2. 两个用户恰好用同一密码，库里存的是两个不同的哈希，攻击者也无法通过"相同哈希"
    #      发现谁和谁用了同一密码。
    # 盐不是秘密，就明文存在哈希串里，它的作用是让"预计算"失效，而不是隐藏信息。
    salt = secrets.token_hex(16)  # 生成 16 字节随机盐（hex 后 32 字符）：同样的密码每次哈希结果都不同，防彩虹表
    # PBKDF2-HMAC-SHA256：慢哈希，迭代 60 万次——暴力破解成本极高；盐转回字节参与运算，输出转 hex
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600000).hex()
    # 存储格式：算法$迭代次数$盐$摘要——把全部参数写进字符串，将来升级算法/迭代数仍可校验旧密码
    return "pbkdf2_sha256$600000$" + salt + "$" + digest


def verify_password(password, stored):  # 校验明文密码是否与存储哈希匹配（登录时用）
    algorithm, iterations, salt, digest = stored.split("$")  # 按存储格式拆出四个部分
    if algorithm != "pbkdf2_sha256":  # 算法标识不符（未来更换算法的旧格式）
        return False  # 直接判定不匹配
    # 用存储中的盐与迭代次数重算一遍同样的派生过程
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations)).hex()
    return hmac.compare_digest(actual, digest)  # 恒定时间比较：无论从第几个字符开始不同，耗时都一样，防时序侧信道攻击


class IdentityService:  # 身份服务：注册/登录的领域逻辑，存储细节委托给注入的 store（PersonalStore）
    def __init__(self, store):  # store：个人数据仓储（register/user_by_name/create_session）
        self.store = store  # 保存仓储引用
        self.dummy_hash = hash_password("not-a-user-password")  # 假哈希：用户不存在时也做一次完整校验，防"用户名枚举计时攻击"

    def register(self, username, password):  # 注册：密码在本层立刻哈希，仓储只见哈希不见明文
        user = self.store.register(username, hash_password(password))  # 哈希后交给仓储插入（用户名重复会抛 409）
        return {"id": user["id"], "username": user["username"]}  # 只返回必要字段（不含哈希等敏感信息）

    def login(self, username, password):  # 登录：校验密码，成功则签发会话令牌
        user = self.store.user_by_name(username)  # 先按用户名查用户
        # 防计时攻击关键：用户不存在时用 dummy_hash 做一次"假校验"，让"用户不存在"与"密码错误"两条路径耗时相同，
        # 攻击者无法通过响应时间差异探测某个用户名是否注册过
        valid = verify_password(password, user["password_hash"] if user else self.dummy_hash)
        if not user or not valid or user["role"] not in {"user", "admin"}:  # 用户不存在、角色无效或密码不匹配
            raise AppError("用户名或密码不正确", 401)  # 统一 401：不区分"用户不存在"和"密码错"，避免泄露信息
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)  # 生成两个独立随机密钥：会话令牌（32 字节）与 CSRF 令牌（24 字节）
        self.store.create_session(user["id"], token, csrf)  # 存入会话表（库里只存 token 的哈希，有效期 8 小时）
        return token, {  # 返回原始令牌 + 用户公开信息
            "id": user["id"],  # 用户 id
            "username": user["username"],  # 用户名
            "display_name": user["display_name"],  # 昵称
            "role": user["role"],  # 角色
            "csrf": csrf,  # CSRF 令牌明文：返回给前端，后续写请求须携带比对
        }
