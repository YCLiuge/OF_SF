# 源码构建与基准测试

构建环境需 Git 与 Python 3.11+。服务端运行时、第三方依赖与游戏配表不入 Git，通过 `tools/hydrate.py` 从已有便携发行包按 SHA-256 清单恢复。

## 1. 导入运行时与资源依赖

```powershell
# Windows（从已有便携发行包目录恢复服务端资源、便携 Python、vendor 与客户端地址模板）
py -3 tools/hydrate.py --base "<便携发行包目录>"
```

```sh
# Linux（需在保留符号链接的文件系统中解压基包）
mkdir -p /tmp/of-base
tar -xzf OverField-OnlineServer-1.1.12-Linux-x86_64.tar.gz -C /tmp/of-base
python3 tools/hydrate.py --base /tmp/of-base/OverField-Server
```

## 2. 打包双平台服务端

无需预先执行 `hydrate.py`，可直接指定原始平台基包重打新包（包内源码取自当前 Git 已跟踪文件，新增源文件须先 `git add`）：

```powershell
py -3 tools/package_server.py --base "OverField-OnlineServer-1.1.12-Windows-x64.zip" --output "dist/OverField-Windows-x64.zip"
py -3 tools/package_server.py --base "OverField-OnlineServer-1.1.12-Linux-x86_64.tar.gz" --output "dist/OverField-Linux-x86_64.tar.gz"
```

输出压缩包及同名 `.sha256` 校验文件。Windows 玩家登陆器由独立仓库 [OF_SF_Launcher](https://github.com/YCLiuge/OF_SF_Launcher) 构建。

## 3. 维护辅助资源导出

- **普通战怪物索引和探索背包能力表**。旧便携包缺少这两份资源时，可在干净检出中先执行下列命令，再按第 1 节恢复其余资源。需要原版 TapTap PC 1.1.12 客户端和 11 月 7 日清单、Python 的 `UnityPy` 与 `protobuf` 包，以及可从命令行调用的 `protoc`。工具从本机游戏读取原表和战斗预制体，并在写入前核对两份输出的 SHA-256。
  ```powershell
  py -3 tools/export_exploration_resources.py --client "<含 launcher_Data 的原版客户端目录>"
  ```
- **管理台招募卡池预览图**（依赖 `Pillow`、`UnityPy`）：
  ```powershell
  py -3 tools/export_gacha_cards.py --help
  ```
- **手机壳预览图**。从 11 月 7 日原版 PC 客户端渲染 18 款缺图手机壳。构建使用 UnityPy、NumPy 和 Pillow，两张原有缩略图继续由客户端提供。
  ```powershell
  py -3 tools/build_phone_case_previews.py "<原版客户端目录>" OverField-Server/resources/operator/phone-case-previews.bundle
  ```
- **奖励模板简中名称索引**：
  ```powershell
  py -3 tools/export_reward_names.py String_Simplified.json --items OverField-Server/resources/data/Item.json
  ```
- **隐藏角色立绘**。按 `tools/hidden-portrait-sources.json` 的文件名准备七张源图。草芥使用 2025 年 PC 版的 4096 × 4096 角色原画，潘恩使用原版剧情透明图，另外五人使用清单所列的公开图片。工具会核对原图和模型指纹，为每人分别输出全身、编队、头像和竖卡。仅威和卡的公开图在制作时使用插画模型恢复线条。[制作工具及模型](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0)
  ```powershell
  py -3 tools/prepare_hidden_portraits.py "<原图目录>" "<原生卡图输出目录>" --restorer "<Real-ESRGAN 20220424 目录>/realesrgan-ncnn-vulkan.exe"
  py -3 tools/build_role_portraits.py "<Character_15 原版素材包>" "<原生卡图输出目录>" OverField-Server/resources/operator/role-portraits.bundle
  py -3 tools/split_role_portraits.py OverField-Server/resources/operator/role-portraits.bundle OverField-Server/resources/operator
  ```

  打包工具读回所有角色贴图后会输出字节数、SHA256 和 Unity CRC。分包工具保持原有的 42 个资源地址和贴图数据，把横卡和头像放在同一小包，每位角色的详情资源独立打包。换图后先更新 `app/hidden_character_assets.py` 的原始包 SHA256，再运行分包。按工具输出更新 `resource-sources.json` 的文件大小和 SHA256，以及 `app/hidden_character_assets.py` 的分包 SHA256 和 Unity CRC，最后用原版客户端的热更新流程验收。

  原版「鸽」的角色资源将全身图、编队横卡、头像和竖卡分别存储。全身画布为 4096×4096，横卡为 518×260，头像为 256×256，竖卡为 192×718。制图时可以保留较大的母图，打包时各槽使用对应的原版纹理大小。编队界面按实际纹理尺寸排图，直接把双倍横卡放进包会盖住相邻角色。

  校对详情页时，在 4096×4096 画布上预览从约 (636, 1018) 开始的 1920×1080 区域。这个取景范围来自原版格和七位探索员的游戏截图。以格的双眼中心约 (2030, 1304) 为参考，按角色的发型、帽子和姿势调整画面。横卡另有自己的取景范围，需在 518×260 下复核发顶和左侧文字区。

## 4. 常用回归与性能基准脚本

在已完成 `hydrate.py` 的仓库根目录执行，所有基准均在临时目录建库，不污染正式存档：

```powershell
# 完整服务端单元测试与原生协议回归
.\OverField-Server\Start-Server.cmd test

# 千人 50 频道混合移动、资料写与社交广播压测
py -3 tools/benchmark_crowded_movement.py --players 1000 --profile-channel-size 20 --rounds 6 --profile-rate 1500 --admission-batch 6 --verify-social --runs 1 --timeout 600

# 混合玩法并发与事务锁占用
py -3 tools/benchmark_mixed_gameplay.py --server OverField-Server --clients 24 --rounds 24 --group 6

# 背包只读子进程（worker 0/1/2/4）吞吐与尾延迟对比
.\OverField-Server\runtime-win64\python.exe -B tools/benchmark_inventory_workers.py --server OverField-Server --roles 12 --gear 512 --pages 96 --widths 4 256 --workers 0 1 2 4 --inflight 16 --runs 3

# 多区服进程横向对比 / 内存常驻采样
py -3 tools/benchmark_realm_processes.py --server OverField-Server --players 48 --group 6 --rounds 32 --realms 1 2 4
py -3 tools/benchmark_resident_memory.py --a "D:/old/OverField-Server" --b OverField-Server --pairs 3 --clients 24
```

详细架构权衡与实测数据见 [架构与性能](../OverField-Server/docs/架构与性能.md)。
