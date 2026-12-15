# 发布受管 Mod

日常更新使用管理台「公告与版本分发 → 受管 Mod」。站长在「管理员权限」授予 `mod.publish` 后，作者重新登录即可发布 PC 代码和跨端表情。安卓游戏代码随安装包更新。发布权限不可转授。

1. 选文件，或导入含 `spec.json` 和 `source/` 的目录。旧文件默认保留，按需移除。
2. 确认区服、序号和差异后点「签名并发布」。浏览器只上传变化的对象。主服串行签发完整清单并切换 `store/active.json`。
3. 资源服务核验后热切换。核对当前清单的签名和摘要。恢复历史内容时，载入旧版并以更高序号重新发布。

## 发布库恢复

配置文件分别放在主服发现文件旁和资源服务根目录。两端使用相同的绝对发布库路径、区服、频道和 P-256 公钥。主服读取独立私钥并修改发布库，资源身份只读发布库。备份时分开保存密钥与内容。

若断电后提示 `mod_generation_exists`，先暂停发布，核对审计、当前指针和对外清单。只在确认下一序号从未生效后，将未完成的目录移出 `generations/` 单独留档，再重新发布。若序号已对外使用，保留该代并以更高序号修复。不要把指针倒退到旧代。

## 离线签名发布 Mod 内容

发布工具将审核过的文件表写入一个不可变发布代。每代有独立的签名清单和对象目录，可直接作为内容进程的 `--release-root`。宜在能够读取审核文件、与公网服务隔离的发布机上操作。需要 Python 3.10 或更新版本及 `cryptography`。

## 签名密钥

使用已有的 P-256 私钥，或者明确创建一对新密钥。先准备只有发布操作者可访问的密钥目录。将私钥保存在已审核素材、发布归档和所有对外服务根目录之外。

~~~powershell
python tools/publish_mod_content.py --generate-key --publish-root D:\OF-SF\mod-releases --private-key D:\OF-SF-keys\publisher.pem --public-key D:\OF-SF-keys\publisher.hex
~~~

交互输入的口令用于加密 PKCS#8 私钥。工具拒绝覆盖现有密钥文件。自动化可指定 `--passphrase-env`，从发布环境提供的变量读取口令。将 `publisher.hex` 中的公开点交给受信区服配置，用作 Launcher 的 `publicKey`。它是以 `04` 起始的 130 个小写十六进制字符。内容服务只读取签好的发布代。

## 审核并发布

在待签目录收集指定版本的文件并逐项审核。用 `Get-FileHash -Algorithm SHA256` 或等效工具计算原件的摘要。把摘要和允许安装的位置写入显式 JSON 文件表。每项包含相对待签目录的 `source`、客户端相对路径 `path`、组件类型 `type` 和小写 SHA-256。组件类型可用 `host`、`module`、`media` 或 `data`。示例中的文件名、摘要和有效期需按实际发布填写。

~~~json
{
  "schema": 1,
  "realm": "overfield-example",
  "channel": "stable",
  "sequence": 42,
  "generation": "taptap-2026-12",
  "host_abi": "ofsf-player-v1",
  "expires_at": 1800000000,
  "files": [
    {
      "source": "reviewed/Logic.dll",
      "path": "Mods/Logic.dll",
      "type": "module",
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
~~~

`expires_at` 使用 UTC Unix 秒。为同一组区服和频道使用同一份归档。选择超过该归档中所有旧代的 `sequence`，并提供未使用的 `generation`。宿主 ABI 应与本次审核通过的客户端组合匹配。依赖文件也逐项列入审核表。只使用相对路径和正斜线。工具会拒绝安装路径大小写冲突、文件与目录冲突、Windows 设备路径、符号链接和重解析点。

当前 TapTap 受管宿主的 `host_abi` 是 `overfield-melon-net6-1ff9d52-ofsf-v1`。审核表必须包含 `Mods/mod.dll`（`host`）、`ManagedModules/Logic.dll`（`module`，`module_id` 为 `logic_main`）和 `UserLibs/Chat.Client.dll`（`data`）。仅模块可提供 `module_id`，同一发布内按大小写不敏感比较保持唯一。具名模块可提供 32 位有符号整数 `priority`。这些字段属于签名清单。本机审核路径 `source` 只用于发布机。

可选资源使用 `media` 或 `data`，安装在 `Resources/` 下并使用 Launcher 支持的资源后缀。发布工具拒绝配置、清单保留名和伪装成资源的双后缀可执行件。每项资源是否在游戏内显示取决于同代模块是否提供对应消费逻辑。

~~~powershell
python tools/publish_mod_content.py publish --spec D:\OF-SF-input\reviewed.json --source-root D:\OF-SF-input --publish-root D:\OF-SF\mod-releases --private-key D:\OF-SF-keys\publisher.pem
~~~

工具先校验每个原件的实际字节与审核摘要，按 SHA-256 存放对象。它对精确清单字节签署 ECDSA P-256 和 SHA-256，签名使用 64 字节 IEEE P1363 格式和小写十六进制编码。签名与对象全部复验通过后，暂存目录在同卷原子改名。发布输出的例子如下。

~~~text
mod-releases/overfield-example/stable/42-taptap-2026-12/
  manifests/overfield-example/stable/current.json
  manifests/overfield-example/stable/current.sig
  objects/<sha256>
~~~

每个发布代的对象可独立留存。归档目录供离线操作使用。部署时把内容服务指向某一代的完整目录，并仅授予内容进程只读权限。暂存失败时，既有发布代和旧文件入口会继续读原目录。

## 独立校验和启用

在启用前，从单独取得的可信公钥复验要部署的目录。

~~~powershell
python tools/publish_mod_content.py verify --release-root D:\OF-SF\mod-releases\overfield-example\stable\42-taptap-2026-12 --public-key D:\OF-SF-keys\publisher.hex
of-mod-service.exe content --release-root D:\OF-SF\mod-releases\overfield-example\stable\42-taptap-2026-12 --listen off --http-listen 127.0.0.1:10087
~~~

本机检查 `GET /mod/v1/realms/overfield-example/channels/stable/current`、`X-OF-Signature` 和至少一个实际对象的完整 SHA-256。正式接入通过受信 HTTPS 入口，使用该区服已配置的发布者公钥。启用受管 Mod 的 Stock 客户端从验签缓存物化独立运行实例，再由同代兼容宿主加载模块。

旧版 TCP 文件客户端继续使用其原有 `legacy/` 和 `legacy-index.json`。新签名发布使用独立只读进程或入口。撤回当前版本时，将审核后允许重新提供的上一版字节重新签发为更大的 `sequence` 和新 `generation`，再切换服务根目录。保留之前发布的完整目录供对账和回退。

## 联测

~~~powershell
python tests/rust_mod_publish.py --content-bin path\to\of-mod-service.exe
~~~

联测通过临时密钥和本机原生内容进程验证签名、路径、发布序列、重复对象、HTTP Range 与旧版文件入口隔离。
