# -*- coding: utf-8 -*-
"""
鼠标键盘电量托盘小工具
======================
右下角托盘图标，实时显示无线鼠标 / 键盘电量。

已支持的设备协议（从官方配置器固件逆向并实测验证）：
1. ATK / Compx 方案无线鼠标（VID 0x373B，如 ATK F1 系列、VXE 等 8K 接收器）
   - 16 字节协议，usage page 0xFF02，output/input report 8
   - 命令 0x04 GetBatteryLevel
   - 响应: [8][cmd][status][addr2][len][电量%][充电][电压mV高][电压mV低]
   - 电压为大端 uint16；鼠标休眠时不响应查询
2. MCHOSE 键盘（VID 0x3837，如 G87 V2 / G75 V2 / K87S / K99 V3 等）
   - 官方 0x55 读协议（从 mchose.com.cn 配置器 CZ 驱动逆向，实测验证 ✅）
   - 请求: [00][55][cmd=05][0][chk][size=56][offLo][offHi][0][0×56]，chk=其后字节求和
   - 响应: [AA][05][00][chk][len][offLo][offHi][0][payload×len]
     payload[32] = 电量字节（bit7=充电中，bit0-6=电量%）
   - 键盘主动推送: [250,251,7,电量,充电]（插拔充电线/唤醒时）
"""

import ctypes
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass

import hid

# ---------------------------------------------------------------- 常量

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_PATH = os.path.join(APP_DIR, "battery_tool.log")
PYTHONW = sys.executable.replace("python.exe", "pythonw.exe")

MCHOSE_VID = 0x3837
ATK_COMPX_VID = 0x373B

DEFAULT_CONFIG = {
    "poll_interval": 60,          # 轮询间隔（秒）
    "low_battery_threshold": 20,  # 低电量提醒阈值（%）
    "notify_low_battery": True,
    "enabled": {"mouse": True, "keyboard": True},
}

log = logging.getLogger("battery_tool")


def setup_logging():
    from logging.handlers import RotatingFileHandler
    for h in list(logging.root.handlers):
        logging.root.removeHandler(h)
    handlers = [
        RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=1,
                            encoding="utf-8"),
    ]
    if sys.stdout:  # pythonw 下 stdout 为 None
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
    )


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user = json.load(f)
        cfg.update(user)
    except Exception:
        pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning("配置保存失败: %s", e)


def acquire_single_instance():
    """单实例互斥锁。返回 True 表示获得锁；False 表示已有实例在运行。"""
    ctypes.windll.kernel32.CreateMutexW(None, False, "MchoseAtkBatteryTool_SingleInstance")
    return ctypes.windll.kernel32.GetLastError() != 183  # 183 = ERROR_ALREADY_EXISTS


# ---------------------------------------------------------------- 设备数据

@dataclass
class DeviceStatus:
    kind: str = ""            # mouse / keyboard
    name: str = ""
    connection: str = ""      # 2.4G / 有线
    battery: int = -1         # -1 = 未知
    charging: bool = False
    full: bool = False
    voltage_mv: int = 0
    online: bool = False
    updated: float = 0.0
    note: str = ""

    def battery_text(self):
        if self.battery < 0:
            return "未知"
        return f"{self.battery}%"

    def state_text(self):
        if self.note:
            return self.note
        if self.full:
            return "已充满"
        if self.charging:
            return "充电中"
        return "在线" if self.online else "离线"


# ---------------------------------------------------------------- HID 枚举

def enumerate_targets():
    """返回 (mouse_infos, keyboard_infos) 两个候选接口列表。"""
    mouse, keyboard = [], []
    try:
        all_devs = hid.enumerate()
    except Exception as e:
        log.error("HID 枚举失败: %s", e)
        return mouse, keyboard
    for d in all_devs:
        vid, up, us = d["vendor_id"], d["usage_page"], d["usage"]
        if vid == ATK_COMPX_VID and up == 0xFF02:
            mouse.append(d)                     # Compx 16 字节命令通道
        elif vid == MCHOSE_VID and up == 0x0001 and us == 0x0000:
            keyboard.append(d)                  # MCHOSE CZ 命令通道（首选）
        elif vid == MCHOSE_VID and up == 0xFF31:
            keyboard.append(d)                  # 备用
    return mouse, keyboard


