# OverField Rust 主服

`of-game-server` 处理账号、游戏协议、房间广播和管理 API。Tokio 调度连接，PostgreSQL 持久化角色和运营数据。生产由 Python 网关终结玩家 TLS。独立部署可启用主服内嵌 Rust TLS 或独立 Rust 网关。[生产接入](../README.md#生产接入) · [架构总览](../docs/architecture.md)

## 构建与验证

在本目录执行。Windows x64 构建需要 Rust stable、MSVC C++ 工具链和 Windows SDK。

```powershell
cargo build --release --locked -p of-game-server
.\target\release\of-game-server.exe --runtime-info
.\target\release\of-game-server.exe --list-routes
```

`--runtime-info` 查看运行时配置，`--list-routes` 列出请求路由。协议回归使用独立 PostgreSQL 数据库，涉及旧版对照和冷备转换时需准备完整原版运行包。默认目录为仓库根目录的 `OverField-Server/`，支持 `--legacy` 的工具也可指定其他路径。[源码架构](ARCHITECTURE.md) · [原生回归清单](tests/NATIVE_SUITE.md) · [角色可见性回归](tests/rust_scene_visibility.py)

同地图同频道的联机回归包括[客户端加载期间的进出通知](tests/rust_scene_launchers.py)和[服装缺件及新旧客户端显示](tests/rust_scene_outfit.py)。测试使用独立的本机 PostgreSQL 和原服资源。前者还需指定两版启动器与各自的客户端资源目录，参数见 `--help`。

本次修复了[时装第六、第七个区域的染色与保存](tests/rust_native_dye.py)、[序章故事五「撤退至安全地点」的触发](tests/rust_native_story.py)和[断线后立即重登](tests/rust_native_tls.py)。[海上舞台布景](tests/rust_plaza_stage.py)按区服活动日历或管理员指定的主题同步，换频道、换地图和重登时沿用同一主题。玩家需使用新版启动器重启游戏才能同步布景。

## 部署与维护

部署时为区服准备 PostgreSQL 数据库，并用 `--resources` 指定服务端玩法配置目录。运行说明提供新服启动、TLS 参数、健康检查、管理和备份流程。Python 用于数据转换、旧服对照和回归测试。[运行说明](RUST_SERVER.md) · [玩法资源与客户端镜像](crates/game-server/RETAIL_RESOURCES.md)

- **存储与迁移** · [PostgreSQL 连接池](RUST_SERVER.md#工作线程与数据库连接) · [堆叠资产库](crates/storage/README.md) · [旧服冷备导入](tools/MIGRATION.md)
- **玩法与广播** · [从玩家反馈查结算代码](crates/game-server/ECONOMY.md#从症状定位代码) · [进房、广播和退局](ARCHITECTURE.md#房间的生命周期)
- **管理与排查** · [管理端](crates/game-server/MANAGEMENT.md) · [Windows 管理客户端](desktop/manager/README.md) · [运维定位](OPERATIONS.md)
- **文件分发** · 在「公告与版本分发 → 下载限速」调整安卓与 PC 的[共用带宽和并发](GAME_DELIVERY.md)。站长可单独授权作者[发布受管 Mod](crates/mod-service/PUBLISHING.md)。
- **兼容运行** · [Python 兼容服打包](PACKAGING.md) · [可选 Rust 网关](crates/gateway/README.md) · [跨节点公共场景](RUST_SERVER.md#跨节点公共场景)

## Mod 接入

受管 Mod 由 Launcher 从所选区服下载并验签，在独立游戏目录载入宿主。玩家通过 Alt+9 面板主动绑定后，主服按当前角色和在线会话签发公聊票。实时服务与只读内容服务各自运行，并提供旧 Mod 频道和文件协议的兼容入口。[服务与协议](crates/mod-service/README.md) · [签名发布](crates/mod-service/PUBLISHING.md) · [Windows 部署与回退](tools/windows/MOD-SERVICES.md)

自定义客户端按账号或角色票据登录。开发者可为自定义游戏消息注册独立的本机扩展服务。对接时按实际客户端验证票据、扩展消息和重连。[扩展协议与 Python 插件](MODS.md)
