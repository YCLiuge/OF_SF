# OverField 原生 Rust 主服

Windows x64 原生主服由一个 `of-game-server.exe` 提供公网 TLS、账号、游戏协议、房间广播和原生管理 API，并内嵌按需加载的网页工作台。Tokio 调度玩家连接，PostgreSQL 保存角色、资产和运营设置。服务机需要随包资源和可用的 PostgreSQL。Python 用于开发测试、旧服冷备转换和离线准备客户端资源模板。

发行包中的 `NATIVE-COVERAGE.json` 列出原服实际注册的 294 个玩法请求、58 个管理操作和 53 项 HTTP 方法与路径，并附同一可执行文件的行为测试记录及 SHA-256。正常启动只需解压后的主服目录、数据库连接和自己的证书。

## 新开区服

1. 将 ZIP 完整解压到独立目录。保留与 exe 同级的 `vcruntime140.dll` 和 `resources\data`。ZIP 内的 `SHA256SUMS` 可核验每个文件。
2. 在 PostgreSQL 17 为这个区服创建独立数据库和登录角色，令该角色拥有新区数据库和用于建表的 schema。首次启动会创建数据表、索引和存储函数。同一个数据库一次由一个主服实例持有。默认游戏池为 32 个连接，另需一个区服占用检查连接。启用 Manager 后，另外预留两个管理查询连接和两个管理写入连接。启用操作员密码登录时，操作员数据库另需两个连接。
   区服数据库使用 PostgreSQL 直连或会话级连接池，以便同一物理连接连续持有会话锁。通过 `pg_stat_activity.application_name` 可定位控制连接 `ofsf-realm-control`、游戏池 `ofsf-game`、管理池 `ofsf-manager` 及附件池 `ofsf-media`（最多两个连接）。控制连接丢失后，旧主服停止服务，待所有持锁连接退出，新主服方可接管。在启动、停服排空及离线维护期间，在线建角和 SDK 绑定会提示区服忙，可在区服就绪后重试。
3. 为玩家域名准备 PEM 证书链和私钥。玩家连接证书覆盖的域名，使用私有签发机构时须让客户端信任对应的 CA。公网只开放选定的 TLS 端口，游戏与账号内部监听绑定到回环地址。
4. 在解压目录打开 PowerShell。下面的命令读取完整 PostgreSQL URI，如 `postgresql://overfield:PASSWORD@127.0.0.1:5432/overfield`。用户名和口令中的 URI 保留字符需百分号编码。数据库由服务环境提供连接串时可省去前两行。将证书路径替换为这台机器的实际路径。

```powershell
$dbUri = Read-Host 'PostgreSQL URI' -AsSecureString
$env:OFSF_DATABASE_URL = [System.Net.NetworkCredential]::new('', $dbUri).Password
.\of-game-server.exe --resources .\resources --game 127.0.0.1:11033 --http 127.0.0.1:18881 --tls-listen 0.0.0.0:18443 --cert 'D:\OverFieldTLS\fullchain.pem' --key 'D:\OverFieldTLS\privkey.pem' --workers 28 --connections 16384 --pg-connections 32
```

玩家启动器填写 `https://玩家域名:18443`。原版 `OF-SF/1 ACCOUNT` 和 `OF-SF/1 GAME` 共用这个 TLS 入口。服务器默认允许注册。设置 `OF_ACCOUNT_REGISTRATION=closed` 后重启可关闭新注册。设置 `OFSF_REQUIRE_ACCOUNT_CHALLENGE=1` 后重启可要求公网查询、注册和修改口令提供验证码或有效证明。客户端版本标签和未知 Protobuf 扩展字段可以随合法票据发送。

另开一个 PowerShell 检查进程，正常应返回 `status=ok` 和 `engine=rust`。在运行进程的窗口按 Ctrl+C 结束服务，等待程序退出后再升级。

```powershell
Invoke-RestMethod 'http://127.0.0.1:18881/healthz'
```

## 原版运维工具

仓库中的 `tools/legacy_operations.py` 和迁移工具包根目录的同名脚本提供四个原版命令。通过 `--legacy` 指向完整的原版程序目录，工具使用其中的 `of.py`、协议库和游戏资源。Windows 优先使用该目录随附的 Python。命令保留原版参数、标准输出和退出状态，输入与输出的相对路径以当前工作目录为准。

```powershell
$old = 'D:\Restore\OverField-Server'
$ops = '.\tools\legacy_operations.py'
$client = 'D:\TapTap\PC Games\176228'
$version = '2026-11-25-19-54-41'
python $ops --legacy $old resource-check --client-root $client --release $version
python $ops --legacy $old resource-pack --client-root $client --release $version --out '.\evening-original.zip'
python $ops --legacy $old check-player --url http://127.0.0.1:18881 --profile '.\test-player.json'
python $ops --legacy $old postgres-report refresh '.\realm-backup.zip'
python $ops --legacy $old postgres-report verify '.\realm-backup.zip'
```

`resource-check` 核对当前激活的 TapTap 零售版本、清单与可访问的资源文件，输出资源数、总字节数和关键 SHA-256。`resource-pack` 从已有安装或保存的原件创建指定版本的差量 ZIP，并校验所有成员。输出须为新文件。用 `check-player` 可对运行中的区服实际取票、登录并检查首场景，使用该区服签发的测试档案。

