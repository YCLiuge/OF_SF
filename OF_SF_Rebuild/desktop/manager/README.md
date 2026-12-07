# OF_SF Windows 区服管理器

将单文件 `OF_SF_Manager.exe` 复制到 Windows 10/11 x64 或带桌面的 Windows Server。管理器从目标区服加载当前的权限和工作台。运维电脑只需要浏览器，SSH 模式另需 Windows OpenSSH 客户端。

| 连接方式 | 用法 |
| --- | --- |
| 本机或已有转发 | 输入本地回环地址和管理端口，默认是 `127.0.0.1:18882`。已有 SSH 转发时填写它监听的本机端口。 |
| 远程 HTTPS | 填写区服管理域名或 IP，可附端口。证书必须受 Windows 信任，且与填写的主机匹配。Rust 主服按配置的独立管理 HTTPS 源接收登录。 |
| SSH 安全连接 | 填写 SSH 主机、用户名、SSH 端口和服务器回环管理端口。通过 SSH 密钥、agent 或 OpenSSH 交互提示完成验证。请保持连接窗口开启，退出会结束它创建的转发。 |

连接后在区服登录页输入**区服管理员账号**。SSH 身份与区服管理员身份可分别配置。管理器会记住成功使用的入口。系统 Edge 或 Chrome 可用时会打开独立管理窗口，每个目标的浏览器数据保存在当前用户的 `%LOCALAPPDATA%\OverField\RealmManager\Profiles` 下。其他默认浏览器沿用自己的用户配置。

管理器支持命令行连通性检查。例如在 PowerShell 中运行以下命令，进程退出码 0 表示已取得管理会话接口响应，2 表示地址无效，3 表示网络、证书或接口探测失败。

```powershell
$p = Start-Process .\OF_SF_Manager.exe -ArgumentList '--probe','http://127.0.0.1:18882/admin/' -Wait -PassThru -WindowStyle Hidden
$p.ExitCode
```

## 从源码构建

在安装了 Visual Studio 2022 C++ x64 工具链与 Windows SDK 的机器上，从 Git 仓库根目录执行以下命令。若已在含 `Cargo.toml` 的 `OF_SF_Rebuild` 项目目录，可直接运行第二行。构建脚本使用静态 C++ 运行库，生成项目目录下的 `dist/OF_SF_Manager.exe`。

```powershell
Set-Location .\OF_SF_Rebuild
powershell -ExecutionPolicy Bypass -File .\desktop\manager\build.ps1
```
