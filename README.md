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

---

## 下载方式

### 方式一：直接下载源码 ZIP（推荐，无需安装 Git）

👉 **[点击直接下载 early-works-main.zip](https://github.com/IDK-cn/early-works/archive/refs/heads/main.zip)**

解压后即可直接使用 Python 工具，或双击 `build-all.cmd` 一键生成 C# 工具的 `.exe`。

### 方式二：使用 Git 克隆

```bash
git clone https://github.com/IDK-cn/early-works.git
cd early-works
```

### 方式三：GitHub Releases（如已发布预编译包）

可在 **[Releases 页面](https://github.com/IDK-cn/early-works/releases)** 查看是否有打包好的独立 `.exe` / 压缩包。

---

## 快速部署指南

### 1. C# 托盘工具（`CoolerTray`、`NagCloser`）

在解压或克隆后的仓库根目录，双击或命令行运行：

```cmd
build-all.cmd
```

脚本会自动调用 Windows 内置 `.NET Framework 4.x` 的 `csc.exe`，**无需安装 Visual Studio 或额外运行库**，几秒内即可生成：
- `CoolerTray\CoolerTray.exe`
- `NagCloser\NagCloser.exe`

生成后可将 `.exe` 放到任意固定目录（如 `C:\Tools\`）双击运行。

### 2. Python 工具（`NEUTray`、`TrayBattery`、`Biller`）

1. 安装 [Python 3.10+](https://www.python.org/downloads/)（安装时勾选 **Add Python to PATH**）。
2. 各工具运行命令：
   - **NEUTray**（零依赖）：`pythonw NEUTray\neu_tray.py`
   - **Biller**（零依赖）：双击 `Biller\start-biller.vbs`，或运行 `python Biller\biller.py --lan`
   - **TrayBattery**（需 3 个库）：先运行 `TrayBattery\安装依赖.bat`，再双击 `TrayBattery\启动电量小工具(零窗口).vbs`

### 3. 设置开机自启（通用方法）

- **带内置自启开关的工具**：`NEUTray` 和 `CoolerTray` 可直接在托盘右键菜单中勾选「开机自启」。
- **启动文件夹方式**（适合 `TrayBattery`、`Biller`）：
  1. 按 `Win + R`，输入 `shell:startup` 回车打开「启动」文件夹。
  2. 将 `TrayBattery\启动电量小工具(零窗口).vbs` 或 `Biller\autostart-biller.vbs` 的**快捷方式**放入该文件夹即可。
- **任务计划程序方式**（适合 `NagCloser` 或 `TrayBattery` 看门狗）：详见各自子目录的 `README.md`。

---

## 隐私与安全说明

- 本仓库仅包含脱敏后的源码、配置模板与使用文档，不包含任何个人账号、密钥、本地数据或私钥文件。
- 所有需要凭据、设备地址或中转配置的功能，均通过运行时配置文件或环境变量提供。

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