# ---------------------------------------------------------------- ATK/Compx 鼠标

def _compx_packet(cmd, addr=0, data=b""):
    pkt = bytearray(16)
    pkt[0] = cmd & 0xFF
    pkt[1] = 0
    pkt[2] = addr & 0xFF
    pkt[3] = (addr >> 8) & 0xFF
    pkt[4] = len(data)
    for i, b in enumerate(data[:10]):
        pkt[5 + i] = b
    pkt[15] = (85 - ((8 + sum(pkt[0:15])) & 0xFF)) & 0xFF
    return pkt


def read_compx_mouse_battery(info, attempts=2):
    """返回 DeviceStatus 或 None。16 字节协议，report 8。"""
    st = DeviceStatus(kind="mouse", name=info.get("product_string") or "无线鼠标",
                      connection="2.4G")
    for _ in range(attempts):
        dev = hid.device()
        try:
            dev.open_path(info["path"])
        except Exception as e:
            log.debug("鼠标打开失败: %s", e)
            return None
        try:
            time.sleep(0.02)
            try:
                n = dev.write(bytes([0x08]) + _compx_packet(0x04))
            except Exception as e:
                log.debug("鼠标 write 异常: %s", e)
                return None
            if n <= 0:
                time.sleep(0.08)
                continue
            deadline = time.time() + 1.2
            while time.time() < deadline:
                try:
                    buf = dev.read(17, 150)
                except Exception:
                    buf = None
                # 响应: [rid=8][cmd][status][addr2][len][电量@6][充电@7][电压@8..9 大端]
                if buf and len(buf) >= 10 and buf[0] == 0x08 and buf[1] == 0x04:
                    battery, charge = buf[6], buf[7]
                    voltage = (buf[8] << 8) | buf[9]
                    # 垃圾包过滤：真电量读数必带锂电电压(~3.3-4.3V)；
                    # 电压=0 且电量≤5 是鼠标休眠/关机瞬间的无效包
                    if voltage == 0 and battery <= 5:
                        log.debug("丢弃无效鼠标电量包: level=%s charge=%s volt=0", battery, charge)
                        continue
                    if battery <= 100 and charge <= 2:
                        st.online = True
                        st.battery = battery
                        st.charging = charge == 1
                        st.full = charge == 2
                        st.voltage_mv = voltage
                        st.updated = time.time()
                        log.info("鼠标电量: %s%% 状态=%s 电压=%dmV",
                                 st.battery, st.state_text(), st.voltage_mv)
                        return st
        finally:
            try:
                dev.close()
            except Exception:
                pass
    return None


# ---------------------------------------------------------------- MCHOSE 键盘（持久通道）

