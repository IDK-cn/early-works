# Early Works · 我的早期桌面小工具合集

这里收录了我在探索 Windows 桌面自动化、系统托盘工具与个人效率脚本期间创作的 5 个早期实用小程序。每个子项目均独立成目录，附带完整的环境要求、安装/编译步骤与使用教程。

## 项目总览

| 项目 | 简介 | 技术栈 | 详细教程 |
| :--- | :--- | :--- | :--- |
| **NEUTray** | 东北大学校园网（深澜 Srun + CAS）托盘客户端：流量监控、自动登录/重连、幽灵会话自愈、DPAPI 凭据加密与本地控制台 | Python 3（零第三方依赖） | [查看教程](./NEUTray/README.md) |
| **CoolerTray** | 外接显示器时自动监测蓝牙散热器连接状态，未连接自动重连并弹出“忘插电”提醒 | C#（.NET Framework 4.x）+ PowerShell | [查看教程](./CoolerTray/README.md) |
| **TrayBattery** | 系统托盘实时显示无线外设电量（支持 ATK 无线鼠标与 MCHOSE 键盘），无需打开厂商软件 | Python 3 + `pystray` + `pillow` + `hidapi` | [查看教程](./TrayBattery/README.md) |
| **NagCloser** | 轻量原生 Windows 弹窗自动处理工具，用于静默关闭 Process Lasso 启动提示弹窗 | C#（.NET Framework 4.x）/ PowerShell | [查看教程](./NagCloser/README.md) |
| **Biller** | 本地化微信/支付宝 CSV 账单整合与自动分类记账面板，含可选 Android 通知同步端 | Python 3（标准库 + SQLite）+ Web + Android | [查看教程](./Biller/README.md) |

## 快速开始

```bash
git clone https://github.com/IDK-cn/early-works.git
cd early-works
```

根据你的需求进入对应子目录，阅读各自的 `README.md` 即可按步骤运行或编译：

- **Python 工具**（`NEUTray`、`TrayBattery`、`Biller`）：建议安装 Python 3.10+ 并勾选「Add Python to PATH」。
- **C# 零依赖工具**（`CoolerTray`、`NagCloser`）：直接运行目录下的 `build.cmd`，调用 Windows 内置 `.NET Framework 4.x` 的 `csc.exe` 即可生成单文件 `.exe`，无需安装 Visual Studio。

## 隐私与安全说明

- 本仓库仅包含脱敏后的源码、配置模板与使用文档，不包含任何个人账号、密钥、本地数据或已编译的二进制文件。
- 所有需要凭据、设备地址或中转配置的功能，均通过运行时配置文件或环境变量提供。

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
