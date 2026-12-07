# OF_SF 管理端

独立的 Windows 应用负责选择服务器、建立连接和打开管理窗口。Rust 主服负责身份、业务、审计、工作台目录与界面资源。可以在没有游戏和 Python 的运维电脑上运行客户端。直接打开区服的 `/admin/` 使用相同的权限与工作台。

## 连接与部署

- **本机**。连接服务器配置的回环管理端口。Cookie 按管理端监听端口命名。
- **SSH**。填写 SSH 主机、SSH 端口、SSH 用户和远端回环管理端口。系统 OpenSSH 负责验证主机与认证，客户端建立本地转发。工作台登录使用区服的管理账号和密码。SSH 身份与管理账号分别授权。
- **管理 HTTPS**。管理员可以单独设置 `OFSF_ADMIN_HTTPS_LISTEN`、`OFSF_ADMIN_HTTPS_ORIGIN`、`OFSF_ADMIN_HTTPS_CERT` 和 `OFSF_ADMIN_HTTPS_KEY`。首项是监听地址与端口，第二项是客户端访问的完整 HTTPS 源，后两项指向 PEM 证书链与私钥。桌面端可填写域名或 IP 与端口，证书需覆盖所填名称或 IP。由管理端验证 Host 与写请求的 Origin。HTTPS 会话 Cookie 带有 Secure 属性。部署 SSH 模式只需要既有的 SSH 入口和回环管理口。

## 定位与扩展

| 问题 | 从哪里查 |
| --- | --- |
| 本机、远端或 SSH 连接失败 | [Windows 连接应用](../../desktop/manager/)、[Rust 监听与调度](src/management/listener.rs)、[请求来源匹配](src/management/endpoint.rs) |
| 登录、授权或工作台消失 | [会话端点](src/management/protocol/session.rs)、[运维账号](src/management/identity.rs)、[工作台目录](src/management/panel/workbenches.rs) |
| 读写请求、版本冲突或离线操作 | [操作注册表](content/manager-schemas.json)、[类型化分派](src/management/protocol/dispatch.rs)，再进入对应业务模块 |
| 导航、切页后旧数据回写或未保存表单 | [浏览器应用入口](content/manager/app/main.js)、[页面生命周期](content/manager/app/router.js)、[业务工作台](content/manager/features/) |
| 名录、精确查找、密码、GM 或库存值 | [账号投影](src/management/directory.rs)、[玩家工作台](content/manager/features/players/) |
| 游戏出现延迟 | `realm.telemetry.scene_fanout` 的实际投递量、重复状态数，游戏日志的 `pong_queue` 写队列耗时，再按动作/移动消息号定位 |

新增管理操作时，先在所属 Rust 业务模块实现，再在操作注册表登记输入、读写类型、授权与运行状态。Schema、OpenAPI、权限和运行时分派消费同一项定义。已有工作台可以直接调用新操作。新工作台通过 Rust 目录定义可见条件，在浏览器的 [routes.js](content/manager/app/routes.js) 关联按需加载的视图。构建脚本把资源与内容摘要编进主程序，静态资源发布随主服版本一起切换。

## 管理负载与玩家负载

游戏 Tokio 工作线程由 `--workers` 或 `OFSF_WORKER_THREADS` 设置。管理监听使用独立 Tokio 运行时，`OFSF_ADMIN_WORKER_THREADS` 默认为 1，可配置为 1 至 64。管理客户端共用 16 个并发名额，管理读取和运营写入各有最多两个 PostgreSQL 连接；运维身份库独立管理。停服时已接收的管理请求可以完成提交、审计与响应。游戏线程数、管理线程数和数据库池上限均可在 `realm.telemetry` 中核对。

验收入口包括 [真实 Edge 工作流](../../tests/rust_manager_browser.py)、[管理权限与恢复](../../tests/rust_native_management.py) 和 [数据库连接占满时的游戏读写](../../tests/rust_manager_isolation.py)。最后一项使用独立测试数据库，通过 `rust_native_management.py --isolation` 运行。