class MchoseKeyboardChannel:
    """持久打开键盘 CZ 通道：后台线程收推送，查询走同一句柄。"""

    def __init__(self):
        self.dev = None
        self.path = None
        self.name = ""
        self.lock = threading.Lock()          # 串行化 write
        self.pending = {}                     # seq -> queue.Queue
        self.pending_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.last_data = None                 # 最近一次有效电量 dict
        self.last_update = 0.0
        self.alive = False                    # 通道是否收到过任何回包
        self.on_data = None                   # 收到电量数据时的回调（用于立即刷新 UI）

    # ---- 生命周期 ----
    def ensure_open(self, info):
        if self.dev is not None:
            return True
        try:
            dev = hid.device()
            dev.open_path(info["path"])
        except Exception as e:
            log.debug("键盘打开失败: %s", e)
            return False
        self.dev = dev
        self.path = info["path"]
        self.name = info.get("product_string") or self.name
        self.stop_event.clear()
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._reader, daemon=True,
                                           name="MchoseKeyboardReader")
            self.thread.start()
        return True

    def close(self):
        self.stop_event.set()
        dev, self.dev = self.dev, None
        try:
            if dev:
                dev.close()
        except Exception:
            pass

    def invalidate(self):
        """句柄失效（设备拔出/重枚举）后关闭，下次轮询重开。"""
        if self.dev is not None and self.path:
            try:
                cur = [d for d in hid.enumerate() if d["path"] == self.path]
            except Exception:
                cur = []
            if not cur:
                log.info("键盘接口消失，重置通道")
                self.close()

    # ---- 收包线程 ----
    def _reader(self):
        while not self.stop_event.is_set():
            dev = self.dev
            if dev is None:
                time.sleep(0.2)
                continue
            try:
                buf = dev.read(64, 200)
            except Exception:
                buf = None
            if not buf:
                continue
            self._handle_report(list(buf))

    def _handle_report(self, buf):
        typ, data, seq = _parse_cz_report(buf)
        if typ is None:
            return
        self.alive = True
        if typ == "ack_info":
            return
        if data and "battery" in data:
            self.last_data = data
            self.last_update = time.time()
            log.info("键盘电量(%s): %s%% 状态=%s",
                     typ, data.get("battery"), _charge_text(data.get("charging"), data.get("full")))
            if self.on_data:
                try:
                    self.on_data()
                except Exception:
                    pass
        if seq is not None:
            with self.pending_lock:
                q = self.pending.pop(seq, None)
            if q is not None:
                q.put((typ, data))

    # ---- 查询 ----
    def query_battery(self, timeout=1.6):
        """发送官方 0x55 读请求，等收包线程解析出电量；返回 dict 或 None。"""
        dev = self.dev
        if dev is None:
            return None
        before = self.last_update
        try:
            with self.lock:
                dev.write(_kb55_req())
        except Exception as e:
            log.debug("键盘 write 异常: %s", e)
            return None
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.last_data and self.last_update > before:
                return self.last_data
            time.sleep(0.04)
        return None


_seq_counter = [0]


def _cz_packet(cmd, data=b"", seq=1, flags=3, plen=31):
    d = [1, flags, len(data), cmd & 0xFF, (cmd >> 8) & 0xFF, 0, seq & 0xFF]
    d += list(data)
    x = 0
    for b in d[1:]:
        x ^= b
    d.append(x & 0xFF)
    return d + [0] * (plen - len(d))


def _charge_text(charging, full=False):
    if full:
        return "已充满"
    if charging:
        return "充电中"
    return "未充电"


def _parse_cz_report(buf):
    """严格解析一包输入报告。返回 (type, data, seq)。
    - 0x55 协议响应: [AA][05][00][chk][len][offLo][offHi][00][payload]
      payload[32] = 电量字节（bit7=充电中，bit0-6=电量%）
    - 键盘主动推送: [250,251,7,电量,充电]（0/1=充电中, 2=充满）
    """
    if not buf or len(buf) < 8:
        return None, None, None
    body = list(buf)
    # 0x55 协议的 funcConfig 读响应（含电量）
    if body[0] == 0xAA and body[1] == 0x05 and len(body) >= 41:
        payload = body[8:8 + body[4]]
        if len(payload) >= 33:
            bb = payload[32]
            if (bb & 0x7F) <= 100:
                return ("kb55_battery",
                        {"battery": bb & 0x7F, "charging": bool(bb & 0x80)}, None)
    # 键盘主动推送: [250,251,7,电量,充电]
    if len(body) >= 5 and body[0] == 250 and body[1] == 251 and body[2] == 7:
        bat, chg = body[3], body[4]
        if bat <= 100:
            return ("battery_push",
                    {"battery": bat, "charging": chg == 1, "full": chg == 2}, None)
    return None, None, None


