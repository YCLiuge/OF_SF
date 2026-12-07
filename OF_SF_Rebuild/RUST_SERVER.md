# OverField 原生 Rust 主服

Windows x64 原生主服由一个 `of-game-server.exe` 提供公网 TLS、账号、游戏协议、房间广播、原管理网页和本机管理 API。Tokio 调度玩家连接，PostgreSQL 保存角色、资产和运营设置。服务机需要随包资源和可用的 PostgreSQL。Python 用于开发测试、旧服冷备转换和离线准备客户端资源模板。

发行包中的 `NATIVE-COVERAGE.json` 列出原服实际注册的 294 个玩法请求、58 个管理操作和 53 项 HTTP 方法与路径，并附同一可执行文件的行为测试记录及 SHA-256。正常启动只需解压后的主服目录、数据库连接和自己的证书。

## 新开区服

1. 将 ZIP 完整解压到独立目录。保留与 exe 同级的 `vcruntime140.dll` 和 `resources\data`。ZIP 内的 `SHA256SUMS` 可核验每个文件。
2. 在 PostgreSQL 17 为这个区服创建独立数据库和登录角色，令该角色拥有新区数据库和用于建表的 schema。首次启动会创建数据表、索引和存储函数。同一个数据库一次由一个主服实例持有。默认游戏池为 32 个连接，另需一个区服占用检查连接。启用 Manager 后，另外预留两个管理查询连接和两个管理写入连接。启用操作员密码登录时，操作员数据库另需两个连接。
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

管理进程可使用该令牌取得本区服的核心管理员权限。原管理网页地址为 `http://127.0.0.1:18882/admin/`。网页密码登录还需配置独立操作员数据库的连接串 `OFSF_OPERATOR_DATABASE_URL`。首次初始化可从密钥管理环境提供 8 至 128 字符的 `OFSF_ADMIN_INITIAL_PASSWORD` 创建用户名 `root`，完成后可移除该变量。核心管理员可通过 `POST /admin/v1/operators` 创建操作员，提交 `username`、`password` 和 `operations` 数组。变更权限时向 `/admin/v1/operators/permissions` 提交 `username`、当前 `revision` 和新 `operations`，提交成功后该操作员已有会话即时失效。操作员使用浏览器的 HttpOnly 会话 Cookie 登录。每个账户可见和可用的操作以 `/admin/v1/schema` 及 `/admin/v1/openapi.json` 为准。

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
| `gacha.set`、`gacha.enable`、`events.set` | 修改持久化招募及活动配置。编辑当前配置可使用 GET 返回的 ETag 作为 `If-Match` 条件，过期修订返回 HTTP 409 |
| `reports.resolve`、`update-warning` | 标记已处理举报。核心管理员可按操作 ID 向在场玩家发出两分钟的更新预告，实际关服另行调用 `realm.stop` |
| `release.publish`、`release.withdraw` | 核心管理员提交本地文件、严格递增版本号、SHA-256 和说明。发布成功后启动器可从原入口查询及下载经校验的包。下载使用独立的两个媒体数据库连接 |

```powershell
$authHeader = @{Authorization = 'Bearer ' + $env:OF_ADMIN_TOKEN}
Invoke-RestMethod 'http://127.0.0.1:18882/admin/v1/operations/realm.telemetry' -Headers $authHeader
```

只读管理查询和管理写操作各有独立的连接池。管理快照缓存五秒，`snapshot_age_ms` 表示当前数据距采样的时间。设置提交的回复在数据库事务提交后发出。聊天队列指标为已进入持久化或发布队列的槽位，用来识别突发积压。

## 存档、扩展与兼容性

数据库承担原生服的持久化。备份应覆盖该区服数据库，以及运营者配置的证书、私钥、扩展服务和内容清单。替换主服前，先在停服后的数据库副本上验证新版本。直接复制 exe 和资源即可部署另一个程序副本，每个独立区服需使用自己的数据库。

原生程序提供停服备份和恢复命令。备份目录由数据库操作员控制，目标备份文件须为新文件。恢复前将 `OFSF_DATABASE_URL` 切换到准备好的空数据库。两种操作都要先取得与游戏进程相同的独占租约。需要安装与数据库版本兼容的 PostgreSQL 客户端工具，可通过 `OFSF_PG_BIN` 指向包含 `pg_dump` 和 `pg_restore` 的目录。备份使用 PostgreSQL 自定义格式；还原使用单一事务。只恢复可信来源的备份，归档可能包含数据库函数等可执行对象。参见 [pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html) 和 [pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html)。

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

```powershell
python tools/verify_native_http.py --binary target/release/of-game-server.exe --resource-root 'D:\Games\OverField' --resource-root 'D:\Games\OverField-Historical' --output .local/http-release.json
python tools/package_native.py --http-evidence .local/http-release.json --output dist/OF_SF-Rust-Windows-x64.zip
python tests/portable_native.py dist/OF_SF-Rust-Windows-x64.zip
```

打包器核对原服的游戏消息、管理操作和独立 HTTP 方法与路径，检查验收记录和实际 EXE 的 SHA-256，并将核对结果放进 ZIP。玩法与持久化回归使用前文列出的各域脚本。
