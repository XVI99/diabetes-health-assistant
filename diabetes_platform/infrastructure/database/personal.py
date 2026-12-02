"""Short-lived Core connections; bind values and scope private reads by owner."""

# 模块说明：SQLAlchemy Core 短连接仓储层——所有 SQL 值走参数绑定（防注入），所有私人数据读取都按归属人过滤。
import hashlib  # 标准库：会话令牌的 SHA-256 哈希
import time  # 标准库：生成会话过期时间戳、判断是否过期
from datetime import datetime, timezone  # 标准库：测评记录的 UTC ISO 时间字符串
from uuid import uuid4  # 标准库：生成 UUID v4 作为各类记录 id

from sqlalchemy import create_engine, delete, event, insert, select, update  # SQLAlchemy Core：引擎、增删改查构造器、事件监听
from sqlalchemy.exc import IntegrityError  # 唯一约束冲突等数据库完整性异常（如用户名重复）

from diabetes_platform.core.errors import AppError  # 项目自定义应用异常（携带 HTTP 状态码）
from . import assistant as _assistant_tables  # noqa: F401 - register tables before create_all

from .models import assessments, conversations, messages, metadata, sessions, users  # 同包表定义：测评/会话/消息/元数据/登录会话/用户


def identifier():  # 生成新的 UUID 字符串 id（用户/测评/会话/消息的统一 id 生成器）
    return str(uuid4())  # uuid4：随机版本 UUID，几乎不可能冲突


