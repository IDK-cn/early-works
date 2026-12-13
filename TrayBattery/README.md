# TrayBattery — 无线鼠标与键盘电量托盘小工具

在 Windows 右下角系统托盘实时显示无线外设剩余电量，无需打开笨重的厂商驱动软件。

![托盘图标预览](./icon_preview.png)

## 核心功能

- **多设备 HID 电量读取**：直接通过 USB HID 协议读取 **ATK 无线鼠标**（VID `0x373B`）与 **MCHOSE 键盘**（VID `0x3837`）的电量。
- **简洁托盘数字图标**：动态绘制电量图标，一眼看清电量百分比与充电状态。
- **低电量提醒**：可自定义轮询间隔与低电量阈值（默认 20%）。
- **零窗口静默启动 + 看门狗**：提供 `.vbs` 无黑框启动脚本与按需拉起的 `watchdog-hidden.vbs`（仅当检测到目标接收器插入且进程未运行时才启动）。

## 运行环境

- Windows 10 / 11
- Python 3.9+（确保 `python` 与 `pythonw` 已加入系统 `PATH`）
- 依赖库：`pystray`、`pillow`、`hidapi`

## 安装与使用教程

### 1. 安装依赖

双击运行 `安装依赖.bat`，或在终端执行：

```powershell
python -m pip install pystray pillow hidapi
```

### 2. 配置参数（可选）

同目录下的 `config.json` 可按需修改：

```json
{
  "poll_interval": 60,
  "low_battery_threshold": 20,
  "notify_low_battery": true,
  "enabled": {
    "mouse": true,
    "keyboard": true
  }
}
```

### 3. 启动程序

- **零窗口后台启动（推荐）**：双击 `启动电量小工具(零窗口).vbs` 或 `启动电量小工具.bat`。
- **终端调试启动**：运行 `python battery_tool.py`，便于查看设备枚举与电量日志。

### 4. 设置开机自启 / 计划任务看门狗

- **简单开机自启**：将 `启动电量小工具(零窗口).vbs` 的快捷方式放入 `Win + R` → `shell:startup` 目录即可。
- **计划任务看门狗（可选）**：在 Windows 任务计划程序中每隔几分钟运行一次 `wscript.exe "<你的路径>\TrayBattery\watchdog-hidden.vbs"`，插上接收器时自动拉起，不插接收器时不常驻内存。

## 验证方式

```powershell
# 语法校验
python -m py_compile battery_tool.py
```

插入无线接收器后启动程序，观察右下角托盘图标是否显示正确电量，右键菜单可手动触发「立即刷新」。
