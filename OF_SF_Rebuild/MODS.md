# 原生游戏包 Mod

玩家可以用原版客户端、只修改本地显示的客户端，或实现了扩展消息的客户端连接同一区服。原生账号验票和角色登录照常进行。区服按包的消息 ID 查找处理函数，入场无需提交 Mod 清单、版本、文件哈希或玩家端代码。

公开账号接口和游戏登录允许省略这些字段，也接受启动器附带的发行标识。Windows 本机启动器的 `prepare` 读取 `slot` 和 `ticket`，`attach` 读取 `pid` 和 `ticket`。两个接口都会忽略额外的版本、Manifest 和 Mod 元数据。本机账号交给游戏进程时仍检查原票据和进程归属。[公开入口回归](tests/rust_open_clients.py) · [本机启动器回归](tests/rust_retail_http.py)

## 客户端怎样使用

沿用原生游戏 TCP 连接、`PacketHead` 和包长度编码。完成票据验证、角色登录和 `PlayerMainDataReq` 进场后，客户端可以向该连接发送双方约定的非零 uint32 消息 ID、`packet_id` 和二进制正文。服务端回复使用约定的回复 ID，并带回同一个 `packet_id`。正文的字段、编码和兼容规则由这个 Mod 定义。自定义消息与移动、设置、心跳、切场景消息可以交替发送。

服务端读完一个格式正确、没有处理函数的未知游戏包后继续读下一包。客户端应为可选扩展设置自己的等待期限，超时后继续原生玩法。原协议的登录顺序、已知请求的校验与失败状态、包头长度、压缩格式和 2 MiB 正文上限继续生效。扩展作者应选择双方约定的空闲 ID，当原协议新增消息时检查冲突。

## Rust 主服扩展

在启动 `of-game-server` 的环境里设置 `OFSF_MODS`，值为 UTF-8 JSON 文件的路径。每次启动读取一次清单。以下配置把游戏请求 60001 交给本机独立服务，玩家收到的回复 ID 为 60002。

```json
[{"request":60001,"response":60002,"listen":"127.0.0.1:17001"}]
```

扩展服务可以用 Rust、C++ 或其他支持 TCP 的语言编写。每个请求建立一条到扩展进程的连接，按大端无符号 32 位整数依次写入 UID、请求 ID、原始 packet ID 和正文长度，随后发送原始正文。扩展端按同样的大端格式返回正文长度和正文。主服替扩展回填玩家的原始 packet ID。每个处理器同时最多处理 16 笔，单笔截止时间为两秒。超额、离线或超时让该扩展请求结束，其他玩家可以继续使用基础玩法。清单只能引用回环地址，不能占用旧协议的消息 ID。玩家可以带着服务端从未安装的客户端 Mod 加入。

双玩家协议回归覆盖扩展阻塞期间另一人的心跳、未注册的扩展请求、包含零字节的自定义负载和真实插件回包。[原生扩展与社交回归](tests/rust_native_social.py)

## 兼容服的 Python 插件

从 `OF_SF_Rebuild` 启动区服时，用一个 `--mod` 指定一个本机 Python 文件。例如把下方示例存为 `mods/room_echo.py`，然后运行：

```powershell
$runner = (Resolve-Path '../OverField-Server/runtime-win64/python.exe').Path
& $runner -B .\of_rebuild.py start --state .\state\realm --input shared --mod .\mods\room_echo.py
```

额外的插件逐个追加 `--mod .\mods\文件名.py`。替换或移除插件后重启区服。文件只从服主指定的本地路径加载。Python 模块和处理函数拥有区服进程的系统权限，请安装自己维护或信任的代码。模块缺少注册函数、路径重复或消息 ID 冲突会导致该次启动失败，错误包含插件路径或冲突 ID。

## 编写一个扩展

```python
import struct

ROOM_ECHO_REQ = 0x7E000001
ROOM_ECHO_RSP = 0x7E000002


def room_echo(peer, body):
    # Client sends up to 128 bytes. Reply is two big-endian uint32s plus the payload.
    if len(body) > 128:
        return None
    return struct.pack("!II", peer.scene_id, peer.channel_id) + body


def register(registry):
    registry.packet(ROOM_ECHO_REQ, room_echo, reply_id=ROOM_ECHO_RSP)
```

`register(registry)` 在该区服启动时执行。每个请求和回复 ID 在同一区服中独占，原生玩法、通知和已知失败回复使用的 ID 均已保留。注册在启动后关闭。只有服主注册的请求会分配路由记录。

`handler(peer, body)` 接收已认证角色的只读快照和解压后的 `bytes`。`peer.uid` 是客户端可见的角色 UID。`scene_id`、`channel_id` 是处理该请求时角色所在的场景和线路，`packet_id` 是客户端此次给出的编号。客户端填写的正文不能改变这些字段。

处理函数同步返回 `bytes` 时，区服通过该玩家已有的有界出站队列发送一条原生回复。返回 `None` 表示无需回复。单向消息用 `registry.packet(id, handler)` 注册。处理函数抛错、返回类型错误、超出 2 MiB，或为单向消息返回正文时，区服丢弃此次回复并继续处理玩家后续请求。此类错误按注册消息 ID 累计，并在第 1、2、4、8……次输出插件名和异常类型。

同一连接上的请求顺序执行，不同玩家的回调可并发执行。共享收包在独立插件工作池运行回调，线程数取 `--workers` 和 4 的较小值。传统收包使用相同的全区服回调并发上限。达到上限时，后续插件请求等待，玩家自己的后续包按顺序排在该请求之后。管理指标中的 `mods` 记录共享输入插件派发及抽样等待时间。

进程内 Python 回调会一直运行到返回或抛错。停服会等待已开始的回调完成。阻塞 I/O 不占用原生游戏工作线程，持续执行 Python 的计算仍会争用 GIL。计算密集型任务和需要强制终止的任务适合放进独立服务或子进程，在插件访问该进程的接口上设置超时。

API 提供当前玩家的回复和位置快照。插件如需自有持久状态，应自行定义所需的事务、并发控制和重复请求语义。原生背包、货币、任务等变动仍使用原玩法接口和事务。

## 接入范围与验证

同工作区已有的 `overfiled-mod/OfContractsModule` 从 `/of-contracts/v1/realm` 和 `/of-contracts/v1/content` 获取区服内容目录。TLS 网关保留这两个公开入口。端到端协议回归分别读取空目录和服主发布的中国象棋条目，并核对实际 JSON 与内容摘要。目录可以在玩家登录前读取。社区象棋、画板等模块本身的渲染和它们各自的同步服务仍由原 Mod 提供。[现有 Mod 的接入约定](../overfiled-mod/OfContractsModule/README.md)

本地权威区服支持 `--input shared` 和 `--input legacy`。可直连区服，也可使用本项目的 Rust TLS 网关转发游戏流。原 OF_SF 发行包内的旧远程桥会重建它认识的消息，该桥对自定义正文的转发需要另外实现。需要服务端协作的新功能，应在客户端和权威区服约定相同的消息 ID 和正文格式。

以下回归使用临时区服，验证无插件和两个插件的启动、未登录请求、未知包、已知失败回复、切房后自定义回复顺序，以及启动后加载的原生处理器标识冲突。它还让两名玩家请求阻塞插件，验证第三名玩家能正常写入、读取设置并完成心跳。

```powershell
& $runner -B .\tests\extensions_protocol.py --build-dir .\target\release
```
