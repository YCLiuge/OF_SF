# 区服架构与技术选型

生产服由 **Python 网关终结玩家 TLS**，**Rust 主服处理账号、游戏和管理**，**PostgreSQL 保存角色与运营数据**。

## 生产连接图

从上向下读。四条主线路各自转发 TCP，在区服主机汇入同一个玩家 TLS 网关。虚线表示原生客户端直连分支。

```mermaid
%%{init: {"flowchart":{"curve":"stepBefore"}}}%%
flowchart TB
    subgraph PC["玩家电脑 · Windows"]
        Launcher["OF Launcher · C++"]
        Game["原版游戏 · Unity"]
        Bridge["本机兼容桥 · Python"]
        Native["原生私服客户端"]
    end

    subgraph Edge["公网接入"]
        FRP["Sakura FRP · 玩家线路"]
    end

    subgraph Realm[" "]
        TLS["区服主机 · Python 玩家网关<br/>TLS 在此终结"]
        subgraph Core["同一 Rust 主服进程"]
            Account["账号、目录 · HTTP 18881"]
            Session["会话、场景、玩法 · TCP 11033"]
        end
        PG[("PostgreSQL · 区服数据")]
    end

    Launcher -->|"回环 HTTP / JSON<br/>启动交接"| Bridge
    Game -->|"回环 HTTP · 配置与资源<br/>回环 TCP · 游戏帧"| Bridge
    Launcher -.->|"启动环境<br/>区服地址与游戏票"| Native
    Launcher -->|"TLS + ACCOUNT<br/>发现、登录"| FRP
    Bridge -->|"TLS + ACCOUNT<br/>取票、续接"| FRP
    Bridge -->|"TLS + GAME<br/>游戏长连接"| FRP
    Native -.->|"TLS + GAME<br/>持票直连"| FRP
    FRP -->|"TCP 隧道<br/>透传 TLS 字节"| TLS
    TLS -->|"回环 HTTP<br/>账号与公开目录"| Account
    TLS -->|"回环 TCP<br/>PacketHead + 正文"| Session
    Account -->|"PostgreSQL 协议"| PG
    Session -->|"PostgreSQL 协议"| PG
```

账号、游戏和 Mod 使用所选线路的同一主机与端口，各自建立连接。TLS 终结后，玩家网关按 `OF-SF/1 ACCOUNT`、`OF-SF/1 GAME` 或普通 HTTP 首行分流。普通 HTTPS 按路径提供公开目录、Mod 内容或 WebSocket 升级。

### 协议和故障定位

| 哪一段 | 连接约定 | 首先核对 |
|---|---|---|
| ACCOUNT | 每条 TLS 连接处理一次 HTTP/JSON 请求。启动器负责登录，本机桥按需取游戏票或续接票。 | TLS 握手、`/local/v1/region`、登录与取票响应 |
| GAME | 帧由 2 字节大端包头长度、Protobuf `PacketHead` 和正文组成。主服在首包 `1001` 消费一次性游戏票。 | 验票、角色登录、场景初始化、游戏心跳 |
| 原版资源 | Unity 通过本机桥的 `dispatch` 和 `Resources` 获取配置与资源。 | 本机配置命中、游戏安装目录与缓存 |

C++ Launcher 的 Stock 模式和旧版 WPF r36 都支持原版客户端接入。兼容桥按已知类型重编码游戏数据，新增消息 ID 和字段需要核对桥的支持。断线续接仍用当前线路，生产发现当前未下发自动备用线路。

## Mod 与管理

```mermaid
%%{init: {"flowchart":{"curve":"stepBefore"}}}%%
flowchart TB
    Launcher["Launcher · C++"] -->|"同源 HTTPS<br/>签名清单与资源"| Edge["Sakura FRP → Python 玩家网关"]
    Host["游戏内 Mod 宿主"] -->|"同源 WSS<br/>/mod/v1/session"| Edge
    Edge -->|"回环 HTTP / WebSocket<br/>按 Mod 路径转发"| Ingress["Rust Mod 接入代理"]
    subgraph Mod["Rust Mod 服务"]
        Content["资源服务"]
        Realtime["实时会话"]
    end
    Ingress -->|"回环 HTTP"| Content
    Ingress -->|"回环 WebSocket"| Realtime
    Realtime -->|"Windows 命名管道<br/>角色绑定、发言与回执"| Game["Rust 游戏运行时"]

    Manager["管理器 / 浏览器"] -->|"独立 HTTPS 入口<br/>或本机 HTTP"| Admin["Rust 管理监听"]
    Admin -->|"PostgreSQL 协议<br/>独立管理连接池"| PG[("区服数据库")]
```

玩家授权后，Launcher 通过 ACCOUNT 向主服换取短期角色票，Mod 宿主用该票绑定 WSS 会话。管理器使用独立的管理员身份，操作员数据库可单独配置。 [Mod 服务][managed] · [管理权限][manager]

## 为什么这样选

| 选择 | 解决的问题 | 实现入口 |
|---|---|---|
| Rust + Tokio 主服 | 一个进程持有会话和领域状态。连接任务、会话顺序与数据库连接池分别管理。 | [主服入口和网络][server] |
| PostgreSQL + SQLx | 资产、奖励和进度按事务落库。主服通过数据库锁协调同一区服的运行实例。 | [数据库所有权][db] |
| PacketHead + Protobuf / Prost | 复用原版游戏协议，按消息号和领域定位处理器。 | [原生帧][wire] |
| C++20 + Windows 系统 API | 启动器负责安装发现、证书验证、游戏进程和本地开服，原版接入交给本机桥。 | [Launcher 说明][launcher] |
| 兼容玩家入口 | 生产用 Python 终结玩家 TLS。自建可使用主服内嵌 Rust TLS 或独立 Rust 网关。 | [网关说明][gateway] |

## 可选扩展

| 谁连接谁 | 协议与用途 |
|---|---|
| Rust 主服 → 注册的本机 Mod 处理器 | `OFSF_MODS` 回环 TCP，用二进制包头与正文交换扩展游戏消息。 |
| Rust 区服 ↔ 支持联服协议的区服 | `OF-SF/WORLD/1` 经 mTLS 连接。用 4 字节大端长度加 JSON 交换公共场景成员、位置和朝向。 |

[本机 Mod 接口][mods] · [WORLD/1 传输][world] · [主服构建与运行][runtime]

[server]: https://github.com/YCLiuge/OF_SF/tree/rust_rebuild/OF_SF_Rebuild/crates/game-server/src
[db]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/crates/game-server/src/realm_lease.rs
[wire]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/crates/game-server/src/wire.rs
[launcher]: https://github.com/YCLiuge/OF_SF_Launcher/tree/Cpp_Rebuild
[gateway]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/crates/gateway/README.md
[managed]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/crates/mod-service/README.md
[manager]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/crates/game-server/MANAGEMENT.md
[mods]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/MODS.md
[world]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/crates/world/src/transport.rs
[runtime]: https://github.com/YCLiuge/OF_SF/blob/rust_rebuild/OF_SF_Rebuild/RUST_SERVER.md
