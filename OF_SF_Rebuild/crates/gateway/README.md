# 玩家 TLS 网关

`rebuild-gateway` 接受现有启动器的 `OF-SF/1 GAME`、`OF-SF/1 ACCOUNT` 和公开目录 HTTPS 请求。游戏连接由 Tokio 双向转发。区服根据签发的私有票据确定玩家身份。首个验票包支持最长 2 MiB 的未压缩 Protobuf 消息，保留包号、语言和未知扩展字段；旧 SDK 身份、设备标识和第二套凭据在入口剥离。其余游戏字节原样转发，客户端可使用自定义 build、资源版本和模组。网关对握手分配的内存设置 64 MiB 总预算，每条连接有独立的握手和空闲期限。

账号请求按允许的路由重建，按 TCP 对端限流并对请求体与来源签名。密钥在启动时从运行区服的 `identity.sqlite3` 只读加载一次。游戏转发不查询该文件。将后端的游戏和 HTTP 服务绑定在本机回环地址，用户入口使用颁发给实际域名的 TLS 证书。现有只支持 Windows 本地受管 FRP 进程身份文件的明文接入方式仍由旧版网关提供。

新版区服默认允许玩家经公网 TLS 自行注册。客户端从 `/local/v1/accounts/challenge` 获取图形挑战，向 `/local/v1/accounts/register` 提交账号、密码及答案，再登录并领取游戏票据。注册和登录请求可附带自定义客户端元数据。限流、密码校验和票据归属检查沿用原账号服务。将区服环境变量 `OF_ACCOUNT_REGISTRATION` 设为 `closed` 即可关闭新注册；若未单独设定玩家账号策略，区服也会尊重已有的 `OF_REGISTRATION` 配置。

在重构仓库根目录构建后，可连接到已经启动的兼容区服。

```powershell
cargo build --release -p rebuild-gateway
.\target\release\rebuild-gateway.exe --listen 0.0.0.0:18443 --game 127.0.0.1:11033 --http 127.0.0.1:18881 --state D:\realm-data --cert D:\certs\public.pem --key D:\certs\private.pem
```

## 选配 Mod 公网入口

在运行玩家 TLS 监听的进程设置以下变量。地址为 `of-mod-service` 两个独立的本机入口，内容进程对应 `--http-listen`，实时进程对应 `--ws-listen`。`of-game-server.exe --tls-listen` 和独立 `rebuild-gateway.exe` 使用相同配置。省略变量或设为空时关闭对应路由。

| 进程环境变量 | 示例 | 玩家入口 |
|---|---|---|
| `OFSF_MOD_PUBLIC_CONTENT_TARGET` | `127.0.0.1:19001` | `GET` / `HEAD /mod/v1/realms/{realm}/channels/{channel}/current`，`GET` / `HEAD /mod/v1/objects/{sha256}` |
| `OFSF_MOD_PUBLIC_REALTIME_TARGET` | `127.0.0.1:19002` | `wss://<玩家入口>/mod/v1/session`，子协议 `ofsf.mod.player.v1` |

网关按固定路由重建内部请求。内容保留 Range 和缓存条件字段，实时入口保留协议握手字段。请求的 Cookie、Authorization、转发地址和 WebSocket 扩展字段在入口丢弃，WebSocket 另拒绝浏览器 Origin。托管实时连接在 TLS 升级后的首个二进制消息提交角色票据。

内容最多 32 条并发，实时最多 64 条并发，达到各自上限时返回 HTTP 429。两类流量在 TLS 握手分类后释放公共准入位，各自管理连接和时限。内容连接空闲上限 45 秒，单次传送最多 10 分钟，实时连接双向空闲上限 90 秒。目标端口必须属于明确配置的回环地址，并与公共 TLS、账号端口和另一 Mod 服务入口分开。配置错误会记录日志并关闭相应 Mod 路由，既有游戏和账号路由继续运行。

```powershell
cargo build -p rebuild-gateway -p of-mod-service
python -B crates/gateway/tests/mod_public_tls.py --gateway target/debug/rebuild-gateway.exe --mod-service target/debug/of-mod-service.exe --openssl C:\Tools\openssl.exe
```

现有入口由 Python `player_gateway.py` 终结 TLS 时，将两个目标变量放入独立的 `rebuild-mod-ingress.exe --listen 127.0.0.1:19003` 进程。用 `compat/mod-ingress/stage_player_gateway.py` 按现有源文件 SHA-256 生成一份补丁副本，再将该副本、`player_gateway_mod.py` 与内容为 `{"port":19003}` 的 `mod-public-ingress.json` 放到对应发行的 Python `app` 目录。也可在 Python 网关进程设置 `OFSF_MOD_PUBLIC_INGRESS=127.0.0.1:19003`。原来的四个玩家入口继续处理 TLS、来源识别、账户和游戏，只有允许的 Mod 路由进入回环代理。禁用时将 `OFSF_MOD_PUBLIC_INGRESS` 设为空，或移除配置文件并重启相应 Python 入口。

