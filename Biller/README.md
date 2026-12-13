# Biller — 本地微信/支付宝账单整合与自动分类记账面板

一个极简、单文件、纯 Python 标准库编写的个人本地记账面板：自动解析微信与支付宝导出的 CSV 账单，基于关键词规则自动分类并存入本地 SQLite 数据库，提供桌面端与移动端局域网 Web 面板；另附可选的 Android 通知监听同步端源码。

## 核心功能

- **零第三方依赖**：后端仅使用 Python 标准库（`http.server` + `sqlite3` + `csv`），无需安装任何包。
- **微信 / 支付宝 CSV 自动识别**：
  - 微信账单（UTF-8-BOM CSV，表头含 `交易时间`）
  - 支付宝账单（GBK CSV，表头含 `交易号`）
  - 内置去重机制，重复导入同一份账单不会产生重复记录。
- **自动分类与可视化面板**：内置餐饮、交通、购物、娱乐、游戏、订阅、医疗、红包转账、工资收入等默认分类规则，支持网页端按月/按日查看统计与手动调整。
- **局域网手机访问 + 可选云中转同步**：开启 `--lan` 后手机同 Wi-Fi 可直接访问；也支持配置 `relay.json` 与自建中转站跨网同步。
- **Android 通知同步端（可选）**：`android/` 目录包含原生 Java 编写的轻量通知监听客户端，可将支付通知实时同步回电脑面板。

## 运行环境

- **电脑端**：Windows / macOS / Linux，Python 3.8+（无第三方依赖）
- **Android 端编译（可选）**：JDK 17+ 与 Android SDK（`build-tools 34.0.0`、`platforms/android-34`）

## 安装与使用教程

### 1. 启动本地记账面板

在 `Biller` 目录执行：

```powershell
# 仅本机访问（默认端口 8787）
python biller.py

# 开启局域网访问（同 Wi-Fi 手机可访问），并自定义端口
python biller.py --lan --port 8787
```

Windows 下也可以直接双击：
- `start-biller.vbs`：后台启动并自动在浏览器打开 `http://127.0.0.1:8787`
- `autostart-biller.vbs`：仅静默后台启动（适合放入 `shell:startup` 开机自启）

### 2. 导入微信 / 支付宝账单

1. **导出账单**：
   - 微信：`我 → 服务 → 钱包 → 账单 → 常见问题 → 下载账单`（导出 CSV）
   - 支付宝：`我的 → 账单 → 右上角「开具交易流水证明」`（导出 CSV）
2. **导入方式**：
   - 方式 A：直接将导出的 `.csv` 文件放入 `Biller/inbox/` 目录，然后在网页面板点击导入按钮（导入后会自动移入 `processed/`）。
   - 方式 B：在网页面板中直接上传 CSV 文件。
3. 所有数据保存在本地 `Biller/data/biller.db`（SQLite 文件，备份该文件即可备份全部账单）。

### 3. 可选：配置跨网云中转同步（`relay.json`）

如果你部署了自己的中转服务，将 `relay.example.json` 复制为 `relay.json` 并填写真实地址与令牌：

```json
{
  "enabled": true,
  "url": "https://your-relay.example.com/biller",
  "token": "YOUR_RELAY_TOKEN",
  "interval_sec": 60
}
```

### 4. 可选：编译 Android 通知同步端

```cmd
set JAVA_HOME=C:\Path\To\jdk-17
set ANDROID_SDK_ROOT=C:\Path\To\Android\Sdk
set KEYSTORE_PASS=your_keystore_password
cd android
build.cmd
```

安装生成的 `Biller.apk` 后，在 App 内填入你电脑的局域网面板地址（如 `http://192.168.1.100:8787`）并授予「通知使用权」即可开始同步。

## 验证方式

```powershell
# 语法校验
python -m py_compile biller.py
```

启动 `python biller.py` 后访问 `http://127.0.0.1:8787`，确认记账面板正常渲染且 API 响应正常。
