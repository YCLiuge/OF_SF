# Windows x64 便携服务端

将 ZIP 完整解压到一个新的可写目录，保留其中的 `OF_SF_Rebuild` 与 `OverField-Server` 两棵目录。Windows x64 上可直接使用内置 Python 和已编译的 Rust 程序。默认状态放在解压目录内的 `OF_SF_Rebuild\state\realm`。

## 开服与停服

准备可直连的 PostgreSQL 数据库。首次建表或升级使用该数据库对象的所有者，将连接串作为服务环境变量 `OFSF_DATABASE_URL` 注入。以下命令在解压目录内的 PowerShell 中执行。

```powershell
.\OF-Server.cmd start --storage postgresql --input auto --owner-panel
```

另开同环境的 PowerShell 检查服务、打开本机 Manager、按顺序停服。

```powershell
.\OF-Server.cmd health
.\OverField-Server\OF_SF_Manager.cmd
.\OF-Server.cmd stop
```

可用 `--connections 12000 --workers 16 --archive-connections 32` 设置共享输入的连接上限及工作池。实际可用容量取决于玩法组合和目标延迟。生产部署将运行账号、DSN、TLS 证书和私钥配置在目标机器。需要 TLS 入口时可启动 `OF_SF_Rebuild\target\release\rebuild-gateway.exe`，运行参数见该程序的 `--help`。

## 导出与备份

本地 SQLite 保存角色、经济和其他兼容玩法数据，PG 保存已激活的玩家设置、家园锚点等数据。备份活跃区服需协调停服并保存两边的数据。需得到可兼容读取的 SQLite 存档时，在停服后使用同一 DSN 执行以下命令；成功导出也会解除该存档的 PG 绑定。

```powershell
.\OF-Server.cmd export-archive
```

使用自定义状态目录时，在 `start`、`health`、`stop` 和 `export-archive` 四个命令中均传入相同的 `--state "D:\GameData\realm"`。原服工具用于停服备份时也应显式传入这个目录。独立资产账本需单独备份。

## 构建及核验

发行包根部 `SHA256SUMS` 列出各文件的 SHA-256。整个 ZIP 的摘要另行发布。[运维说明](OF_SF_Rebuild/OPERATIONS.md)

从源码工作区重建时，在 `OF_SF_Rebuild` 打开 PowerShell，使用 Rust stable 和 Python 3.11 以上版本执行以下命令。为每次发行选用新的文件名。打包器按已审核的原服文件路径及摘要取件。

```powershell
cargo build --locked --release --workspace
python tools/package_server.py --output dist/OF_SF_Rebuild-Windows-x64.zip
```