```powershell
cargo build --release -p rebuild-gateway --bin rebuild-mod-ingress --no-default-features
```

## 游戏与账号协议回归

网关默认接受 16,384 个连接。真实可用人数还取决于后端的准入、线程模型及业务处理能力。运行原版协议回归需要已补齐依赖及资源的旧服目录和本机 OpenSSL。测试会在临时目录中签发 CA、启动独立的旧区服和新的 Rust 进程，通过客户端原有协议完成登录、续连与进图。

```powershell
..\OverField-Server\runtime-win64\python.exe -B crates/gateway/tests/legacy_tls.py --binary target/release/rebuild-gateway.exe --server ../OverField-Server
```

加上 `--rebuilt` 会将游戏后端切到 `of_rebuild.py --input shared --workers 4`。先构建整个 workspace，让 `OFSF_DATABASE_URL` 指向临时 PostgreSQL 测试库。该模式使用临时存档目录以及独立的 PostgreSQL 区服命名空间。两名玩家全程经 TLS 注册、登录、领票、进图，并发读写同名设置，在断线后用新票据恢复。测试区服为图形挑战使用已知测试答案，保留正常校验流程。客户端发送自定义版本、账号元数据和 4 KiB 未知验票字段；测试同时核对后端收到的扩展数据、两名玩家的 PostgreSQL 记录、SQLite 旧表及显式关闭注册时的 403 响应。

```powershell
cargo build --workspace --release
..\OverField-Server\runtime-win64\python.exe -B crates/gateway/tests/legacy_tls.py --binary target/release/rebuild-gateway.exe --server ../OverField-Server --rebuilt
```

## 传输容量测量

负载程序入场时等待每个测试用票据帧经真实 TLS 网关到达回显后端并收到确认，之后每个会话按相位交错发送固定 16 字节消息。每个响应逐字节校验，所有会话保留至最后一条回显。时间表按给定总发送速率生成；同一连接上一条响应完成后才会发下一条，迟发单独计时。合成后端不运行玩法、广播和存储。热点频道和持久化写入需要独立验收。

```powershell
cargo build --release -p rebuild-gateway --bin rebuild-gateway --example gateway_load
..\OverField-Server\runtime-win64\python.exe -B crates/gateway/tests/load_loopback.py --server ../OverField-Server --binary target/release/rebuild-gateway.exe --driver target/release/examples/gateway_load.exe --clients 10240 --rps 5000 --rounds 20 --source 127.0.0.4 --source-port 32000
```

该命令启动独立负载进程、网关和回显后端，使用一次性测试数据库和测试证书。源端口显式从 32000 分配，避免负载端和网关去争用同一个自动端口池。可依据本机保留端口更换端口起点。程序分批建立会话，内存低于指定余量后停止继续入场并报告实际覆盖的负载。达不到指定会话数或校验失败时返回非零退出码。

分机测量时，将 `gateway_load echo 127.0.0.1:11033` 部署在网关节点，并为隔离测试网关配置测试证书与状态目录；负载机使用 `gateway_load load 网关IP:端口 证书域名 CA文件 本机源IP 起始源端口 会话数 每秒回显数 每人轮数 停止入场文件`。停止入场文件初始应不存在；需要提前停止入场时可创建该文件。

### Windows x64 回环记录

2026-12-07 在同一台 16 GiB Windows 主机上运行三个 release 进程，每进程 4 个 Tokio 工作线程。回显端与负载端使用 8 KiB 套接字收发缓冲，网关使用生产实现。两次均成功建立 10,240 个 TLS 游戏隧道，目标发送速率均为 5,000 条/秒。

| 每连接回显数 | 已完成/计划 | 入场用时 | 实际速率 | 实际 RTT P95 / P99 | 计划 RTT P95 / P99 | 发送迟发 P99 |
|---|---:|---:|---:|---:|---:|---:|
| 8 | 81,920 / 81,920 | 18.216 s | 4,777.2/s | 1,178.306 / 4,151.211 ms | 8,918.688 / 9,235.836 ms | 8,775.298 ms |
| 20 | 204,800 / 204,800 | 17.973 s | 4,998.7/s | 2.055 / 2.462 ms | 14.254 / 15.233 ms | 13.730 ms |

两轮的响应字节均全部核对成功。8 轮样本在数据收齐后触发测试脚本的 10 秒子进程回收超时。将回收宽限期延长至 60 秒后，20 轮样本完整退出，负载窗口为 40.970 秒，负载端创建全部任务耗时 16.8 ms。前一轮同时出现明显的迟发与实发长尾，原因尚未定位。该结果覆盖短时隧道并发容量；玩家实际线路、房间广播、数据库持久化、长时间稳态与跨机 P99 均需独立测试。

最终握手实现复测同样建立了 10,240 条 TLS 隧道，入场 12.408 秒。204,800 次回显全部成功，4,999.2 次/秒，实发 P95/P99 为 1.895/2.554 ms，计划发送 P95/P99 为 14.519/15.488 ms。这一轮后端仍是回显器。
