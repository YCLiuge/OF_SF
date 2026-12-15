# 从玩家症状定位到代码

## Rust 主服

| 症状 | 首先核对 | 相关代码 |
|---|---|---|
| 连接慢、握手完成后进不去 | `realm.telemetry.network` 的 TLS 连接数、游戏连接数和拒绝数，`capacity.get` 的游戏额度 | [公网入口](crates/gateway/src/lib.rs) · [验票与接管](crates/game-server/src/network.rs) |
| 多人同屏移动卡顿 | 房间人数、出站字节、慢读断开数，同时记录客户端计划发送与实际发送的 P99 | [房间广播](crates/game-server/src/scene.rs) · [输出预算](crates/game-server/src/network.rs) |
| 循环动作时延迟升高 | 间隔 10 秒读取两次 `realm.telemetry`。比较 `scene_fanout` 中 1970 和 1922 的通知数、收件人次数与合并次数，再查 `network.slow_stages` 中心跳排队和套接字写入耗时 | [动作连播](crates/game-server/src/scene/actions/loops.rs) · [延迟指标](crates/game-server/src/network/delay.rs) |
| 烟花未出现或重复出现 | 进场快照 1016 带当前场次。已在场玩家开场时各收一次 2160，结束时用 1208 恢复场景时间 | [场次和同步](crates/game-server/src/management/fireworks.rs) |
| 移动流畅，设置或交易回包慢 | `realm.telemetry.persistence` 的池上限与空闲数，测试库的 PostgreSQL 等待事件和提交时长 | [设置批处理](crates/game-server/src/profile/preferences.rs) · [资产结算](crates/game-server/src/economy/settle.rs) |
| 某个客户端操作响应异常 | 在 `of-game-server.exe --list-routes` 输出中查原版请求号，再核对对应事务和通知的先后顺序 | [路由表](crates/game-server/src/routes.rs) · [主分派](crates/game-server/src/runtime/dispatch.rs) |
| 输入密码后排队、已在线玩家正常 | `realm.telemetry.runtime.password_workers` 的在用数、等待数和上限，主机可供 scrypt 使用的内存 | [密码作业队列](crates/game-server/src/accounts/password_workers.rs) |

## 已封存的个人存档钓鱼修复

在发行包目录执行以下命令。第一条从玩家自持的原始全进度备份生成仅含公开 UID、装备序列摘要、鱼竿条目与耐久的证明。其余两条使用环境变量 `OFSF_DATABASE_URL` 选定 PostgreSQL 区服，要求主服已停止。默认仅预览。核对输出后，用相同参数加上 `--apply` 写入。

~~~powershell
.\of-game-server.exe fishing-rod-proof --source player-backup.zip --out rod-proof.json
.\of-game-server.exe recover-fishing-rods --proof rod-proof.json --before realm-before-wear.zip
.\of-game-server.exe recover-fishing-level --uid 123456
~~~

`--before` 使用旧版在鱼竿消耗前生成的完整区服备份 ZIP。工具匹配封存回执、完整装备序列、实例及历史耐久，保留玩家后来消耗的耐久。已修复的实例可安全重试。由早期 Rust 转换器迁入的存档若提示缺少原服修复记录，使用新版迁移工具向同一数据库重放首次迁入的那份原始备份即可补回标记。详情见[实现](crates/game-server/src/accounts/import/fishing_recovery.rs)。

Windows 独立管理应用和网页工作台通过 Rust 主服认证。管理端自己的运行时、数据库连接池、远程连接方式及按领域定位的源码入口见[管理端架构](crates/game-server/MANAGEMENT.md)。

## 旧兼容服

区服入口是 [of_rebuild.py](of_rebuild.py)，负责读取配置、装配服务、绑定存储和管理关闭顺序。运维请求由原服 Manager 完成鉴权，再进入重构服的管理路由。网关、场景、设置库和资产库可分别构建与测试。下表中的路径按请求执行顺序排列。

