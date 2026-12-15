# OF_SF · OverField 服务端

`rust_rebuild` 分支提供 Rust 主服，以 Tokio 处理账号、游戏会话和房间通信，以 PostgreSQL 保存角色、资产和运营数据。仓库也保留原版 Python 服务端、协议资料和迁移工具。

- **玩家接入** · 使用 Launcher 选择区服线路、登录和进游戏。[生产接入](#生产接入)
- **服主自建** · 准备 PostgreSQL 和游戏资源，按需配置公网接入。[自建 Rust 区服](#自建-rust-区服)
- **源码开发** · 查看模块边界、构建命令和协议回归入口。[架构总览](docs/architecture.md) · [Rust 源码入口](OF_SF_Rebuild/README.md)
- **旧版运维** · 运行 Python 服、迁移旧档或对照协议。[原版 Python 服务端](#原版-python-服务端)

## 生产接入

下载 Launcher，选用服主公布的区服地址。原版客户端由 Launcher 启动本机兼容桥处理派发和游戏接入。支持 OF-SF 原生协议的客户端可持有效游戏票据直连公网 GAME 入口。[Launcher 发行页](https://github.com/YCLiuge/OF_SF_Launcher/releases)

生产玩家经 Sakura FRP 和 Python TLS 网关接入 Rust 主服。账号、游戏、受管 Mod 和独立管理入口见对应图。 [架构与链路](docs/architecture.md) · [Mod 服务](OF_SF_Rebuild/crates/mod-service/README.md) · [管理端](OF_SF_Rebuild/crates/game-server/MANAGEMENT.md)

## 自建 Rust 区服

为区服准备独立的 PostgreSQL 数据库，将连接串通过 `OFSF_DATABASE_URL` 提供给主服，并用 `--resources` 指定服务端玩法配置目录。开启公网入口时，可使用主服内嵌 Rust TLS（`--tls-listen`、`--cert`、`--key`）或独立 Rust 网关，账号与游戏后端继续绑定回环地址。[主服启动与健康检查](OF_SF_Rebuild/RUST_SERVER.md#新开区服) · [可选 Rust 网关](OF_SF_Rebuild/crates/gateway/README.md)

- **迁移与备份** · [旧区服冷备导入](OF_SF_Rebuild/tools/MIGRATION.md) · [PostgreSQL 备份和恢复](OF_SF_Rebuild/RUST_SERVER.md#存档扩展与兼容性)
- **玩法排查** · [祈愿石、星云树、图鉴、好友和副本掉落](OF_SF_Rebuild/crates/game-server/ECONOMY.md#从症状定位代码) · [房间与广播](OF_SF_Rebuild/ARCHITECTURE.md#房间的生命周期)
- **管理与排查** · [Windows 管理客户端与网页](OF_SF_Rebuild/crates/game-server/MANAGEMENT.md) · [安卓与 PC 下载限速](OF_SF_Rebuild/GAME_DELIVERY.md) · [运维定位](OF_SF_Rebuild/OPERATIONS.md)
- **Mod 与内容发布** · [扩展消息接口](OF_SF_Rebuild/MODS.md) · [受管 Mod 签名发布](OF_SF_Rebuild/crates/mod-service/PUBLISHING.md) · [Windows 部署与回退](OF_SF_Rebuild/tools/windows/MOD-SERVICES.md)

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