新角色在初次登录时进入教程场景 100。收到首场景后再用普通新票登录，会进入广场 9999 的起始公共频道。使用有效的恢复票或客户端重连标记时，会恢复已保存且仍可进入的场景与频道。这也适用于用 `check-player` 检查的角色。

`postgres-report` 接受原服格式的停服备份。通过 libpq 的 `PGSERVICE` 或 `PGHOST`、`PGPORT`、`PGDATABASE`、`PGUSER` 和口令文件选定报告库。可用 `--psql` 指定客户端路径。`refresh` 根据该备份更新 `of_sf_report` schema 中的玩家、库存和快照统计，`verify` 对照同一份备份核验已有报告。

## 跨节点公共场景

有多个独立角色数据库的区服可使用 r13.33 原有的 World/1 配置加入同一世界。每个节点保留自己的角色数据，按 `scenes` 分配公共场景和频道的在线角色视图。一个场景配置为 `["a","b"]` 时，频道 1、3、5 由 a 管理，频道 2、4、6 由 b 管理。

将 `OF_FEDERATION_CONFIG` 设置为本机的节点 JSON 路径。配置含 `world`、`node`、`key`、`bind`、`nodes` 和 `scenes`，证书及私钥路径相对于该 JSON。每个节点配置自己的 `host`、`port`、`cert` 和闭区间 `uids`。所有节点使用相同的世界名、各节点证书指纹、UID 划分和频道分配，区服在可达的专用端口上相互连接。节点证书须覆盖对端访问时使用的 DNS 名或 IP，具备服务端及客户端身份用途。沿用旧配置时可逐个节点切换。

```powershell
$env:OF_FEDERATION_CONFIG = 'D:\OverFieldWorld\node-a.json'
.\of-game-server.exe federation-check --config $env:OF_FEDERATION_CONFIG
.\of-game-server.exe federation-check --config $env:OF_FEDERATION_CONFIG --peers
```

第一条检查命令会输出路由清单摘要和节点 UID 区间。第二条并发进行双向身份认证并向各节点发出只读探测，任一节点未通过时以非零状态退出。每个对端分别拥有四条并发调用通道、四条可接收入站通道和最多 32 个等候调用的位置。单个节点掉线时，其他对端继续独立处理。未设置该环境变量的区服独立运行。

World/1 的每份公告最多包含 512 名角色。统计单位是“一个来源区服发给一个场景归属节点”的全部公开角色，归属该节点的所有场景和频道合计。第 513 名角色出现后，这条路由的完整公告无法发送，最后成功发布的名单在六秒租约到期后撤下。来源区服内的玩家照常游戏，其他路由按各自的人数继续同步。人数回到 512 以内后会自动发布完整名单。多区服规划可按各来源的同时在线人数和玩家实际聚集的频道分配归属节点。

每次来源区服重启都会在自己的 PostgreSQL 中递增发布世代。归属节点拒绝比已接收世代或序号更早的公告。归属节点重启后会更换启动标识，要求来源重新提交完整名单，收到各来源的第一份完整公告后重新建立顺序记录。旧协议的完整公告没有归属节点启动标识，归属节点重启至新世代首次发布之间存在接受旧完整公告的窗口。

## 玩家接续个人存档

### 开放服、启动器与 Mod

公网玩家可以使用自定义客户端。注册和游戏登录使用账号或角色票据；版本字符串供已知版本选择活动展示，玩家可以省略或自定义。登录协议不要求上传安装文件、包体哈希或 Mod 清单。服务端扩展消息的注册与回包约定见 [Mod 接口](MODS.md)。

在原启动器中发布备用线路时，单域名填写 `OF_PLAYER_PUBLIC_PORTS`，多域名填写 `OF_PLAYER_PUBLIC_ENDPOINTS`。二者选其一，依优先顺序最多填写八个互异入口。`OF_GAME_HOST` 是公告的游戏地址。`OF_HTTP_HOSTS` 可添加 HTTP 入口主机名。配置公开线路后，`/local/v1/region` 返回稳定的 `realm_id`。迁移旧区会恢复原值，换线路或重启仍可使用已有区服记录。

开放服默认允许账号与本地角色注册。原部署中的 `OF_REGISTRATION` 可单独控制角色注册，`OF_ACCOUNT_REGISTRATION` 可显式指定密码账号注册策略。两项均支持 `open` 和 `closed`。服主可以在游戏运行期间创建角色以及绑定或解绑 SDK 身份。

```powershell
.\of-game-server.exe create-player --nickname 新玩家 --out .\profiles\new.json
.\of-game-server.exe bind-sdk --profile .\profiles\new.json
.\of-game-server.exe content validate .\catalog.json
.\of-game-server.exe content publish .\catalog.json
```

`content publish` 原子替换 `OFSF_CONTENT_CATALOG` 指定的本地目录文件，默认位置为工作目录的 `of-contracts-content.json`。摘要按客户端实际收到的 UTF-8 内容计算。两次 HTTP 请求间恰逢发布时，客户端可重读清单与内容。旧区冷备中的原目录会随 PostgreSQL 一起恢复；同路径的本地发布文件优先。备份服主自行发布的替换文件时，将该文件与 PostgreSQL 备份一起保存。

### 个人存档导入

