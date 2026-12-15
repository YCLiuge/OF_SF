# 游戏文件分发

Rust 内容服务 `OFSFModContent` 按签名清单分发文件。主服通过 Manager 调整下载策略，文件传输由内容服务独立完成。

| 请求 | 路径 | 响应 |
|---|---|---|
| 安卓检查更新 | `/mod/v1/realms/ofsf/channels/android/current` | 启动器、本体、登录组件、资源包 |
| Windows 检查更新 | `/mod/v1/realms/ofsf/channels/windows-taptap/current` | 文件索引和数据包 |
| 下载分片 | `/mod/v1/objects/<sha256>` | GET + Range，单次最多 8 MiB。HEAD 可查长度 |

两个渠道复用玩家 HTTPS 入口。超出并发上限返回 429，范围错误返回 416。受管 Mod 单独计速。

## 在 Manager 调速

打开 **公告与版本分发 → 下载限速**，填写总下载上限和并发下载数，点「应用设置」。普通管理员需有「设置游戏下载限速和并发」权限。

- 安卓安装包、PC 修复包与增量更新共享 **64 MiB/s、8 个并发下载**。64 MiB/s 约占 537 Mbps 上行，单人速度还受线路和同时下载人数影响。
- 总上限可设 0.25 到 1024 MiB/s，步长 0.25。并发可设 1 到 12。调速会影响正在下载的文件，降低并发时已开始的分片会传完。
- 等页面显示「已生效」后，核对生效上限、实际发送速度和下载占用。若另一位管理员先保存，点「重读设置」再修改。

## 目录

在内容服务的 `--release-root` 放置 `delivery.json`。省略它即可沿用原有 Mod 服务。

| 字段 | 用途 |
|---|---|
| `store` | 独立的绝对目录，服务身份只需读取权限 |
| `public_key` | RSA 公钥，PKCS#1 DER 转 Base64。安卓依据 APK 签名证书验签，PC 内置相同公钥的 SPKI |
| `parallel` | 启动时的并发上限，生产为 8 |
| `bytes_per_second` | 启动时的合计字节数上限，生产为 67108864 |
| `control` | 可选的控制目录绝对路径。启用 Manager 调速时，主服的 `OFSF_DELIVERY_CONTROL` 指向同一目录 |

`store/objects/` 下以小写 SHA-256 命名文件。清单放在 `store/android.json` 和 `store/windows-taptap.json`。签名私钥保留在构建端。

控制目录对两个服务可读。仅主服写 `policy/limits.json`，仅内容服务写 `runtime/status.json`。首次部署的策略示例为 `{"revision":1,"bytes_per_second":67108864,"parallel":8}`。内容服务每秒检查一次策略，读取失败时保留当前限速。状态超过 15 秒未更新时，管理页会提示尚未确认。

## 发布顺序

1. 用安卓工程的 `tools/build_delivery.py` 从兼容的完整 APKS 拆出本体和资源。PC 工程的 `tools/build_game_delivery.py` 按渠道、已核验的运行文件和游戏资源清单生成 `pc.index` 与 `pc.pack`。换版时先更新构建号、受信任摘要和覆盖测试。
2. 安卓构建目录需有 `routes.txt` 和 `launcher-update/ofsflauncher-r<revision>.apk`。用 `tools/package_bootstrap.py` 构建小启动器并签发清单。指定 `--pc` 才会同时生成 PC 清单。每次发布递增 `--sequence`，更新小启动器时同步递增 APK 的 versionCode。
3. 将对象传到暂存目录，在服务器核对长度和完整 SHA-256。校验通过后，先将对象原子移入对象库，最后原子替换对应清单。发布者负责全文件校验，避免服务每次启动重读几十 GB。
4. 等待至多一个 15 秒轮询周期。核对公开清单、对象首尾和跨 4 GiB 分片，再检查原 Mod 清单和区服查询。无需重启游戏。清单错误时，运行中的服务继续使用上一份有效清单。
5. 服务进程为跨版本下载保留上一代引用。回滚时用更大序号重新签发已验证的旧内容。安卓应用回退需遵守系统版本规则。

## 验收入口

- `tests/rust_manager_delivery.py` 验证管理权限、并发编辑、双端共享带宽、热调速及重启后的策略恢复。
- `tools/test_game_delivery.py` 用两个真实清单、六个本地对象验证服务端范围、限速、并发和错误清单处理。
- 安卓工程的 `tools/test_delivery.py` 核对 APKS、ZIP、短读重试与断点恢复。
- Windows 工程的 `tools/test_game_delivery.py` 使用测试构建，在隔离目录验证损坏、占用、回退、硬链接及渠道保护。