def _kb55_req(command=5, size=56, off=0):
    """官方 0x55 读请求: [0x00][55][cmd][0][chk][size][offLo][offHi][0][0...]"""
    h = [size, off & 0xFF, (off >> 8) & 0xFF, 0]
    chk = sum(h) & 0xFF
    data = [0x55, command, 0, chk] + h
    return bytes([0x00]) + bytes(data + [0] * (64 - len(data)))


# 全局键盘通道（单例）
KB_CHANNEL = MchoseKeyboardChannel()


def read_mchose_keyboard_battery(kb_infos):
    """通过持久通道查询键盘电量。返回 DeviceStatus。"""
    st = DeviceStatus(kind="keyboard", name="MCHOSE 键盘", connection="有线/2.4G")
    if not kb_infos:
        KB_CHANNEL.invalidate()
        st.note = "未发现键盘"
        return st
    st.name = kb_infos[0].get("product_string") or st.name
    if not KB_CHANNEL.ensure_open(kb_infos[0]):
        # 主通道打不开就试备用接口
        opened = False
        for info in kb_infos[1:2]:
            opened = KB_CHANNEL.ensure_open(info)
            if opened:
                break
        if not opened:
            st.note = "接口占用中"
            return st
    KB_CHANNEL.invalidate()

    data = KB_CHANNEL.query_battery()
    st.online = KB_CHANNEL.alive
    if data:
        st.battery = data.get("battery", -1)
        st.charging = bool(data.get("charging"))
        st.full = bool(data.get("full"))
        st.updated = time.time()
    else:
        # 通道活着但键盘没上报（常见于有线充电/深睡）
        if KB_CHANNEL.last_data and time.time() - KB_CHANNEL.last_update < 3600:
            st.battery = KB_CHANNEL.last_data.get("battery", -1)
            st.charging = bool(KB_CHANNEL.last_data.get("charging"))
            st.full = bool(KB_CHANNEL.last_data.get("full"))
            st.updated = KB_CHANNEL.last_update
            st.note = "保留上次上报"
        elif KB_CHANNEL.alive:
            st.note = "已连接，等待键盘上报"
        else:
            st.note = "无响应"
    if st.battery >= 0:
        log.info("键盘电量: %s%% 状态=%s", st.battery, st.state_text())
    else:
        log.info("键盘电量未知: %s", st.note)
    return st


# ---------------------------------------------------------------- 后台轮询

