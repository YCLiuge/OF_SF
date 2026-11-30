# OF_SF 客户端构建对照（Unity Editor 扩展）

基于 Unity 2021.3+ Editor API 的客户端样本差异查看器。

## 使用步骤

1. 在 `OF_SF` 根目录生成客户端校验报告：
   ```powershell
   py -3 tools/inspect_client_build.py --client cn "D:\TapTap\PC Games\176228" --client steam "D:\Steam\steamapps\common\OverField" > builds.json
   ```
2. 在 Unity **Window → Package Manager** 点击 **+ → Add package from disk…**，选择本目录的 `package.json`（或导入 `.tgz` 包）。
3. 打开菜单 **Tools → OF_SF → 客户端构建对照**，载入 `builds.json`，即可并排对比各渠道资源版本、Bundle 差异与代码补丁哈希。二次开发入口为 `OfSf.BuildReview.BuildReport.Load(path)`。
