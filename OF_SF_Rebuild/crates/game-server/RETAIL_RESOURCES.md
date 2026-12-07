# 客户端资源镜像与广场日历

`--resources` 或 `OFSF_RESOURCES` 指定主服的玩法数据目录。便携包携带此目录。客户端通过 `/Resources` 请求的是 YooAsset 清单及游戏文件。运营方需要在合法安装的客户端或私服启动器维护的客户端副本中提供这些文件。

## 准备资源

在离线迁移机运行一次模板提取。工具按旧服登记的 SHA-256 校验客户端发行版和原始清单，并验证资源记录。提取完成后复制输出目录至运行 Rust 服务的主机。

```powershell
$env:OF_CLIENT_ROOT = 'D:/TapTap/PC Games/176228'
$env:OF_CLIENT_OVERLAYS = 'D:/GameResources/taptap-edition'
```

模板绑定构建号、安装补丁和私有副本标记。TapTap 的 11 月 7 日、11 月 25 日早版和晚版，哔哩哔哩的国服晚版，以及 Steam 的初版和 11 月补丁遵从各自的旧服资源指纹。切换安装的客户端发行版时应重新提取。

启用 TapTap 跨发行固定版本时，先从合法客户端取得管理员原本使用的差量 ZIP。给提取命令附加 `--delta "2026-11-07-22-39-35=D:/Deltas/nov7.zip"` 和目标发行的 `--delta "发行号=文件"`，再经原管理接口 `resources.import` 导入同一组包。旧协议要求 11 月 7 日基线；Rust 会复用这版已验证的代码资源和所选发行的配置资源。管理台的 `resources.set` 可在线切换已准备的发行。下载地址按 `/Resources/pinned/<发行>/<构建>/<文件>` 区分。

## 在线生成

Rust 主服在接到发现请求时读取运营设置与 UTC+8 活动时间，在阻塞线程池更新原生 UnityFS 数据块、YooAsset 清单、长度、CRC 和内容版本号。发布完成后切换版本指针。已经开始读取的旧清单和数据保留原来的字节。每个发行保留最近两个动态版本，多个视图复用内容相同的静态对象。运营方可以在开服后选新主题、改活动、调祝福树日期与切换常驻模式。默认提取仅生成发行固定模板，任意合法新日历由 Rust 直接生成。

`OF_RETAIL_STOCK_ONLY=1` 用于需要原版静态镜像的部署，只需提供 `OF_CLIENT_ROOT`。启用动态日历时清除此变量。设置 `OF_DISPATCH_URL` 可指定玩家能访问的内网 HTTP(S) 地址。官方客户端安装、运营差量和私有镜像模板随服主安装保管。

## 对照验证

`tests/rust_retail_overlays.py --client <客户端目录> --binary <Rust主服>` 使用独立 PostgreSQL 测试库及本机 HTTP 管理接口，在线发布事先未提供的日历，检查发现版本、HEAD/Range 相关传输、旧清单可读性和动态资源的每个字节。测试可传入与提取器相同的 `--delta` 参数覆盖跨版固定。纯原版镜像的 HTTP 头与本地启动器接续另由 `tests/rust_retail_http.py --mount <客户端目录>` 验证。
