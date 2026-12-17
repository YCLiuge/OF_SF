# 区服架构与通信协议

[仓库首页](../README.md) · [源码导航](../OF_SF_Rebuild/README.md) · [开服](../OF_SF_Rebuild/RUST_SERVER.md) · [回归索引](../OF_SF_Rebuild/tests/NATIVE_SUITE.md)

图中箭头表示连接或数据的去向，虚线表示按需启用的路径。主服负责游戏状态，内容服务提供下载，实时服务承担受管模块联机。管理端有独立监听。各区服可自行选择入口与可选组件。

## 1　玩家如何进入区服

```mermaid
flowchart TB
    subgraph Client["玩家端"]
        Launcher["Launcher"]
        Stock["原版游戏"]
        Bridge["本机兼容桥"]
        Native["支持原生协议的客户端"]
        Host["受管 Mod 宿主"]
        Stock -->|"本机 HTTP 与游戏帧"| Bridge
    end
    subgraph Edge["玩家接入层"]
        Tunnel["可选 TCP 隧道"]
        TLS["玩家 TLS 入口"]
        Tunnel -.->|"透传 TLS 字节"| TLS
    end
    subgraph Core["Rust 主服"]
        Account["账号、目录与游戏票"]
        Game["游戏会话与场景"]
    end
    subgraph Optional["独立配套服务"]
        Content["只读内容服务"]
        Relay["Mod 实时服务"]
    end
    Launcher -->|"ACCOUNT 登录与取票"| TLS
    Launcher -.->|"启动并交接区服信息"| Bridge
    Bridge -->|"ACCOUNT 或 GAME"| TLS
    Native -->|"GAME 持票连接"| TLS
    Native -.->|"经隧道接入时"| Tunnel
    Launcher -.->|"HTTPS 清单与对象"| TLS
    Host -.->|"WSS 角色绑定"| TLS
    TLS -->|"账号 HTTP"| Account
    TLS -->|"原生游戏帧"| Game
    TLS -.->|"回环 HTTP"| Content
    TLS -.->|"回环 WebSocket"| Relay
    Relay -.->|"本机命名管道"| Game
```

玩家可以直连 TLS 入口，也可让图中的玩家连接先经过 TCP 隧道。TLS 由主服内置网关或独立兼容网关终结。独立的 `rebuild-mod-ingress` 只提供回环转发。配置、超时和入口排查见[玩家网关](../OF_SF_Rebuild/crates/gateway/README.md)。

| 玩家请求 | 入口如何区分 | 首先验证 |
| --- | --- | --- |
| 账号与发现 | TLS 首行 `OF-SF/1 ACCOUNT`，后接 HTTP/JSON | `/local/v1/region`、账号登录、角色选择与取票 |
| 原生游戏 | TLS 首行 `OF-SF/1 GAME`，后接长连接游戏帧 | 首包 `1001` 验票、角色登录与 `1016` 场景初始化 |
| 下载 | 同源 HTTPS 的清单和对象路径 | 清单签名、对象摘要、断点读取与[下载限速](../OF_SF_Rebuild/GAME_DELIVERY.md) |
| 受管联机 | WSS `/mod/v1/session`，子协议 `ofsf.mod.player.v1` | 升级、角色绑定、频道或房间成员和退出清理 |

账号、游戏、下载和实时会话各自建连。即使它们共用玩家域名与端口，下载成功也不能证明游戏票可用或实时会话已绑定。[接入分流源码](../OF_SF_Rebuild/crates/gateway/src/lib.rs) · [受管联机协议](../OF_SF_Rebuild/MODS.md)

## 2　一次游戏请求如何影响其他玩家

```mermaid
flowchart TB
    Input["客户端请求"] -->|"PacketHead 与 Protobuf 正文"| Net["验票、解帧与会话排序"]
    Net -->|"消息号与角色状态"| Dispatch["领域分派"]
    Dispatch -->|"玩法校验"| Logic["角色、背包、任务与家园"]
    Logic -->|"需要持久化的事务"| PG[("PostgreSQL 游戏库")]
    Logic -->|"请求结果"| Reply["原会话应答"]
    Dispatch -->|"入场、移动或动作"| Scene["场景与物理频道"]
    Scene -->|"筛选同场收件人"| Fanout["按连接分发通知"]
    Scene -->|"加载补发"| Loading["仅当前加载者"]
    Fanout -->|"独立发送队列"| Peers["符合条件的客户端"]
    Scene -.->|"WORLD/1 与双向 TLS"| Peer["其他已配置区服的公共场景"]
```