class BatteryMonitor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.status = {"mouse": DeviceStatus(kind="mouse", name="鼠标"),
                       "keyboard": DeviceStatus(kind="keyboard", name="键盘")}
        self.lock = threading.Lock()
        self.poll_lock = threading.Lock()
        self.wake_event = threading.Event()
        self.stop_event = threading.Event()
        self.on_update = None
        self.on_low_battery = None
        self._low_notified = {"mouse": False, "keyboard": False}
        self.last_poll_done = 0.0
        self._no_device_polls = 0        # 连续"无任何目标设备"的轮询次数
        self.on_no_devices = None        # 双设备均未连接时的退出回调

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="BatteryMonitor").start()

    def stop(self):
        self.stop_event.set()
        self.wake_event.set()
        KB_CHANNEL.close()

    def refresh_once(self):
        """立即唤醒一次轮询（轮询中则会紧接着再跑一轮）。"""
        self.wake_event.set()

    def get_status(self):
        with self.lock:
            return {k: DeviceStatus(**vars(v)) for k, v in self.status.items()}

    def _loop(self):
        while not self.stop_event.is_set():
            self.wake_event.clear()
            self._safe_poll()
            self.wake_event.wait(max(5, int(self.cfg.get("poll_interval", 60))))

    def _safe_poll(self):
        if not self.poll_lock.acquire(blocking=False):
            return
        try:
            self._poll()
        except Exception as e:
            log.exception("轮询异常: %s", e)
        finally:
            self.last_poll_done = time.time()
            self.poll_lock.release()

    def _poll(self):
        mouse_infos, kb_infos = enumerate_targets()
        new = {}
        if self.cfg.get("enabled", {}).get("mouse", True):
            m = None
            for info in mouse_infos[:3]:
                m = read_compx_mouse_battery(info)
                if m:
                    break
            if m is None:
                old = self.status.get("mouse")
                if old and old.battery >= 0:
                    # 鼠标休眠时不响应查询，保留上次读数
                    m = DeviceStatus(kind="mouse", name=old.name, connection=old.connection,
                                     battery=old.battery, charging=old.charging,
                                     full=old.full, voltage_mv=old.voltage_mv, online=False,
                                     updated=old.updated, note="已睡眠，显示上次读数")
                else:
                    m = DeviceStatus(kind="mouse", name="鼠标", note="未发现/离线")
            new["mouse"] = m
        if self.cfg.get("enabled", {}).get("keyboard", True):
            new["keyboard"] = read_mchose_keyboard_battery(kb_infos)
        # 鼠标与键盘接口都不在场（两个接收器都被拔掉）→ 连续 3 次轮询后自动退出
        if not mouse_infos and not kb_infos:
            self._no_device_polls += 1
            if self._no_device_polls >= 3:
                log.info("鼠标与键盘均未连接，自动退出")
                self.stop_event.set()
                if self.on_no_devices:
                    try:
                        self.on_no_devices()
                    except Exception:
                        pass
                return
        else:
            self._no_device_polls = 0
        with self.lock:
            for kind, st in new.items():
                old = self.status.get(kind)
                old_battery = old.battery if old else -1
                self.status[kind] = st
                threshold = int(self.cfg.get("low_battery_threshold", 20))
                low_now = 0 <= st.battery <= threshold
                # 低电量提醒需连续两次轮询都 ≤ 阈值，避免单次误读误报
                if (low_now and 0 <= old_battery <= threshold
                        and not self._low_notified[kind] and self.on_low_battery):
                    try:
                        self.on_low_battery(kind, st)
                    except Exception:
                        pass
                if low_now:
                    self._low_notified[kind] = True
                elif st.battery > threshold:
                    self._low_notified[kind] = False
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass


# ---------------------------------------------------------------- 托盘图标