玩家使用原启动器登录账号，点击「继承已有存档」，打开备份 ZIP、`snapshot.json` 或备份结果目录，预览旧存档中的身份和进度，再确认应用。正式应用前会重新检查昵称和公开 UID 是否仍可用。已经进过游戏的角色可以按原服规定补录成就和探索历史。实际可用操作、会导入的条目数和冲突原因均由预览返回。

尚未进场的角色可通过原启动器撤销完整导入。区服保存本次修改涉及的行、字段和原值。其他操作若已改变相关进度，撤销会返回冲突。首次真实进场会封存本次导入。区服重启后可重新登录，继续之前的预览、应用或撤销。旧区服完整冷迁移会保留尚未过期的预览以及未封存收据，玩家需要重新登录取得当前区服的操作票据。

## 为已游玩的角色补发私有档案

停服后设置本区服的 `OFSF_DATABASE_URL`，执行 `of-game-server.exe issue-profile --nickname "角色昵称" --out D:\Private\player.json`。也可使用 `--slot` 精确选人，或通过原命令名 `export-player` 调用。省略选择条件时，仅当恰有一名已游玩的角色绑定了 SDK 才会签发。角色名和旧身份昵称均可用于查找。新文件包含该角色的长期登录凭据，原有登录方式仍然有效。

较早版本导入的区服可在停服后用当前迁移工具再次读取同一份原始冷备，以补齐旧身份昵称和原始游玩记录。签发时选择尚未使用的文件名。

## 同机国服 QuickSDK 登录

服主可为同机运行的国服 PC 客户端启用原发行方校验。将游戏监听设为 `127.0.0.1`，设置 `OF_QUICKSDK_VERIFY_URL=https://sdkapi-of.inutan.com/webapi/checkUserInfo` 后启动。默认仅已绑定的角色能通过此方式登录。普通注册和原启动器继续使用区服票据。启用本机席位模式时，以席位启动器的绑定流程为准。

在运行中或已停止的区服执行 `of-game-server.exe bind-sdk --profile PROFILE.json`，按提示输入要关联的 SDK 用户 ID。使用启动器保存的原始私有角色文件。解绑使用 `unbind-sdk --profile PROFILE.json`。旧参数 `--bind-sdk FILE` 和 `--unbind-sdk FILE` 仍可使用。一名 SDK 用户对应一个区服角色。服主若希望通过发行方校验的新用户自动建角，可在启动前设置 `OF_QUICKSDK_CREATE_PLAYERS=1`。清除 `OF_QUICKSDK_VERIFY_URL` 即可在下次启动关闭此项。

发行方校验使用系统信任的 HTTPS 证书，仅提交本次 SDK 用户 ID 和票据。数据库保存带区服随机盐的身份摘要和角色关联。现有区服冷迁移一并保留盐和关联。

## 工作线程与数据库连接

`--workers 28` 指定 Tokio 主运行时使用 28 个工作线程，`--workers 56` 可使用 56 个。启动时按命令行、`OFSF_WORKER_THREADS`、`TOKIO_WORKER_THREADS` 的顺序取第一个设置。显式传入 `auto` 使用自动估算。可以在无数据库的环境中运行 `.\of-game-server.exe --workers 28 --runtime-info` 查看解析结果。工作线程数量在进程启动时生效。已启动的实例会在启动日志与 `realm.telemetry.runtime.worker_threads` 显示实际线程数。

管理端使用独立的 Tokio 运行时。工作线程由 `OFSF_ADMIN_WORKER_THREADS` 设置，默认 1。独立 Windows 客户端、本机及远程接入、操作注册表与工作台扩展见[管理端架构](crates/game-server/MANAGEMENT.md)。

Windows 自动值取进程可用逻辑处理器数的 40% 向上取整，至少为 1。在可见 56 逻辑处理器时初始值为 23。这个估算以本地 20 逻辑处理器实测的 8 个工作线程为起点。56 线程机器的最佳值仍需同规格隔离环境实测确定。Linux 自动值使用进程可用逻辑处理器数。`--connections` 单独控制游戏连接容量，`--pg-connections` 单独控制主 PostgreSQL 连接池上限。每个玩家的网络等待由异步任务承担。

账号密码使用旧服相同的 scrypt 参数。其并行作业数通过环境变量 `OFSF_PASSWORD_JOBS` 单独设置，默认 8。每个运行中的作业约需 32 MiB 算法工作内存。短时登录高峰可等待空位，等候位上限为作业数的两倍，最多 64 个，等待期限为 3 秒。管理操作 `realm.telemetry` 的 `runtime.password_workers` 返回运行数、等待数和各自上限。在线游戏和持票恢复可以独立进行。

## 本机管理 API 配置

在启动主服前设置以下两个环境变量即启用管理端口。若环境已经注入独立的管理令牌，可跳过生成步骤。这个端口只监听 `127.0.0.1`，默认关闭。令牌长度须为 32 至 256 个 URL 安全字符。请将生成的令牌交给本机授权的管理进程。

```powershell
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$buffer = [byte[]]::new(32)
$rng.GetBytes($buffer)
$rng.Dispose()
$env:OF_ADMIN_TOKEN = [BitConverter]::ToString($buffer).Replace('-', '')
$env:OF_ADMIN_PORT = '18882'
```

