# OverField Rust 服务端

此分支保留仓库根目录的原版服务端。Rust 主服使用 Tokio 处理玩家接入与房间通信，使用 PostgreSQL 持久化角色和运营数据。旧服资源与迁移输入由服主在本机准备。

开放服接受自定义客户端版本和 Mod。玩家用账号或角色票据登录，无须上报安装包指纹或提交 Mod 清单。原启动器可继续发现区服、取票和重连。跨节点公开场景可与旧版 WORLD/1 节点互通。

## 源码构建

在本目录执行下面的命令。Windows x64 需要 Rust stable、MSVC C++ 工具链及 Windows SDK。

```powershell
cargo build --release --locked -p of-game-server
.\target\release\of-game-server.exe --workers 28 --runtime-info
.\target\release\of-game-server.exe --list-routes
```

部署时准备 PostgreSQL 数据库，并将与原服相匹配的游戏 JSON 资源目录通过 `--resources` 指定给主服。需要对照测试或转换 SQLite 冷备时，将有权使用的原版完整运行包准备在仓库根目录 `OverField-Server/`，也可通过工具的 `--legacy` 参数指定。公开仓库中的原服代码另行提供了运行资源清单。

运行参数、TLS、管理与档案补发见 [运行说明](RUST_SERVER.md)。冷备迁移见 [迁移说明](tools/MIGRATION.md)。代码定位和扩展接口见 [架构](ARCHITECTURE.md)、[运维](OPERATIONS.md) 和 [Mod](MODS.md)。Python 用于数据转换、回归测试和旧服兼容对照。

发布包及其测试证据由每次构建单独生成。部署前应使用目标区服的冷备、网关及所需客户端版本验证。
