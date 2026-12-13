# NagCloser — Process Lasso 弹窗自动关闭小工具

一个极轻量的原生 Windows 后台工具：在 Process Lasso 启动弹出试用/提示窗口时，自动识别按钮并静默关闭弹窗，处理完成后自动退出，不长期驻留内存。

提供两个实现版本：
- **C# 原生版（推荐）**：`NagCloser.cs`，编译后为单文件 `NagCloser.exe`（`winexe` 无黑框），启动耗时 < 0.2 秒。
- **PowerShell 脚本版**：`Close-LassoNag.ps1` + `run-hidden.vbs`（免编译参考版本）。

## 工作原理

1. 启动后每 80ms 轮询 `ProcessLasso.exe` 所属的小型非主窗口（排除主界面 `Class_PLMain`）。
2. 发现目标弹窗后立即隐藏窗口，按按钮优先级自动点击：`Skip` → `Activate My License`（每窗口最多一次）→ `Continue`。
3. 点击方式逐级升级：`BM_CLICK` → `WM_COMMAND` → 真实鼠标点击兜底。
4. 自动退出机制：处理完最后一个弹窗 12 秒后自动退出；若 5 分钟内未检测到 Process Lasso 进程或总运行超过 60 分钟也会自动退出。

## 运行环境

- Windows 10 / 11（内置 `.NET Framework 4.x`）

## 下载、编译与使用教程

### 1. 获取 C# 版可执行文件（二选一）

- **方式 A（推荐，本地一键编译）**：下载仓库 ZIP（[early-works-main.zip](https://github.com/IDK-cn/early-works/archive/refs/heads/main.zip)）并解压，无需安装 Visual Studio，在 `NagCloser` 目录运行：

```cmd
build.cmd
```

成功后会在当前目录生成 `NagCloser.exe`。
- **方式 B（预编译版）**：若 [GitHub Releases](https://github.com/IDK-cn/early-works/releases) 已发布构建包，可直接下载其中的 `NagCloser.exe`。

### 2. 直接运行或配合任务计划程序

- **手动测试运行**：双击 `NagCloser.exe`（日志写入同目录 `nagcloser.log`）。
- **开机自动运行**：在 Windows 任务计划程序中新建任务：
  - 触发器：用户登录时（可设置延迟 5 秒）
  - 操作：启动程序，指向 `NagCloser.exe`
  - 若使用 PowerShell 版，则指向 `wscript.exe`，参数填 `"<你的路径>\NagCloser\run-hidden.vbs"`

### 3. 调试参数（C# 版）

```cmd
REM 列出当前捕获到的候选窗口信息（输出到同目录 list-out.txt）
NagCloser.exe /list

REM 运行诊断测试（输出到同目录 test-result.txt）
NagCloser.exe /test

REM 自定义最大监视秒数（例如 30 秒后自动退出）
NagCloser.exe /seconds:30
```

## 验证方式

1. 运行 `build.cmd`，确认生成 `NagCloser.exe` 且无报错。
2. 执行 `NagCloser.exe /seconds:5`，检查同目录是否正常生成 `nagcloser.log` 且程序按时退出。