管理进程可使用该令牌取得本区服的核心管理员权限。本机管理网页地址为 `http://127.0.0.1:18882/admin/`。网页密码登录还需配置独立操作员数据库的连接串 `OFSF_OPERATOR_DATABASE_URL`。首次初始化可从密钥管理环境提供 8 至 128 字符的 `OFSF_ADMIN_INITIAL_PASSWORD` 创建用户名 `root`，完成后可移除该变量。核心管理员可通过 `POST /admin/v1/operators` 创建操作员，提交 `username`、`password` 和 `operations` 数组。变更权限时向 `/admin/v1/operators/permissions` 提交 `username`、当前 `revision` 和新 `operations`，提交成功后该操作员已有会话即时失效。操作员使用浏览器的 HttpOnly 会话 Cookie 登录。每个账户可见和可用的操作以 `/admin/v1/schema` 及 `/admin/v1/openapi.json` 为准。

| GET 路径（相对于 `/admin/v1/operations/`） | 内容 |
| --- | --- |
| `realm.status` | 生命周期与数据库中的账户、角色数量 |
| `realm.telemetry` | 进程、处理计数、在线人数、PG连接与锁等待、聊天持久化及发布队列、共享网络缓冲和背压断开数 |
| `capacity.get` | 当前 TCP 连接槽占用和上限，包含已连接、尚未进图的玩家 |
| `accounts.list` | 已注册账号分页，支持 `query`、`offset`、`limit`，每页最多 100 人 |
| `realm.online` | 已进图角色的 UID、昵称、场景和频道，支持相同的分页参数 |
| `accounts.find`、`accounts.bans` | 按账号名、昵称或 UID 查找，浏览仍有效的封禁 |
| `maintenance.get`、`maintenance.list` | 新登录准入状态，启动器已刊登的公告与图片 |
| `gm.list`、`audit.list` | GM 授权和操作记录，按角色、来源、UTC 日累计的拒绝尝试，以及服管操作审计 |
| `accounts.detail`、`rewards.catalog` | 查看指定角色的等级、货币、物品实例、角色列表，按投递渠道查物品名称与数量上限 |
| `gacha.get`、`gacha.catalog`、`events.get`、`events.catalog` | 查询当前招募配置、活动日程和可选模板 |
| `reports.list` | 按处理状态筛选游戏内举报，显示举报角色、目标和内容 |

写操作用 `POST` 和 JSON 请求体。踢下线、封禁和重置密码先在 PostgreSQL 事务中撤销有效登录、游戏和续连凭据。封禁或踢下线随即断开所选角色当前代次的连接。重置密码还需提供查找时返回的 `password_version` 和用户名，拒绝覆盖更新后的口令。

| 操作 | 参数与效果 |
| --- | --- |
| `accounts.kick`、`accounts.unban` | 提交 `account_ref` |
| `accounts.ban` | 提交 `account_ref`、`reason`，可加 Unix 秒级 `expires_at` |
| `accounts.reset` | 提交 `username`、`account_ref`、`password_version`、`new_password` |
| `maintenance.set` | 提交 `enabled`，可加 `reason` 和当前 `revision`。维护期间已登录玩家可正常游戏，新登录收到维护状态 |
| `notice.publish`、`notice.edit`、`notice.withdraw` | 发布或修改标题、正文及最多四张 PNG/JPEG；修改和撤回指定 `id`。核心管理员可从本地文件刊登图片。JPEG 自动转为原版游戏能显示的 PNG |
| `gm.grant`、`gm.revoke` | 提交 `uid` 或 `username`。游戏内可使用 `help`、`whoami`、`online`、`announce`、`mail` 和 `give` |
| `accounts.profile.update`、`accounts.delete` | 修改昵称、等级或世界等级。删除要求准确填写原账户名和确认账户名。成功提交后关闭该角色当前会话 |
| `capacity.set`、`realm.stop` | 修改实时连接容量，或在本机管理响应送达后正常停服。下次启动显式指定的 `--connections` 优先于持久化容量 |
| `banner.publish`、`banner.list`、`banner.cancel` | 在「公告与版本分发」立即发送游戏横幅、按北京时间定时、查询历史或撤销待发任务。权限可分别授予管理员。重复提交应复用相同的 `operation_id` |
| `gacha.set`、`gacha.enable`、`events.set` | 修改持久化招募及活动配置。编辑当前配置可使用 GET 返回的 ETag 作为 `If-Match` 条件，过期修订返回 HTTP 409 |
| `reports.resolve`、`update-warning` | 标记已处理举报。核心管理员可按操作 ID 向在场玩家发出两分钟的更新预告，实际关服另行调用 `realm.stop` |
| `release.publish`、`release.withdraw` | 核心管理员提交本地文件、严格递增版本号、SHA-256 和说明。发布成功后启动器可从原入口查询及下载经校验的包。下载使用独立的两个媒体数据库连接 |

正常管理停服、Windows 控制台 Ctrl+C / Ctrl+Break、Unix SIGINT / SIGTERM 共用两分钟游戏内预告。当在线人数为零时立即排空。停服前刚完成部署预告，且当前每个连接都已加入该次预告的发送队列时，可以直接排空。Windows 菜单等待主服退出后关闭游戏入口。强制终止进程、掉电和租约丢失没有预告窗口。

定时横幅存入区服 PostgreSQL。进程恢复后补发到期任务，记录当时成功入队和未入队的连接数。游戏协议没有逐台客户端的已读回执。若主服恰好在投递与保存结果之间崩溃，重启会重试这条横幅。

