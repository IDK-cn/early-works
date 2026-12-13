# CoolerTray — 外接显示器蓝牙散热器监测提醒

一个零第三方依赖的 Windows 系统托盘小程序：当检测到笔记本正在使用**外接显示器**时，自动检查指定的**蓝牙散热器**是否已连接；若未连接，先尝试自动重连，仍连不上则弹出气泡提醒「可能忘记插散热器电源了」。拔掉外接显示器回到内屏后完全静默。

## 核心功能

- **多屏自动感知**：仅在检测到外接显示器时工作，纯内屏使用期间不打扰。
- **蓝牙在线判定与自动重连**：内嵌 PowerShell WinRT 蓝牙辅助脚本（`bt_helper.ps1`），兼容经典蓝牙与 BLE 设备。
- **托盘图标三态指示**：
  - 灰色：仅内屏（静默待机）
  - 橙色：已接外接屏，但散热器未连接
  - 绿色：已接外接屏，且散热器已连接
- **单文件可执行程序**：仅需 Windows 内置 .NET Framework 4.x 即可编译运行。

## 运行环境

- Windows 10 / 11（内置 `.NET Framework 4.x` 与 PowerShell 5.1）
- 已与电脑配对的蓝牙散热器（如 FlyDigi BS2PRO 等）

## 下载、编译与安装教程

### 1. 获取程序（二选一）

- **方式 A（推荐，本地一键编译）**：下载仓库 ZIP（[early-works-main.zip](https://github.com/IDK-cn/early-works/archive/refs/heads/main.zip)）并解压，无需安装 Visual Studio，直接在 `CoolerTray` 目录双击或命令行运行：

```cmd
build.cmd
```

脚本会调用系统内置的 `csc.exe`，将 `CoolerTray.cs` 与 `bt_helper.ps1` 编译打包为单文件 `CoolerTray.exe`。
- **方式 B（预编译版）**：若 [GitHub Releases](https://github.com/IDK-cn/early-works/releases) 已发布构建包，可直接下载其中的 `CoolerTray.exe`。

### 2. 首次运行与绑定设备

1. 双击运行编译生成的 `CoolerTray.exe`，右下角托盘出现风扇图标。
2. 右键托盘图标 → **选择散热器设备** → 在已配对蓝牙设备列表中点击你的散热器（列表会实时标注在线状态）。
3. 配置会自动保存在 `%APPDATA%\CoolerTray\config.json`。

### 3. 设置开机自启

- 右键托盘图标 → 勾选 **开机自启**（写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，无需管理员权限）。

## 配置文件与日志位置

- 配置文件：`%APPDATA%\CoolerTray\config.json`
- 运行日志：`%LOCALAPPDATA%\CoolerTray\log.txt`（可通过托盘右键菜单「打开日志」直接查看）
- 运行时辅助脚本：`%LOCALAPPDATA%\CoolerTray\bt_helper.ps1`（首次运行自动释放）

## 验证方式

1. 运行 `build.cmd`，确认生成 `CoolerTray.exe` 且无编译报错。
2. 启动 `CoolerTray.exe`，在连接外接显示器时断开散热器电源，观察托盘图标变为橙色并弹出提醒气泡；重新通电连接后图标应恢复绿色。
