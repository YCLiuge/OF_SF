# OF_SF · 《开放空间》私服服务端

适配《开放空间》PC **1.1.12** 的跨平台私服服务端（Windows x64 / Linux x86-64），基于 Python 3.12+、原生 Protobuf（upb）与 SQLite WAL 构建，配合 [OF_SF_Launcher](https://github.com/YCLiuge/OF_SF_Launcher) 与 [OF_Contracts](https://github.com/YCLiuge/OF_Contracts) 运行。

## 快速开始

在解压后的 `OverField-Server` 目录执行（随包已内置便携 Python 运行时）：

| 操作 | Windows PowerShell | Linux x86-64 |
| --- | --- | --- |
| 启动区服 | `.\Start-Server.cmd start` | `./start.sh start` |
| 健康检查 | `.\Start-Server.cmd health` | `./start.sh health` |
| 正常停服 | `.\Start-Server.cmd stop` | `./start.sh stop` |
| 停服备份 | `.\Start-Server.cmd backup realm.zip` | `./start.sh backup realm.zip` |
| 空库恢复 | `.\Start-Server.cmd restore realm.zip` | `./start.sh restore realm.zip` |
| 全量自检 | `.\Start-Server.cmd test` | `./start.sh test` |

对外向公网玩家开放时，保持游戏区服监听 `127.0.0.1`，另开终端启动 `player-gateway` 暴露单一 TLS 端口（默认 `18443`）；玩家通过 [OF_SF_Launcher](https://github.com/YCLiuge/OF_SF_Launcher) 注册、继承存档并免官服渠道直接进图。

## 核心功能概览

| 领域 | 已支持能力 |
| --- | --- |
| 账号与接入 | 独立账号注册/改密（scrypt）、图形验证码、新号首次角色名与生日设置、15 分钟同角色断线续连、v1.5/v1.9 全进度存档预览/导入/撤销 |
| 角色与养成 | 初始发放 47 种代币各 100 万及全套家具/服饰/头像/动作/表情；29 名可操作探索员、编队、升星突破、武器强化/铭文镶嵌/分解、星云树与成就 |
| 招募与商城 | 常驻池、新手自选池及 113 个可配置 UP/复刻池（单抽/十连/大小保底/转化物）；罗塔优选时装池；兑换码邮件发奖与月卡/通行证虚拟权益 |
| 家园与社交 | 公开频道（1–99999）与私人家园（按 UID 寻址）、三槽家具方案、负载与收纳技能、座椅互动、家园点赞、世界/附近/私聊、多人组队与信标、照片墙 |
| 探索与活动 | 瓶中小径教学与序章完整任务链、野外遭遇礼盒与地面掉落、152 关秘境扫荡、深渊与联合演算、钓鱼/伐木/采矿/采花/捉虫/抓宠、63 期祈愿树、58 套广场舞台与节庆扭蛋 |
| 运维与扩展 | 本机 Web 管理台、CLI / HTTP OpenAPI、游戏内 `/gm`、图文公告与版本发布、PostgreSQL 只读报表投影、`OF_Contracts` 扩展目录及 `OF-SF/WORLD/1` 多节点同屏互联 |

## 文档索引

- **部署与接入**：[本机与容器部署](OverField-Server/部署说明.md) · [公网接入与账号体系](OverField-Server/docs/公网接入与账号.md) · [全进度存档导入](OverField-Server/docs/存档导入.md)
- **日常运维**：[Web 管理台、CLI 与活动配置](OverField-Server/docs/运维与管理接口.md)
- **协议与玩法**：[玩法覆盖与故障排查](OverField-Server/docs/玩法与协议状态.md) · [三渠道客户端与 Mod 扩展协议](OverField-Server/docs/客户端与扩展协议.md)
- **架构与构建**：[并发架构、压测基线与多节点互联](OverField-Server/docs/架构与性能.md) · [源码依赖恢复与打包](tools/BUILD.md)

## 许可与声明

- 协议定义与部分上游处理器源自 [byzp/of-ps](https://github.com/byzp/of-ps)，相关部分遵循 [AGPL-3.0](OverField-Server/LICENSE-of-ps.txt)；仓库其余代码遵循 [GPL-3.0](LICENSE)。
- 本项目仅供技术学习与交流，使用者须自行承担一切后果。游戏素材与商标权利归原权利人所有，如有侵权请通过 [Issues](https://github.com/YCLiuge/OF_SF/issues) 联系删除。