class PersonalStore:  # 个人数据仓储：封装 SQLite 的全部读写，外部不接触 SQL 细节
    def __init__(self, path):  # path：数据库文件路径（如 artifacts/personal.sqlite）
        path.parent.mkdir(parents=True, exist_ok=True)  # 确保数据库所在目录存在（首次运行自动建）
        self.engine = create_engine(  # 创建 SQLite 引擎
            "sqlite:///" + path.as_posix(), connect_args={"check_same_thread": False, "timeout": 10}  # as_posix：路径转正斜杠避免 Windows 反斜杠问题；check_same_thread=False：允许跨线程复用连接（FastAPI 多线程）；timeout=10：拿库锁最多等10秒
        )

        # event.listens_for 事件钩子讲解（SQLAlchemy 事件监听机制）：
        # 作用：每当引擎创建一条新的数据库连接时，自动执行下方注册的函数。
        # 为什么需要：SQLite 外键约束默认关闭，且必须在每个连接上单独打开——若不开启，
        # models.py 里定义的 ForeignKey(ondelete="CASCADE"/"SET NULL") 会被静默忽略（不报错但全部失效）。
        # 执行流程：engine.connect()/begin() 需要新连接 -> 连接池新建 SQLite 连接 -> 刚建立、
        # 还没交给业务代码之前触发 "connect" 事件 -> 自动执行 PRAGMA foreign_keys=ON -> 该连接此后受外键保护。
        # 为什么挂事件而不是只在启动时执行一次：连接是池化复用的，无法预知哪条连接何时建立；
        # 只对某一条连接执行 PRAGMA 只保护那一条，池里其他连接照样裸奔。
        # 挂在 "connect" 事件上 = 每条新连接无一遗漏地被配置（SQLAlchemy 官方推荐做法）。
        @event.listens_for(self.engine, "connect")  # 注册监听：目标是 self.engine，事件是 "connect"（新连接建立）
        def enable_foreign_keys(connection, record):  # 回调参数：connection=底层 DBAPI 连接，record=连接信息
            connection.execute("PRAGMA foreign_keys=ON")  # PRAGMA 是 SQLite 运行时开关：打开外键约束，保证 CASCADE/SET NULL 真正生效

        metadata.create_all(self.engine)  # 按模型定义建表：已存在的表跳过（简单启动期迁移）
        self._merge_management_roles()

    def _merge_management_roles(self):
        """Merge known former management roles and require a fresh login."""
        with self.engine.begin() as connection:
            legacy_ids = select(users.c.id).where(users.c.role.in_(["reviewer", "analyst"]))
            connection.execute(delete(sessions).where(sessions.c.user_id.in_(legacy_ids)))
            connection.execute(
                update(users).where(users.c.role.in_(["reviewer", "analyst"])).values(role="admin")
            )

    def set_role(self, username, role):
        if role not in {"user", "admin"}:
            raise AppError("角色只能为普通用户或管理员", 422)
        with self.engine.begin() as connection:
            user = connection.execute(
                select(users.c.id, users.c.role).where(users.c.username == username)
            ).mappings().first()
            if user is None:
                raise AppError("账号不存在，请先注册", 404)
            if user["role"] != role:
                connection.execute(delete(sessions).where(sessions.c.user_id == user["id"]))
                connection.execute(update(users).where(users.c.id == user["id"]).values(role=role))

    def close(self):  # 关闭仓储：释放引擎持有的连接池
        self.engine.dispose()  # 丢弃全部连接，应用停机时调用

    def register(self, username, password_hash):  # 注册新用户：密码哈希由上层算好传入，本层不接触明文
        user = {  # 组装用户行
            "id": identifier(),  # 新 UUID
            "username": username,  # 用户名（表上唯一约束）
            "password_hash": password_hash,  # 密码哈希
            "display_name": username,  # 初始昵称默认等于用户名
            "role": "user",  # 默认普通角色
        }
        try:
            with self.engine.begin() as connection:  # 开启事务（begin：自动提交或回滚）
                connection.execute(insert(users).values(**user))  # 参数化插入，防 SQL 注入
        except IntegrityError as error:  # 用户名唯一约束冲突
            raise AppError("用户名已存在", 409) from error  # 转成业务异常：409 冲突
        return user  # 返回完整用户字典（含 id，上层直接用）

    def user_by_name(self, username):  # 按用户名查用户（登录时用）
        with self.engine.connect() as connection:  # 只读连接，无需事务
            row = connection.execute(select(users).where(users.c.username == username)).mappings().first()  # 参数化查询首行；mappings 让列名可当键取
        return dict(row) if row else None  # 找到返回字典，否则 None（由上层判定"用户名或密码错误"）

    def create_session(self, user_id, token, csrf):  # 登录成功后创建会话：保存令牌哈希
        digest = hashlib.sha256(token.encode()).hexdigest()  # 库内只存 SHA-256 哈希，不存原始令牌（拖库也不泄会话）
        with self.engine.begin() as connection:  # 写事务
            connection.execute(
                insert(sessions).values(
                    token_hash=digest, user_id=user_id, csrf=csrf, expires_at=int(time.time()) + 8 * 3600  # 8 小时后过期
                )
            )

    def principal(self, token):  # 校验令牌并返回当前用户身份（每请求鉴权入口）
        digest = hashlib.sha256(token.encode()).hexdigest()  # 同样先哈希再比对，库中匹配 token_hash
        with self.engine.connect() as connection:  # 只读查询
            row = (
                connection.execute(
                    # 联表取用户基本信息 + 会话的 CSRF 令牌
                    select(users.c.id, users.c.username, users.c.display_name, users.c.role, sessions.c.csrf)
                    .join(sessions, sessions.c.user_id == users.c.id)  # 会话表连接用户表
                    .where(sessions.c.token_hash == digest, sessions.c.expires_at > int(time.time()))  # 令牌哈希匹配且未过期
                )
                .mappings()
                .first()  # 最多命中一行（token_hash 是主键）
            )
        if not row or row["role"] not in {"user", "admin"}:  # 无效令牌、未知角色或已过期
            raise AppError("请先登录或重新登录", 401)  # 401 未授权
        return dict(row)  # 返回身份信息（含 csrf 供后续写请求比对）

    def logout(self, token):  # 登出：按令牌哈希删除会话行
        with self.engine.begin() as connection:  # 写事务
            connection.execute(
                delete(sessions).where(sessions.c.token_hash == hashlib.sha256(token.encode()).hexdigest())  # 删掉该令牌的会话
            )

    def profile(self, user_id, display_name):  # 修改昵称
        with self.engine.begin() as connection:  # 写事务
            connection.execute(update(users).where(users.c.id == user_id).values(display_name=display_name))  # 按 id 参数化更新

    def save_assessment(self, user_id, result):  # 保存一次测评结果
        row = {  # 组装测评行
            "id": identifier(),  # 新测评 id
            "user_id": user_id,  # 归属用户
            "created_at": datetime.now(timezone.utc).isoformat(),  # UTC ISO 时间（可排序）
            "result": result,  # 整包结果 JSON（分数/问卷/建议）
        }
        with self.engine.begin() as connection:  # 写事务
            connection.execute(insert(assessments).values(**row))  # 插入
            self.invalidate_assistant_context(connection, user_id)
        return row  # 返回带 id/时间的完整行

    def history(self, user_id, limit=20, offset=0):  # 分页查询某用户的测评历史
        with self.engine.connect() as connection:  # 只读
            rows = (
                connection.execute(
                    select(assessments)
                    .where(assessments.c.user_id == user_id)  # 归属过滤：只能看自己的
                    .order_by(assessments.c.created_at.desc(), assessments.c.id)  # 按时间倒序（最新在前），id 兜底稳定排序
                    .limit(limit)  # 每页条数
                    .offset(offset)  # 偏移分页
                )
                .mappings()
                .all()  # 取全部命中行
            )
        return [dict(row) for row in rows]  # 转成字典列表

    def assessment(self, user_id, assessment_id):  # 取单条测评（归属校验：user_id + id 双条件）
        with self.engine.connect() as connection:  # 只读
            row = (
                connection.execute(
                    select(assessments).where(assessments.c.user_id == user_id, assessments.c.id == assessment_id)  # 双条件：别人的 id 直接查不到
                )
                .mappings()
                .first()
            )
        if not row:  # 不存在或不属于该用户，统一返回不存在（不泄露他人记录存在性）
            raise AppError("测评记录不存在", 404)
        return dict(row)  # 返回测评行

    def delete_assessment(self, user_id, assessment_id):  # 删除单条测评（同样双条件）
        with self.engine.begin() as connection:  # 写事务
            result = connection.execute(
                delete(assessments).where(assessments.c.user_id == user_id, assessments.c.id == assessment_id)  # 归属过滤删除
            )
            if result.rowcount != 1:  # 删除影响行数不为 1 说明记录不存在（或不属于本人）
                raise AppError("测评记录不存在", 404)  # 404
            self.invalidate_assistant_context(connection, user_id)

    def new_conversation(self, user_id, title, assessment_id):  # 新建会话，可关联一次测评
        if assessment_id is not None:  # 若指定关联测评
            self.assessment(user_id, assessment_id)  # 先校验该测评存在且属于本人（否则 404）
        row = {"id": identifier(), "user_id": user_id, "title": title, "assessment_id": assessment_id, "revision": 0}  # 组装会话行，版本号从 0 起
        with self.engine.begin() as connection:  # 写事务
            connection.execute(insert(conversations).values(**row))  # 插入
        return row  # 返回完整会话行

    def conversation(self, user_id, conversation_id):  # 取单个会话（归属校验）
        with self.engine.connect() as connection:  # 只读
            row = (
                connection.execute(
                    select(conversations).where(
                        conversations.c.id == conversation_id, conversations.c.user_id == user_id  # 双条件过滤
                    )
                )
                .mappings()
                .first()
            )
        if not row:  # 不存在或非本人
            raise AppError("会话不存在", 404)  # 统一 404
        return dict(row)  # 返回会话行

    def conversations(self, user_id, limit=20, offset=0):  # 分页列出某用户的全部会话
        with self.engine.connect() as connection:  # 只读
            return [
                dict(row)  # 逐行转字典
                for row in connection.execute(
                    select(conversations)
                    .where(conversations.c.user_id == user_id)  # 只看自己的
                    .order_by(conversations.c.id)  # 按创建顺序
                    .limit(limit)  # 分页
                    .offset(offset)
                ).mappings()
            ]

    def conversation_messages(self, user_id, conversation_id, limit=30, offset=0):  # 分页读取会话内消息
        self.conversation(user_id, conversation_id)  # 先做归属校验：会话不属于本人直接 404（不暴露他人消息）
        with self.engine.connect() as connection:  # 只读
            return [
                dict(row)  # 转字典
                for row in connection.execute(
                    select(messages)
                    .where(messages.c.conversation_id == conversation_id)  # 会话 id 已通过归属校验
                    .order_by(messages.c.sequence)  # 按序号升序（对话时序）
                    .limit(limit)  # 分页
                    .offset(offset)
                ).mappings()
            ]

    def recent_messages(self, user_id, conversation_id):  # 取会话最近 12 条消息（拼 LLM 上下文用）
        self.conversation(user_id, conversation_id)  # 归属校验同上
        with self.engine.connect() as connection:  # 只读
            rows = (
                connection.execute(
                    select(messages)
                    .where(messages.c.conversation_id == conversation_id)  # 指定会话
                    .order_by(messages.c.sequence.desc())  # 先倒序取最新
                    .limit(12)  # 最近 12 条
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in reversed(rows)]  # reversed 再翻回正序：上下文按时序排列

    def append_turn(self, user_id, conversation_id, revision, question, answer, *, expected_profile_revision=None):  # 追加一轮问答（乐观锁核心）
        with self.engine.begin() as connection:  # 单事务：更新版本号 + 插入两条消息，要么全成功要么全回滚
            if expected_profile_revision is not None:
                from .assistant import profiles

                profile = connection.execute(update(profiles).where(
                    profiles.c.user_id == user_id, profiles.c.revision == expected_profile_revision
                ).values(revision=profiles.c.revision))
                if profile.rowcount != 1:
                    raise AppError("个人资料或记忆已变化，请重新提问", 409)
            changed = connection.execute(
                update(conversations)
                .where(
                    conversations.c.id == conversation_id,  # 目标会话
                    conversations.c.user_id == user_id,  # 归属校验
                    conversations.c.revision == revision,  # 乐观锁：仅当版本号仍等于客户端提交的旧值才更新
                )
                .values(revision=revision + 1)  # 版本号 +1
            )
            if changed.rowcount != 1:  # 更新影响行数不为 1：说明版本号已被别人改过（或会话没了）
                raise AppError("会话已更新或删除，请重新加载后再提交，避免覆盖", 409)  # 409 提示重新加载，防止并发覆盖
            connection.execute(
                insert(messages),  # 批量插入本轮两条消息
                [
                    {  # 用户提问：序号 = revision*2（偶数位）
                        "id": identifier(),
                        "conversation_id": conversation_id,
                        "sequence": revision * 2,
                        "role": "user",
                        "content": {"text": question},
                    },
                    {  # 助手回答：序号 = revision*2+1（奇数位），紧跟提问
                        "id": identifier(),
                        "conversation_id": conversation_id,
                        "sequence": revision * 2 + 1,
                        "role": "assistant",
                        "content": answer,
                    },
                ],
            )

    def delete_conversation(self, user_id, conversation_id):  # 删除会话（消息靠 CASCADE 连带删除）
        with self.engine.begin() as connection:  # 写事务
            changed = connection.execute(
                delete(conversations).where(conversations.c.id == conversation_id, conversations.c.user_id == user_id)  # 归属过滤删除
            )
            if changed.rowcount != 1:  # 影响行数不为 1：不存在或非本人
                raise AppError("会话不存在", 404)  # 404

    def delete_private_data(self, user_id):  # 注销/清除隐私：删除该用户全部会话与测评
        from .knowledge_tables import answer_traces
        from .assistant import memories

        with self.engine.begin() as connection:  # 单事务批量删除
            self.invalidate_assistant_context(connection, user_id)
            connection.execute(delete(memories).where(memories.c.user_id == user_id))
            connection.execute(delete(answer_traces).where(answer_traces.c.owner_id == user_id))
            connection.execute(delete(conversations).where(conversations.c.user_id == user_id))  # 会话（消息经外键 CASCADE 连带删）
            connection.execute(delete(assessments).where(assessments.c.user_id == user_id))  # 测评记录

    def invalidate_assistant_context(self, connection, user_id):
        from .assistant import AssistantRepository, profiles

        repository = AssistantRepository(self)
        repository._ensure(connection, user_id)
        connection.execute(update(profiles).where(profiles.c.user_id == user_id).values(revision=profiles.c.revision + 1))
        repository._invalidate(connection, user_id)
