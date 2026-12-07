# 旧区服存档离线导入

这个运维工具将原版停服备份投影到单独的 PostgreSQL 数据库。准备可信旧服的完整安装目录，包括同版本资源、原服模块和依赖，以及同版本原生服程序。Windows 可以直接使用旧服附带的 Python。Linux 使用与原安装的 vendor/linux-x86_64 相容的 Python 和本平台构建的 of-game-server。运行游戏和新建原生区服无需安装此工具。

## 准备和演练

1. 保留旧服备份原件，记录文件 SHA-256 和创建时间。演练可以使用以前生成的停服备份。旧服备份命令为 `python of.py --state <停服状态目录> backup <新备份.zip>`。保留原版程序、配置、证书、原始备份和切换前的实际访问地址。
2. 使用有足够磁盘空间的运维机。将工具 ZIP 解压到独立目录，核对交付渠道提供的 ZIP SHA-256。临时目录会包含角色存档与凭据验证数据，须使用当前操作员的私有目录。工具仅在本机回环端口启动旧协议投影服务。
3. 建立单独的空 PostgreSQL 数据库，使用只能写入该目标库的凭据。通过环境变量 `OFSF_DATABASE_URL` 设置连接串。核对 `current_database()`、主机和端口。不要将含密码的连接串写入命令历史。每次演练使用自己的目标库和测试端口。
4. 在旧兼容服启用过外部 PostgreSQL 存档时，需先在与原服隔离的完整副本上用对应版本 `of_rebuild.py export-archive --state <副本状态目录>` 将绑定的数据导回 SQLite。该命令需要正确的兼容服 PostgreSQL 绑定和运行库。检查导出完成后，重新生成旧格式停服备份。原生导入只接受完整的自包含备份。

Windows 示例（PowerShell，路径替换为本机实际目录）：

```powershell
$old = 'D:\Restore\OverField-Server'
$kit = 'D:\Restore\Migration'
$binary = 'D:\Restore\Rust\of-game-server.exe'
$backup = 'D:\Backups\cold.zip'
Get-FileHash -Algorithm SHA256 -LiteralPath $backup
& "$old\runtime-win64\python.exe" -B "$kit\import_native_backup.py" --legacy $old --backup $backup --binary $binary
if ($LASTEXITCODE -ne 0) { throw "旧存档导入失败，保留备份并检查上面的原因" }
```

Linux 示例：

```sh
python3 -B /srv/migration/import_native_backup.py --legacy /srv/legacy/OverField-Server \
  --backup /srv/backups/cold.zip --binary /srv/native/of-game-server
```

加载器检查数据库文件摘要与 SQLite 完整性，在临时副本上取得原角色信息，再通过匿名管道交给 Rust。角色数据、运营设置及导入回执同事务提交。正常结束输出 `Imported N native roles`。对同一停服目标重试同一个备份会输出 `Already imported N roles`。只有源指纹一致可以重试中断的导入。导入未完成的库会拒绝作为游戏服启动。已运行的原生服持有本库独占租约，导入请求会被拒绝。

在独立端口启动候选实例，实际使用已有口令和本地角色凭据登录，核对 UID、频道、角色名、资产、进度、家园、邮件及运营配置。用本服玩家实际使用的自定义字段验证一次写入、断线重连和重启。在测试副本上执行原生停服备份并恢复到另一个新数据库，重新登录对账。演练打开玩家入口之前，保留这三份数据及各自时间点：旧原件、验证通过的首次原生快照、放行后持续产生的新备份。

旧版独立玩家网关使用身份库中的区服密钥转发账号请求。当前迁移工具和 Rust 主服会从冷备恢复这把密钥。如果之前使用过较早的工具导入该库，停掉 Rust 进程，用上述命令重新导入首次迁移时的同一份冷备。回填密钥后启动 Rust，通过原有玩家入口和原有账号口令验证登录。旧网关仍需使用原区服的身份库启动。

## 保留管理员账号与权限

r13.33 将管理账号放在区服目录旁。区服使用 `state\realm` 时，账号文件是 `state\.realm.operators.sqlite3`。停服后通过 SQLite 的 backup API 备份完整管理库，或在所有连接关闭后保留整份数据库及其伴随文件；游戏冷备单独保存。

为 Manager 创建专用 PostgreSQL 数据库。通过服务配置设置 `OFSF_OPERATOR_DATABASE_URL`，在第一次启动 Manager 之前运行下列命令，目标库须为空或与此次源账号完全一致。Windows 的 `OFSF_PG_BIN` 指向含 libpq.dll 的 PostgreSQL 客户端目录。

```powershell
$env:OFSF_PG_BIN = 'C:\Program Files\PostgreSQL\17\bin'
& "$old\runtime-win64\python.exe" -B "$kit\import_operator_accounts.py" --source 'D:\Restore\state\.realm.operators.sqlite3'
if ($LASTEXITCODE -ne 0) { throw "管理员迁移失败" }
```

转换在同一事务保存用户名、角色、权限、权限版本及原口令的盐和验证器。返回 `imported` 或 `already_imported` 后，使用同一管理库启动 Rust，并用原口令重新登录；旧会话仅在旧服有效。目标已有不同权限或口令时，转换器会中止。运行后使用一个普通管理员验证其可见操作，再使用核心管理员验证管理权限。

## 客户端资源镜像

保留迁移包内的 `retail-compiler` 子目录。编译器使用随包的活动日历、抽卡与资源表生成模板，`--legacy` 指向原服安装目录。r13.33 运维可以直接使用该版自带的 Python。

如需本服提供原版客户端资源，将同版合法客户端目录作为输入，离线生成 UnityFS 模板。每个客户端安装版本单独准备一套。Rust 主服会根据运营设置计算活动、祝福和通行证商店的开放时间，支持运行中修改和未来日期。

```powershell
& "$old\runtime-win64\python.exe" -B "$kit\prepare_retail_overlays.py" --legacy $old --client 'D:\RetailClient' --output 'D:\RetailTemplates'
$env:OF_CLIENT_ROOT = 'D:\RetailClient'
$env:OF_CLIENT_OVERLAYS = 'D:\RetailTemplates'
```

需要固定国服历史版本时，可通过可重复的 `--delta RELEASE=ZIP` 传入原版版本差分，包含 11 月 7 日的基础差分。未更改的美术资源从指定的客户端安装目录提供。

## 切流和回退

正式切换时先停止旧区写入并制作最终冷备份。对最终备份重复同一流程，核对通过后切换玩家入口，避免旧、新区服同时接收同一批账号写入。新服尚未接受玩家写入时，可以关闭候选服，将入口切回冻结的旧区。新服接受过玩家写入后，保留原生数据库和独立备份，通过新原生实例恢复同一 PostgreSQL 快照或使用已配置的数据库时间点恢复。切回旧 SQLite 快照会回到切换前的进度；目前没有将原生服新增全部数据反向合并回 SQLite 的工具。

原版允许公开 UID 与原生协议角色 ID 分别取值。导入后可让这类角色和同服角色各自登录，核对角色名片、消息发件人、好友及家园归属。已在隔离数据库验证双标识、多人账户与早期低编号角色。旧插件私有表、未登记资源和独立管理员系统需要逐项验收。备份可以含原服运营媒体、密码验证器与本地角色证明，数据读取与工具运行应限于可信工作机。