- **从请求到应答**　[原生帧](../OF_SF_Rebuild/crates/game-server/src/wire.rs)使用 2 字节大端包头长度，随后是 Protobuf `PacketHead` 与正文。`msg_id` 选消息类型，`packet_id` 关联应答。先查[请求与应答表](../OF_SF_Rebuild/crates/game-server/src/message_ids.rs)，再看[实际分派](../OF_SF_Rebuild/crates/game-server/src/runtime/dispatch.rs)。移动 `1203` 以 `1206` 通知确认。
- **进场后看不见人**　比较两端的场景与物理频道，再检查 `1016` 和 `1208`。Android 或平台信息为空的会话可能在加载时错过静止成员。[加载补发](../OF_SF_Rebuild/crates/game-server/src/scene/loading.rs)只向加载者重投当前可见成员。客户端还需核对实际创建的角色实体。
- **同场延迟升高**　检查[收件人筛选](../OF_SF_Rebuild/crates/game-server/src/scene/fanout.rs)、[发送字节预算](../OF_SF_Rebuild/crates/game-server/src/network/budget.rs)和[运行指标](../OF_SF_Rebuild/crates/game-server/src/telemetry.rs)。同时统计每房人数、计划发送排队、已确认响应和未完成请求。用异房对照区分局部广播和全服瓶颈。
- **跨服与自定义消息**　可选 [WORLD/1](../OF_SF_Rebuild/crates/world/src/transport.rs) 交换公共场景信息，采用双向 TLS 和[四字节大端长度的 JSON 帧](../OF_SF_Rebuild/crates/world/src/frame.rs)。另一路 [OFSF_MODS](../OF_SF_Rebuild/crates/game-server/src/mods.rs) 将登记的自定义游戏消息转给回环 TCP 处理器。

游戏库由[区服持有连接](../OF_SF_Rebuild/crates/game-server/src/realm_lease.rs)协调。角色资产、奖励和进度要核对事务提交及重新登录后的结果。[运行边界与状态](../OF_SF_Rebuild/ARCHITECTURE.md) · [玩法与经济](../OF_SF_Rebuild/crates/game-server/ECONOMY.md)

## 3　管理端如何控制线路和发布内容

```mermaid
flowchart TB
    UI["Windows Manager 或浏览器"] -->|"独立管理 HTTPS 或本机 HTTP"| Admin["主服管理监听"]
    Admin -->|"身份、授权与审计"| Auth[("管理数据")]
    Admin -->|"授权发布与签名"| Store[("受管清单、指针与对象")]
    Store -->|"只读加载"| Content["内容服务"]
    Admin -->|"游戏下载配额"| Delivery["交付控制目录"]
    Delivery -->|"读取带宽与并发设置"| Content
    Admin -.->|"写入单槽命令"| Inbox["线路控制目录"]
    Inbox -.->|"读取命令"| Agent["独立 Windows 服务 OFSFSakura"]
    Agent -.->|"采样与回执"| Snapshot["本机状态快照"]
    Snapshot -.->|"按权限读取"| Admin
    Agent -.->|"HTTPS v4"| Provider["线路服务商"]
```

[管理监听](../OF_SF_Rebuild/crates/game-server/src/management/listener.rs)有独立调度和数据库连接预算。管理员身份库可单独配置。玩家登录、游戏票和受管角色绑定均不授予管理权限。

- [受管发布](../OF_SF_Rebuild/crates/mod-service/PUBLISHING.md)先校验对象与基础版本，由管理端签发并切换活动清单。玩家侧验证签名和对象摘要。游戏分发与受管 Mod 的控制范围分开。
- [Sakura 线路服务](../OF_SF_Rebuild/crates/sakura-agent/README.md)只处理已配置线路。root 直接授予查看和管理权限，编辑同时需要两项。命令入队后按请求号核对回执。维护标记仅在本机保存。该服务不承载玩家流量。

## 如何验证每条链路

| 想验证的行为 | 隔离验证入口 | 还需要核实 |
| --- | --- | --- |
| 原生进场、换频和断线恢复 | [可见性](../OF_SF_Rebuild/tests/rust_scene_visibility.py) · [领域回归](../OF_SF_Rebuild/tests/rust_game_regression.py) | 静止玩家、进场顺序与双端实体 |
| 广播和慢接收者 | [协议与广播](../OF_SF_Rebuild/crates/game-server/GAME_RUNTIME_REVIEW.md) · [长测与撤压](../OF_SF_Rebuild/crates/game-server/ENDURANCE_RECOVERY.md) | 负载持续时间、失败分母和撤压后恢复 |
| Mod 绑定与投递范围 | [桥接](../OF_SF_Rebuild/tests/rust_mod_bridge.py) · [表情中继](../OF_SF_Rebuild/tests/rust_mod_relay.py) | 异房不误收、实际昵称与气泡 |
| 管理权限与线路隔离 | [委派](../OF_SF_Rebuild/tests/rust_manager_delegation.py) · [模拟快照和回执](../OF_SF_Rebuild/tests/rust_manager_sakura.py) | 独立身份、权限收回与最新状态 |

[工具与输入要求](../OF_SF_Rebuild/tests/NATIVE_SUITE.md) · [历史结果及限制](../OF_SF_Rebuild/REVIEW.md) · [部署前验收](../OF_SF_Rebuild/HANDOFF.md)