```powershell
$authHeader = @{Authorization = 'Bearer ' + $env:OF_ADMIN_TOKEN}
Invoke-RestMethod 'http://127.0.0.1:18882/admin/v1/operations/realm.telemetry' -Headers $authHeader
```

只读管理查询和管理写操作各有独立的连接池。管理快照缓存五秒，`snapshot_age_ms` 表示当前数据距采样的时间。设置提交的回复在数据库事务提交后发出。聊天队列指标为已进入持久化或发布队列的槽位，用来识别突发积压。

## 存档、扩展与兼容性

数据库承担原生服的持久化。备份应覆盖该区服数据库，以及运营者配置的证书、私钥、扩展服务和内容清单。替换主服前，先在停服后的数据库副本上验证新版本。直接复制 exe 和资源即可部署另一个程序副本，每个独立区服需使用自己的数据库。

备份前停止区服，选择一个新文件名。恢复前将 `OFSF_DATABASE_URL` 指向空的目标数据库。安装与数据库版本兼容的 PostgreSQL 客户端工具，或将 `OFSF_PG_BIN` 指向同时含有 `pg_dump`、`pg_restore`、`psql` 的目录。

备份在持有区服独占租约的连接上导出一致性快照。工具先将自定义格式归档写入目标目录的临时文件，收到原连接确认后再发布。若提示归档已发布但审计失败，请先核对已有文件。恢复使用同一个数据库事务持有独占租约、检查目标为空、写入数据和审计。输入截断、写连接丢失或约束失败时，数据库回滚。只恢复可信来源的备份，归档可以包含数据库函数等可执行对象。[pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html) · [pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html) · [psql](https://www.postgresql.org/docs/17/app-psql.html)

```powershell
$env:OFSF_PG_BIN = 'C:\Program Files\PostgreSQL\17\bin'
.\of-game-server.exe --offline-operation state.backup --archive 'D:\Backups\of-realm-001.dump'
# 将 OFSF_DATABASE_URL 指向空的恢复数据库后执行
.\of-game-server.exe --offline-operation state.restore --archive 'D:\Backups\of-realm-001.dump'
```

备份只覆盖当前区服数据库。若使用独立操作员数据库，另行归档该库并限制访问其中的口令验证数据。

### 从旧区服迁移与回退

使用随同原生程序独立交付的 **Migration Tools** 运维包、同版本旧服安装目录和原版停服 ZIP。先把 `OFSF_DATABASE_URL` 指向新建的独立空库。旧服继续运行时可以拿以前的停服备份做演练。正式切流前需要最后一次停服快照。原生游戏服务器运行不依赖运维包或 Python。全套步骤、Linux 命令和可信备份的处理方法见运维包的 `MIGRATION.md`。

```powershell
$old = 'D:\Restore\OverField-Server'
$kit = 'D:\Restore\Migration'
& "$old\runtime-win64\python.exe" -B "$kit\import_native_backup.py" --legacy $old --backup D:\Backups\cold.zip --binary D:\Rust\of-game-server.exe
if ($LASTEXITCODE -ne 0) { throw "区服导入失败" }
```

导入器先检查目标库与源备份指纹。源数据未收全时，角色和运营数据在同一事务回滚，游戏服务拒绝启动该库。再次提供同一完整备份可以继续。成功后可用 `SELECT roles, imported_at FROM of_native_imports` 对账。导入到已正常运行的区服会因数据库租约而失败。使用已有账号验证 UID、资产、运营设置及重连，再在隔离副本上演练一次 `state.backup`、`state.restore` 和重新登录。

开放前发现问题时，关闭候选服并将玩家入口切回冻结的旧区。原生服已接受玩家写入时，先停写并保全当前原生数据库，再从 PostgreSQL 备份或既有的时间点恢复体系恢复服务。切回旧 SQLite 会丢失切流后的玩家进度。现有工具支持旧档到原生库的单向迁移。

原版账号启动器、原生游戏客户端与自定义客户端可连接此服。游戏进程不会加载旧版 Python 服务端插件。可用 `OFSF_MODS` 指定 JSON 清单，将自定义消息 ID 映射至单独的本机扩展服务。公开内容目录可通过 `OFSF_CONTENT_CATALOG` 指定，玩家通过 `/of-contracts/v1/realm` 和 `/of-contracts/v1/content` 获取清单。

原生业务覆盖账号、角色、社交、场景与多人、住宅、竞技和副本、剧情、经济与仓库、活动、运营和迁移。定位某个客户端请求时，先查包内清单中的原消息 ID 及 Rust 领域，再按运行时计数和业务日志定位。容量结果要结合房间人数、写入类型与延迟分位数解读。

## 本机 PC 启动器与资源

运行在同一台机器上的 PC 启动器通过本机 HTTP 端口调用 `/dispatch/get_login_url_list`、`/dispatch/client_hot_update`、`/dispatch/region_info`、`/dispatch/get_notice_list` 和 `/dispatch/get_notice_url_list`。原版 `/private-game` 前缀同样有效。`OF_DISPATCH_URL` 可设置启动器使用的专用地址，默认采用本机 HTTP 监听端口。`OF_NATIVE_SESSION` 可设置启动器从 `/healthz` 识别的实例标记。

独立 Win64 发行包内的 `resources` 提供服务端玩法配置。需要向游戏客户端提供 YooAsset 文件时，另设 `OF_CLIENT_ROOT` 指向已安装游戏的根目录，其中包含 `version` 与 `launcher_Data`。服务端启动时验证原版资源清单摘要并索引对应版本的 Bundle。客户端可使用 GET、HEAD 和单段字节范围续传。未设置客户端目录时，热更新接口返回原版约定的 HTTP 503，账号、游戏和服务器配置仍由发行包提供。

运营动态活动或固定历史资源版本时，用离线工具包中的 `prepare_retail_overlays.py --legacy <旧服目录> --client <客户端目录> --output <模板目录>` 准备一次模板，并设置 `OF_CLIENT_OVERLAYS` 指向模板目录。运行中更改广场、常驻活动或祝福后，Rust 按当前运营设置发布新清单。只需静态原版镜像时可显式设置 `OF_RETAIL_STOCK_ONLY=1`。

`OF_RETAIL_DOWNLOADS` 控制每实例同时流式发送的客户端资源包数量，默认 8，可设为 1 至 192。`OF_RETAIL_METADATA` 单独限制版本、清单、摘要和 HEAD 请求，默认 16，可设为 1 至 32。对应额度用完时该类请求返回 HTTP 429。两类额度都计入本机 HTTP 的 256 个连接上限，按最大值配置也为账号和其他 HTTP 操作预留至少 32 个连接位置。

本机 Windows 一键启动使用 `OF_ACCOUNT_NATIVE=1` 和 `OF_PRIVATE_CLIENT_EXE`。指定已准备的游戏 `launcher.exe` 绝对路径，同目录需包含 `.of-private-client.json`。启动器向本机账户接口提交自己的登录票和它直接创建的 Unity 子进程标识。服务端用 Windows 连接所有者、父子关系、可执行文件和进程创建时间确认后，才把下次游戏登录关联至该账户。国服 TapTap 渠道还校验产品发行方身份，按原启动器配置 `OF_QUICKSDK_VERIFY_URL`。公网 TLS 玩家继续从账号网关领取一次性游戏票。

## 从工作区重新打包

### 复测玩家与运营流程

下列验收使用能创建临时数据库的 PostgreSQL 测试账号。先把 `OFSF_DATABASE_URL` 指向该测试实例，命令中的可执行文件应与要验证的候选版本相同。脚本为每次运行建立独立数据库，并在退出时清理。

```powershell
python tests/rust_native_fullsave.py --binary target/release/of-game-server.exe --world
python tests/rust_native_fullsave.py --binary target/release/of-game-server.exe --dye
python tests/rust_native_fullsave.py --binary target/release/of-game-server.exe --pin
python tests/rust_native_fullsave.py --binary target/release/of-game-server.exe --plaza
python tests/rust_native_fullsave.py --binary target/release/of-game-server.exe
python tests/rust_backup.py --binary target/release/of-game-server.exe --operators --world
python tools/package_migration.py --output .local/OF-SF-Migration-check.zip
python tests/rust_backup.py --binary target/release/of-game-server.exe --operators --world --kit .local/OF-SF-Migration-check.zip
```

`--world` 用三名 TLS 客户端检查调查、好友裂隙的组队和结算、补给、月石、GM 月点及武器防具拆解。`--dye` 对照国服调色资源，覆盖消费、角色归属、未保存配色重连和勋章领奖。`--pin` 检查二级口令、独立盐、失败次数、冻结与物理连接换代。`--plaza` 检查不同房间的表情、互动、营火与合奏，以及需要亲密度的双人动作、击掌、骰子和限时教学。管理员可查看 `realm.telemetry` 的 `plaza_requests`，按原消息 ID 查询区服本次启动以来的请求数。

不带选项的 `rust_native_fullsave.py` 将原服实际兑换 `OFFULLSAVE` 后的存档与 Rust 的 PostgreSQL 数据逐项对账，也验证最后一步写库失败时的回滚。`rust_backup.py --operators --world` 验证旧服停服归档、不同角色的裂隙归属、运营状态和旧口令能否在独立 Rust 服上恢复。各项验收需要原服 Python 客户端测试依赖。线上 Rust 进程只需 PostgreSQL 和随包游戏资源。

### 生成发行包

打包机需要 Rust stable、已缓存的锁定依赖和 Python 3.11 以上版本。在 `OF_SF_Rebuild` 执行以下命令。将输出文件名换成新名称。打包器验证原版资源与运行库摘要，并把锁定 Rust 依赖的许可证文本收入 ZIP。

```powershell
cargo build --release --locked -p of-game-server --bin of-game-server
```

通过测试数据库设置 `OFSF_DATABASE_URL` 后，使用下面的命令重建验收记录与 ZIP，再从独立解压目录验证原版客户端注册、进图、存档、重连和本机管理 API。测试依赖原版测试客户端、OpenSSL 及有权新建临时数据库的专用 PostgreSQL 账号。

正式打包还须提供该二进制的 HTTP 验收文件。第一个客户端根目录提供可挂载的原版客户端，后续目录提供运营配置测试所需的历史发行文件。验证程序新建独立数据库，结束后删除。日志和输出记录不会写入这些客户端目录。

如果完整原服运行包放在仓库外，向以下三个命令分别追加 `--legacy "原服目录"`。生成离线迁移工具包时，使用 `tools/package_migration.py --compiler "原服目录"` 选择相应资源编译器。

```powershell
python tools/verify_native_http.py --binary target/release/of-game-server.exe --resource-root 'D:\Games\OverField' --resource-root 'D:\Games\OverField-Historical' --output .local/http-release.json
python tools/package_native.py --http-evidence .local/http-release.json --output dist/OF_SF-Rust-Windows-x64.zip
python tests/portable_native.py dist/OF_SF-Rust-Windows-x64.zip
```

打包器核对原服的游戏消息、管理操作和独立 HTTP 方法与路径，检查验收记录和实际 EXE 的 SHA-256，并将核对结果放进 ZIP。玩法与持久化回归使用前文列出的各域脚本。

## 已有独立玩家网关的生产切换

1. 保留原有 FRP 线路、TLS 证书、独立网关及其读取的区服身份库，记录网关的本机账号和游戏后端地址。先在另一组回环端口，用与正式切换相同的 Rust EXE、迁移包和旧冷备演练。建立可随主机重启的 PostgreSQL 服务，分别准备区服库和操作员库。经原网关协议取票、进图、写入设置并重连；验证普通操作员权限，以及现役扩展的聊天收发和更新下载。生产切换使用空区服库重新导入最终冷备，演练产生的玩家变更留在演练库。
2. 在旧服本机，以已授权的核心管理员调用下列操作。将 `$adminBase` 设为旧服实际的本机地址（含端口），`$authHeader` 使用旧服自己的管理员凭据。记录回执中的在线接收人数，等待回执给出的剩余秒数，再暂停公开准入并正常停旧主服。重试通知沿用同一个 `$operationId`。旧服向玩家发出游戏内滚动通知，也会向倒计时内新进场的玩家补发。

   ```powershell
   $operationId = [guid]::NewGuid().ToString('N')
   $body = @{operation_id = $operationId} | ConvertTo-Json
   $warning = Invoke-RestMethod "$adminBase/admin/v1/operations/update-warning" -Method Post -Headers $authHeader -ContentType 'application/json' -Body $body
   $warning.result | Select-Object recipients, remaining_seconds
   Start-Sleep -Seconds $warning.result.remaining_seconds
   ```

3. 保持公开入口暂停，制作旧区最终停服 ZIP 及独立操作员库备份，保存备份时间与摘要。使用前文的导入器恢复两库，并在隔离入口用运营测试角色核对原 UID、昵称、资产、取票与进图。检查随旧区恢复的网关密钥能让原网关成功取得账号票据，原管理员可用原口令登录。
4. 让 Rust 监听原网关配置的两个回环后端地址，核对 `/healthz` 的 `engine=rust` 后恢复公开入口。通过公开线路实际请求 ACCOUNT 并使用返回的票据进入 GAME，再断线取票重连。核对两个扩展服务的功能、在线人数和存档。开放前失败时可按前文切回冻结旧区。开放后已有玩家写入时以 PostgreSQL 恢复流程保留新进度。

客户端可在注册及登录时省略或自定义版本和 Mod 字段。BiliBili 本地热更新镜像另需原版 `2026-10-21-14-06-13` 与 `2026-11-25-19-54-31` 清单才能完成原件验证。如运营承诺提供这个渠道的全量资源下载，应在放行前用该安装目录逐文件比对公开 HTTP。仅使用账号及游戏协议的客户端可直接在切换演练中验证登录与重连。

2026-12-07 核验的两个现役 Mod 服务可继续随各自的 Windows 任务运行。聊天任务启动 .NET 9 的 `Chat.Server` 1.3.1 并监听 9000，实测读到 `WELCOME` 且 `PING` 收到对应的 `PONG`。更新任务启动 .NET 6 的 `TcpFileServer` 1.0.0 并监听 10086，从独立的 Mod 发布目录取文件；一次 4,123 字节的下载与磁盘原件摘要一致。两项任务的启动脚本、部署程序集引用及协议处理都独立于旧区服数据库。切换游戏后端时可保留两项任务与发布目录，按同一路径复核。

### 切换 Windows 服主管理菜单

现网开机任务 `OF_SF-Realm` 通过 `ops/run-task.ps1 -Role Realm` 启动旧服，并允许失败重试五次。原有五个菜单通过 `ops/Manage-Server.ps1` 实现启动、停止、重启、状态及备份。原备份命令是 `of.py --state … backup`，产物为旧区 ZIP。正式启用 Rust 时应同时切换这两个入口。管理窗口 `OF_SF_Manager.cmd` 随后会打开 Rust 本机管理网页。

复制发行包内的 `windows/realm.example.json`，将相对于服务器根目录的程序、资源、备份和环境文件路径改为实际位置。本区原管理端口为 **18991**，示例中新开的区服使用 18882。将 `arguments` 中的 `--workers` 设置为本次核准的值；示例为 28，也可显式设为 56。环境文件是仅供运行账户与服主管理员读取的 UTF-8 JSON 对象，其中配置字符串 `OFSF_DATABASE_URL`、`OFSF_OPERATOR_DATABASE_URL`、`OFSF_PG_BIN`、`OF_ADMIN_TOKEN`，以及现网启用的 `OF_CLIENT_ROOT`、资源模板和公共线路等服务环境变量。环境已由服务账户注入时可省略 `environment_file`。

```powershell
# 指向本机安装根目录、已解压的发行包和适配当前部署的配置副本
$install = Join-Path $releaseRoot 'windows\Install-NativeRealmMenus.ps1'
& $install -ServerRoot $serverRoot -Action Stage -Config $settingsPath
```

预置后原任务仍可按旧流程运行，原入口的同目录副本后缀为 `.before-native`。正式切换先从旧服发出跑马灯，等倒计时结束执行 `HoldIngress`。该命令保存并暂停配置中的公开网关任务，检查这些网关的监听端口已释放。旧版停止和最终备份完成后，按前文向目标库导入旧档，再执行以下操作。

```powershell
$control = Join-Path $serverRoot 'ops\NativeRealm.ps1'
& $control -ServerRoot $serverRoot -Action HoldIngress
# 此处完成旧服停服、最终备份和原生迁移
& $install -ServerRoot $serverRoot -Action UseNative
& (Join-Path $serverRoot 'ops\Manage-Server.ps1') -Action Start
& (Join-Path $serverRoot 'ops\Manage-Server.ps1') -Action Status
# 通过隔离网关实际完成取票、进图与重连后恢复公开入口
& $control -ServerRoot $serverRoot -Action OpenIngress
```

适配器在原有任务中前台运行 Rust。旧启动脚本会先照常设置区服环境，到原 Python 游戏进程启动处直接交给 Rust。现役的 `OF_GAME_HOST`、`OF_REGISTRATION`、`OF_ACCOUNT_REGISTRATION` 与 `OF_QUICKSDK_CREATE_PLAYERS` 由此同名继承。独立网关继续由原来的任务分支启动。管理员的服务环境 JSON 可覆盖继承值，游戏、HTTP 和管理端口分别使用配置中的 `game_port`、`http_port`、`admin_port`。SQLite 的缓存、WAL 与库存读取进程设置在 PostgreSQL 下由数据库参数和原生工作池取代。

启动时核对游戏、HTTP、管理监听的实际进程及健康回复，停止时由管理 API 正常排空。原五个菜单沿用现有名称。备份菜单在停服后将游戏库导出为 `realm.dump`，并在配置操作员库时一并生成 `operators.dump`。全部成功后才发布带 `SHA256SUMS` 的备份目录；原先在线的区服随后自动重启，`-NoRestart` 可保持停服。生产示例将 `OF_SF-PlayerEntryGateway` 等四个公开网关纳入切换，四条 FRP 隧道和两个独立 Mod 任务可在切换期间继续运行。

服主更新 Rust 服务端时沿用原管理脚本的 `Deploy`。提供发行 ZIP 时，它会在玩家仍可游戏期间校验包内逐文件摘要和主程序版本记录，把程序放到按 ZIP SHA-256 命名的独立目录。随后暂停公开入口、正常停服并备份两个已配置的库，原子切换版本配置。启动成功后才恢复此前开放的线路。已经暂停公开入口时，更新后仍可在隔离入口验收，再手动执行 `OpenIngress`。操作员可通过 `Status` 查看当前服务端发行摘要和名称。启动器的客户端发布使用管理 API 的 `release.publish`。

```powershell
$menu = Join-Path $serverRoot 'ops\Manage-Server.ps1'
& $menu -Action Deploy -ZipPath $serverZip -ReleaseName '维护窗口 A'
& $menu -Action Status
# 选回上一份服务器程序和资源，保持停服，保留当前 PostgreSQL 数据
& $menu -Action Deploy -ReleaseName previous -NoRestart
# 也可按已安装发行包的完整 ZIP SHA-256 重新选版
& $menu -Action Deploy -ReleaseName $installedReleaseSha
```

选回旧 Rust 程序前，需确认它能读取当前数据库的结构。数据库版本无法向前兼容时，在独立数据库恢复部署前的备份并核对后再放行。服务端发行 ZIP 来自管理员信任的发布渠道，发布者身份核对使用渠道公布的 ZIP SHA-256。

正式放行前回切旧服时保持 `HoldIngress`，正常停止 Rust，执行 `UseLegacy`。直接启动原 `OF_SF-Realm` 任务，在回环验证旧服后再用 `OpenIngress` 恢复原已启用的网关。需要恢复原版三个入口文件时，`RestoreFiles` 会核对文件再逐字节恢复。服主在预置后自行改过入口时工具会提示具体文件。回切的存档范围见前文「从旧区服迁移与回退」。

`Status` 汇总公开网关和只观察的任务、监听端口、角色总数、在线人数、TCP 容量、工作线程和数据库锁等待。汇总读取需要管理令牌；服务和端口的基础状态可独立查看。每次启动的原生 stdout 与 stderr 分别写到 `state/native-logs` 下以 UTC 时间和进程号命名的文件。

维护者可在 Windows PowerShell 5.1、Python 和独立 PostgreSQL 测试实例上复验。将 `OFSF_DATABASE_URL` 指向可建测试数据库的身份，指定冻结的程序、原生玩法资源目录、包含 `psql.exe`、`pg_dump.exe` 和 `pg_restore.exe` 的客户端目录。测试使用临时运维目录、合成的菜单和任务状态，真实启动 Rust、办理部署并恢复两个数据库。

```powershell
python tests/windows_realm_menus.py --binary $candidate --resources $resources --pg $pgBin --report .\menus-result.json
```
