# OF_SF · OverField 服务端

`rust_rebuild` 分支的主服位于 [OF_SF_Rebuild](OF_SF_Rebuild/README.md)。Rust 与 Tokio 处理账号、游戏会话、场景同步和管理请求，PostgreSQL 保存角色与运营数据。内容分发、Mod 联机和线路管理可分别启用。

**[架构与协议](docs/architecture.md) · [开服](OF_SF_Rebuild/RUST_SERVER.md) · [运维与恢复](OF_SF_Rebuild/OPERATIONS.md) · [回归与实测](OF_SF_Rebuild/REVIEW.md) · [旧版迁移](OF_SF_Rebuild/tools/MIGRATION.md)**

## 玩家接入

从 [Launcher 发行页](https://github.com/YCLiuge/OF_SF_Launcher/releases) 获取适用版本，按服主提供的线路登录并选择角色。原版游戏可经本机兼容桥接入。支持原生协议的客户端可持游戏票直接连接玩家 TLS 入口。进入游戏无需提交 Mod 清单。

如果能登录却看不见其他玩家，先核对场景、物理频道和入场通知。若只有表情或协作功能异常，再检查受管角色绑定。[故障分流](OF_SF_Rebuild/OPERATIONS.md) · [场景加载与补发](OF_SF_Rebuild/ARCHITECTURE.md)

PC 0.7.19 和安卓 0.2.5 登录后跟随服主设置显示广场装饰。服主可在[广场布景](OF_SF_Rebuild/crates/game-server/MANAGEMENT.md#广场布景)切换万圣节，家园和海上舞台独立生效。[客户端协议核对与实测](OF_SF_Rebuild/crates/game-server/GAME_RUNTIME_REVIEW.md)

## 自建 Rust 区服

已有 Windows x64 原生发行包时，从[新开区服](OF_SF_Rebuild/RUST_SERVER.md#新开区服)开始。准备独立的 PostgreSQL 数据库和配套资源，通过环境提供 `OFSF_DATABASE_URL`，用 `--resources` 指定资源根目录。先验证本机健康检查、登录、入场及重连，再配置玩家 TLS。管理员使用独立入口。

| 任务 | 说明与验证入口 |
| --- | --- |
| 开启公网接入 | [内置 TLS 与独立网关](OF_SF_Rebuild/crates/gateway/README.md) · [账号与游戏协议](docs/architecture.md) |
| 管理区服和玩家线路 | [Manager 权限](OF_SF_Rebuild/crates/game-server/MANAGEMENT.md) · [Windows 管理器](OF_SF_Rebuild/desktop/manager/README.md) · [可选 Sakura 服务](OF_SF_Rebuild/crates/sakura-agent/README.md) |
| 更新游戏和受管模块 | [安卓与 PC 下载](OF_SF_Rebuild/GAME_DELIVERY.md) · [Mod 实时与内容服务](OF_SF_Rebuild/crates/mod-service/README.md) · [签名与发布](OF_SF_Rebuild/crates/mod-service/PUBLISHING.md) |
| 排查玩法与存档 | [经济与奖励](OF_SF_Rebuild/crates/game-server/ECONOMY.md) · [存档导入与迁移](OF_SF_Rebuild/tools/MIGRATION.md) · [停服、备份与恢复](OF_SF_Rebuild/OPERATIONS.md) |

## 从源码验证

在仓库根目录执行下列命令。需要 Rust 工具链和锁文件对应的依赖。已有完整缓存时可为 Cargo 命令加 `--offline`。

```powershell
cd OF_SF_Rebuild
cargo test --locked -p of-game-server -p of-mod-service
cargo test --locked -p of-line-control -p of-sakura-agent
```

以上命令覆盖相应包的 Rust 测试。要验证客户端行为、跨进程联机或数据库恢复，请按[回归选项](OF_SF_Rebuild/tests/NATIVE_SUITE.md)另备隔离库、授权资源和测试客户端。发布前核对[构建与打包](OF_SF_Rebuild/PACKAGING.md)、[协议与广播回归](OF_SF_Rebuild/crates/game-server/GAME_RUNTIME_REVIEW.md)、[长测与撤压](OF_SF_Rebuild/crates/game-server/ENDURANCE_RECOVERY.md)和[验收清单](OF_SF_Rebuild/HANDOFF.md)。

## 原版 Python 服务端

旧版实现位于 [`OverField-Server/`](OverField-Server/)，可用于运行原版区服、协议对照和存档迁移。原版 SQLite 存档可生成 PostgreSQL 只读报表。[原版部署](OverField-Server/部署说明.md) · [原版运维与报表](OverField-Server/docs/运维与管理接口.md)

<details>
<summary>旧版发行包命令与文档</summary>

在解压后的 `OverField-Server` 目录执行以下命令。源码运行前按部署说明补齐依赖和资源。

| 操作 | Windows PowerShell | Linux x86-64 |
| --- | --- | --- |
| 启动区服 | `.\Start-Server.cmd start` | `./start.sh start` |
| 健康检查 | `.\Start-Server.cmd health` | `./start.sh health` |
| 正常停服 | `.\Start-Server.cmd stop` | `./start.sh stop` |
| 停服备份 | `.\Start-Server.cmd backup realm.zip` | `./start.sh backup realm.zip` |
| 空库恢复 | `.\Start-Server.cmd restore realm.zip` | `./start.sh restore realm.zip` |
| 全量自检 | `.\Start-Server.cmd test` | `./start.sh test` |

- [公网接入与账号](OverField-Server/docs/公网接入与账号.md) · [个人存档导入](OverField-Server/docs/存档导入.md)
- [玩法与协议](OverField-Server/docs/玩法与协议状态.md) · [原版客户端与 Mod 扩展](OverField-Server/docs/客户端与扩展协议.md) · [OF_Contracts](https://github.com/YCLiuge/OF_Contracts)
- [旧版架构、性能与多节点](OverField-Server/docs/架构与性能.md) · [源码依赖恢复与打包](tools/BUILD.md)

</details>

## 许可与声明

- 协议定义与部分上游处理器源自 [byzp/of-ps](https://github.com/byzp/of-ps)，相关部分遵循 [AGPL-3.0](OverField-Server/LICENSE-of-ps.txt)。仓库其余代码遵循 [GPL-3.0](LICENSE)。
- 本项目仅供技术学习与交流，使用者须自行承担一切后果。游戏素材与商标权利归原权利人所有，如有侵权请通过 [Issues](https://github.com/YCLiuge/OF_SF/issues) 联系删除。