| 症状 | 先看什么 | 负责的代码及验证 |
|---|---|---|
| 外网玩家无法加入 | 区分 TLS 握手、账号注册/登录、验票及首屏四个阶段。检查同一区服的端口配置与活动实例 | [网关进程](crates/gateway/src/main.rs) → [账号转发](crates/gateway/src/account.rs) 或 [游戏隧道](crates/gateway/src/game.rs) → [游戏收包](compat/shared_input.py)。[双玩家 TLS 回归](crates/gateway/tests/legacy_tls.py) |
| 能聊天但移动卡，或心跳正常但发奖慢 | 同时看移动实发 RTT、频道人数、实际投递数、心跳 RTT 和持久回执。排队直方图可辨别工作线程调度压力 | [按房间派发与心跳](compat/realm_hotpath.py) → [并发门与线格式](crates/realm/src/lib.rs)。经济操作同时检查旧服存储锁和 PG 账本调用路径。[混合负载](tests/mixed_load.py) |
| 一个客户端经常在切频道时掉线 | 查日志 `Game close reason` 的阶段、消息号、断开位置。检查 `send_failure` 与 `backpressure` 计数。前者记录底层错误，后者记录队列占用 | [共享收包与 Windows 部分写入](compat/shared_input.py) → 原版待发 FIFO。[强制短写与慢客户端回归](crates/realm/tests/shared_readers.py) |
| 设置写成功但读取不一致 | 核对活动区服、角色槽位、PG 绑定、写错误数和操作延迟桶。开启 PG 后，SQLite 里的旧值是迁移时点的快照 | [原生设置与导出](compat/archive.py) → [Rust 存储入口](crates/archive/src/lib.rs) → [SQL 配额和事务](crates/archive/src/schema.sql)。[迁入和回退回归](tests/archive_roundtrip.py) |
| 私人家园装饰不同步 | 区分布局、所持物品与场景快照。检查提交失败后重新载入过程中该房间的表现 | [原生家园适配器](compat/decor.py) → [布局事务](crates/archive/src/decor.rs)。[房主与访客回归](tests/room_decor_roundtrip.py) |
| 管理台慢或显示过期状态 | 容量接口读取实时连接数，概览带采样时间与年龄，账号结果按短时间窗口排序。先核对请求的是哪个实例及哪个接口 | [操作路由与失效条件](compat/management/routes.py) → [账号目录](compat/management/directory.py) 或 [概览与指标](compat/management/telemetry.py)。[分页、权限和只读回归](tests/management_regression.py) |
| 停服、重启或回退失败 | 用同一 `--state` 查健康和请求停服。检查该目录的活动实例、PG 租约、目录备份和目标库。如果另一个活跃区服持有租约，应先确认实际所有者 | [实例代次、端点与停服](supervisor/control.py) → [区服主管](of_rebuild.py) → [数据库租约](crates/archive/src/lib.rs)。[生命周期回归](tests/supervisor_lifecycle.py) |

## 看懂管理指标

服主在既有管理 API 中调用 `realm.telemetry`，或以已有的管理凭据访问 `GET /admin/v1/operations/realm.telemetry`。旧版管理界面可能只显示其中一部分字段。

| JSON 字段 | 含义 |
|---|---|
| `sampled_at_unix_ms`、`snapshot_age_ms` | 最近一次概览采样的时间与年龄 |
| `runtime.input_mode`、`runtime.preference_backend` | 当前真正生效的收包方式、设置权威库 |
| `runtime.native_handler_count`、`runtime.mod_routes` | 本实例已加载的原生处理器数量，以及服主安装的插件文件名、请求号和回复号 |
| `runtime.input_stats.dispatched`、`queue_counts` | 共享输入按 login、work、preferences、realtime、ticks、mods 分类的工作池提交数，以及从入队至工作线程开始执行的采样耗时。每个分片的每类提交按 1/64 采样。移动在 I/O 线程完成或转工作线程的数量可通过 `movements.direct`、`movements.worker` 读取 |
| `runtime.input_stats.closes`、`frame_bytes_in_use` | 连接关闭原因的累计次数、已预留给在途游戏帧的字节数。独立的出站队列受帧数和字节数限制 |
| `runtime.archive_stats` | 原生设置的读写数、失败数、池连接总数、空闲数和请求耗时桶。读写耗时包括等待池连接和存储执行。累计桶计数按区间给出，相邻时间点相减获得观察窗口 |

生产变更按同一条业务链回归。协议更改先跑原生字节和会话测试；涉及资产同时注入提交失败与重试；改管理查询同时跑权限和大目录回归；切换持久化前在停服副本完成迁入、重启和导出。发布时同时保留二进制版本、兼容服务源码版本、资源版本、运行参数和测量负载，便于复盘尾延迟。
