"""Personal-data tables: ownership is part of every private record."""
# 模块说明：个人数据表定义（SQLAlchemy Core 风格）——每条私人记录都必须带上归属人（user_id）。

from sqlalchemy import JSON, Column, ForeignKey, Integer, MetaData, String, Table, Text, UniqueConstraint  # SQLAlchemy：JSON 列类型、列定义、外键、整数、元数据容器、字符串、表对象、长文本、联合唯一约束

metadata = MetaData()  # 元数据容器：收集本模块全部表定义，建表/迁移时统一引用
users = Table(  # 用户表：账号体系根表
    "users",  # 表名 users
    metadata,  # 归属上述元数据容器
    Column("id", String(36), primary_key=True),  # 用户 id：36 字符（UUID 字符串）主键
    Column("username", String(32), unique=True, nullable=False),  # 用户名：最长32，唯一，非空
    Column("password_hash", Text, nullable=False),  # 密码哈希：只存哈希不存明文，Text 长文本
    Column("display_name", String(60), nullable=False),  # 显示昵称：最长60，非空
    Column("role", String(20), nullable=False, default="user"),  # 角色：默认普通用户（预留 admin 等权限区分）
)
sessions = Table(  # 登录会话表：一次登录对应一行
    "login_sessions",  # 表名 login_sessions
    metadata,  # 归属元数据容器
    Column("token_hash", String(64), primary_key=True),  # 会话令牌哈希：64 字符（SHA-256 十六进制）主键——库内同样只存哈希
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False),  # 归属用户：外键；CASCADE=删用户时连带删除其全部会话
    Column("csrf", String(64), nullable=False),  # CSRF 令牌：防跨站请求伪造，每会话一个
    Column("expires_at", Integer, nullable=False),  # 过期时间戳：整数秒级（Unix 时间），到期即失效
)
assessments = Table(  # 测评记录表：保存每次问卷测评结果
    "assessments",  # 表名 assessments
    metadata,  # 归属元数据容器
    Column("id", String(36), primary_key=True),  # 测评 id：UUID 字符串主键
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),  # 归属用户：级联删除；index=True 加索引（按用户查历史的高频路径）
    Column("created_at", String(40), nullable=False),  # 创建时间：ISO 字符串存储（最长40），非空
    Column("result", JSON, nullable=False),  # 测评结果：整包 JSON（分数/问卷/建议等），结构随业务演进
)
conversations = Table(  # 会话（对话）表：一轮问答的容器
    "conversations",  # 表名 conversations
    metadata,  # 归属元数据容器
    Column("id", String(36), primary_key=True),  # 会话 id：UUID 字符串主键
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),  # 归属用户：级联删除，带索引
    Column("assessment_id", ForeignKey("assessments.id", ondelete="SET NULL")),  # 关联测评：可空；被关联测评删除时置 NULL（保留会话本身）
    Column("title", String(80), nullable=False),  # 会话标题：最长80，非空
    Column("revision", Integer, nullable=False, default=0),  # 版本号：乐观并发控制——每次修改 +1，防止并发覆盖
)
messages = Table(  # 消息表：会话内的逐条问答记录
    "messages",  # 表名 messages
    metadata,  # 归属元数据容器
    Column("id", String(36), primary_key=True),  # 消息 id：UUID 字符串主键
    Column("conversation_id", ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True),  # 归属会话：级联删除（删会话连带删消息），带索引
    Column("sequence", Integer, nullable=False),  # 序号：会话内第几条，用于按序读取
    Column("role", String(16), nullable=False),  # 角色："user"/"assistant" 等，区分谁说的
    Column("content", JSON, nullable=False),  # 消息内容：JSON 结构（正文+证据+状态等），可随业务扩展
    UniqueConstraint("conversation_id", "sequence"),  # 联合唯一约束：同一会话内序号唯一，杜绝重复序号/乱序冲突
)