def make_icon_image(status, size=64):
    """画两块竖排小电池：上=鼠标，下=键盘。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def color_for(level):
        if level < 0:
            return (150, 150, 150, 255)
        if level <= 20:
            return (230, 60, 60, 255)
        if level <= 45:
            return (240, 170, 40, 255)
        return (70, 200, 80, 255)

    def draw_battery(x, y, w, h, level, charging, full):
        c = color_for(level)
        outline = (60, 60, 60, 255)
        cap_h = max(2, h // 8)
        d.rounded_rectangle([x + w // 4, y, x + 3 * w // 4, y + cap_h], radius=1, fill=outline)
        body = [x, y + cap_h + 1, x + w, y + h]
        d.rounded_rectangle(body, radius=3, outline=outline, width=2)
        if level < 0:
            d.line([body[0] + 4, (body[1] + body[3]) // 2, body[2] - 4, (body[1] + body[3]) // 2],
                   fill=c, width=3)
            return
        frac = 1.0 if full else max(0.0, min(1.0, level / 100.0))
        pad = 3
        bh = int((body[3] - body[1] - 2 * pad) * frac)
        if bh > 0:
            d.rounded_rectangle([body[0] + pad, body[3] - pad - bh, body[2] - pad, body[3] - pad],
                                radius=1, fill=c)
        if charging:
            cx = (body[0] + body[2]) // 2
            cy = (body[1] + body[3]) // 2
            d.polygon([(cx + 2, cy - 7), (cx - 4, cy + 1), (cx, cy + 1),
                       (cx - 2, cy + 7), (cx + 4, cy - 1), (cx, cy - 1)],
                      fill=(255, 235, 60, 255), outline=(90, 70, 0, 255))

    half = size // 2
    m = status.get("mouse")
    k = status.get("keyboard")
    draw_battery(18, 3, 28, 24, m.battery if m else -1,
                 m.charging if m else False, m.full if m else False)
    draw_battery(18, half + 3, 28, 24, k.battery if k else -1,
                 k.charging if k else False, k.full if k else False)
    return img


def tooltip_text(status):
    def fmt(d, label):
        if d is None:
            return f"{label} 未发现"
        t = f"{label} {d.battery_text()}"
        if d.full:
            t += " (已充满)"
        elif d.charging:
            t += " (充电中)"
        return t
    m = status.get("mouse")
    k = status.get("keyboard")
    return f"{fmt(m, '鼠标')}  |  {fmt(k, '键盘')}  [电量小工具]"


# ---------------------------------------------------------------- 自启动

STARTUP_DIR = os.path.join(os.environ["APPDATA"],
                           r"Microsoft\Windows\Start Menu\Programs\Startup")
LNK_PATH = os.path.join(STARTUP_DIR, "键盘鼠标电量小工具.lnk")


def autostart_enabled():
    return os.path.exists(LNK_PATH)


def set_autostart(enable):
    if enable:
        script = os.path.join(APP_DIR, "battery_tool.py")
        ps = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
            f"'{LNK_PATH}');"
            f"$s.TargetPath='{PYTHONW}';"
            f"$s.Arguments='\"{script}\"';"
            f"$s.WorkingDirectory='{APP_DIR}';"
            "$s.Description='鼠标键盘电量托盘小工具';$s.Save()"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            if os.path.exists(LNK_PATH):
                os.remove(LNK_PATH)
        except Exception as e:
            log.warning("移除自启动失败: %s", e)
    return autostart_enabled()


# ---------------------------------------------------------------- 详情窗口

class DetailsWindow:
    """电量面板：懒加载——开机自启时不创建任何窗口，点托盘图标才弹出。"""

    def __init__(self, monitor):
        self.monitor = monitor
        self.queue = queue.Queue()
        self.cmds = queue.Queue()   # UI 命令队列：只在 tk 线程内执行，杜绝跨线程调用 tkinter
        self.win = None
        self.ready = threading.Event()
        self.thread = None

    def ensure_created(self):
        """首次调用 show() 时才创建 Tk 窗口（隐藏后由 show 弹出）。"""
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True,
                                           name="DetailsWindow")
            self.thread.start()
            self.ready.wait(5)

    def update(self):
        if self.win is not None:
            self.queue.put(self.monitor.get_status())

    def _run(self):
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        self.win = root
        root.title("鼠标键盘电量")
        root.geometry("660x230")
        root.attributes("-topmost", True)
        root.resizable(False, False)
        root.withdraw()   # 创建即隐藏，绝不随启动弹到桌面
        self.ready.set()

        frm = ttk.Frame(root, padding=14)
        frm.pack(fill="both", expand=True)

        cols = ("device", "connection", "battery", "charge", "updated")
        self.tree = ttk.Treeview(frm, columns=cols, show="headings", height=4)
        for cid, text, w in (("device", "设备", 200), ("connection", "连接", 80),
                             ("battery", "电量", 80), ("charge", "状态", 170),
                             ("updated", "更新时间", 100)):
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=w, anchor="center")
        self.tree.pack(fill="both", expand=True)

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="立即刷新", command=self.monitor.refresh_once).pack(side="left")
        ttk.Button(btns, text="MCHOSE 官网",
                   command=lambda: webbrowser.open("https://www.mchose.com.cn/#/connectDevice")).pack(side="left", padx=6)
        ttk.Button(btns, text="ATK Hub",
                   command=lambda: webbrowser.open("https://hub.atk.pro/")).pack(side="left")

        root.after(300, self._tick)
        root.protocol("WM_DELETE_WINDOW", self._hide)
        root.mainloop()

    def _hide(self):
        try:
            self.win.withdraw()
        except Exception:
            pass

    def show(self):
        self.ensure_created()
        # 通过命令队列把"弹窗"转交给 tk 线程执行（tkinter 线程不安全，严禁外部线程直调）
        self.cmds.put("show")

    def _tick(self):
        # 1) 处理 UI 命令（show 等）——在 tk 线程内安全执行
        try:
            while True:
                cmd = self.cmds.get_nowait()
                if cmd == "show":
                    self.win.deiconify()
                    self.win.lift()
                    self.win.focus_force()
        except queue.Empty:
            pass
        except Exception:
            pass
        # 2) 处理状态刷新
        try:
            while True:
                status = self.queue.get_nowait()
                for row in self.tree.get_children():
                    self.tree.delete(row)
                for kind, label in (("mouse", "🖱 鼠标"), ("keyboard", "⌨ 键盘")):
                    d = status.get(kind)
                    if d is None:
                        continue
                    updated = time.strftime("%H:%M:%S") if d.updated else "-"
                    self.tree.insert("", "end", values=(
                        f"{label} {d.name[:20]}", d.connection or "-", d.battery_text(),
                        d.state_text(),
                        updated))
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            self.win.after(1500, self._tick)
        except Exception:
            pass


# ---------------------------------------------------------------- 主程序

def main():
    if not acquire_single_instance():
        # 已有实例在运行：静默退出，不弹任何窗口
        return
    setup_logging()
    log.info("=== 鼠标键盘电量托盘小工具启动 ===")
    cfg = load_config()
    save_config(cfg)

    import pystray
    from PIL import Image

    monitor = BatteryMonitor(cfg)
    holder = {}

    def on_low_battery(kind, st):
        icon = holder.get("icon")
        if icon and st.battery >= 0:
            try:
                icon.notify(f"{st.name} 仅剩 {st.battery}%，请及时充电", "电量不足提醒")
            except Exception:
                pass

    monitor.on_low_battery = on_low_battery
    monitor.wake_event.set()

    def _on_kb_data():
        # 键盘响应/推送到达时：轮询进行中则不唤醒（该次轮询已处理此数据）；
        # 轮询间隙的主动推送则立即刷新一次
        if not monitor.poll_lock.locked():
            monitor.wake_event.set()

    KB_CHANNEL.on_data = _on_kb_data

    def on_no_devices():
        # 两个接收器都被拔掉：停止轮询并退出（看门狗在设备插回后会自动拉起）
        try:
            monitor.stop()
        except Exception:
            pass
        try:
            icon.stop()
        except Exception:
            pass

    monitor.on_no_devices = on_no_devices

    def update_icon(icon=None):
        icon = icon or holder.get("icon")
        if not icon:
            return
        st = monitor.get_status()
        try:
            icon.icon = make_icon_image(st)
            icon.title = tooltip_text(st)
        except Exception:
            pass
        if holder.get("window"):
            holder["window"].update()

    monitor.on_update = lambda: update_icon()

    def toggle_autostart(icon, item):
        new_state = not autostart_enabled()
        ok = set_autostart(new_state)
        log.info("开机自启 -> %s (%s)", new_state, ok)
        icon.update_menu()

    def on_exit(icon, item):
        log.info("退出")
        monitor.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("打开电量面板", lambda: holder["window"].show(), default=True),
        pystray.MenuItem("立即刷新", lambda: monitor.refresh_once()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda item: "开机自启 ✔" if autostart_enabled() else "开机自启",
                         toggle_autostart),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("MCHOSE 官网", lambda: webbrowser.open("https://www.mchose.com.cn/#/connectDevice")),
        pystray.MenuItem("ATK Hub", lambda: webbrowser.open("https://hub.atk.pro/")),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出", on_exit),
    )

    icon = pystray.Icon("battery_tool", Image.new("RGBA", (64, 64), (0, 0, 0, 0)),
                        "电量小工具启动中...", menu)
    holder["icon"] = icon
    holder["window"] = DetailsWindow(monitor)

    monitor.start()
    monitor.refresh_once()

    def setup(icon_):
        icon_.visible = True
        update_icon(icon_)

    try:
        icon.run(setup)
    except Exception as e:
        log.exception("托盘运行异常: %s", e)


if __name__ == "__main__":
    main()
