#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NEU 校园网托盘 (NEUTray) — 东北大学校园网托盘小程序

功能:
  - 托盘图标实时显示「已用流量」(Srun 门户 /cgi-bin/rad_user_info)
  - 冷启动自动登录校园网 (ipgw.neu.edu.cn Srun 门户 + pass.neu.edu.cn CAS 统一身份认证)
  - 掉线自动重连 / 幽灵会话自动重建 / WiFi 自动连接 (netsh, 可配 SSID)
  - 开机自启 (HKCU Run 注册表项)
  - 纯 Python 标准库, 无第三方依赖 (urllib / ctypes / tkinter / winreg)

协议参考 (公开实现, 本文件为独立实现):
  - 7aaauTools/neu-login (GPL-3.0) — 认证链路分析
  - neucn/ipgw — 东北大学校园网关客户端

合规: 仅供使用者本人账号的自动登录与个人使用, 禁止用于攻击或滥用校园网。

用法:
  pythonw neu_tray.py                     # 正常启动 (托盘)
  python neu_tray.py --selftest           # 离线自检 (无 GUI)
  python neu_tray.py --status             # 命令行查询在线状态/流量
  python neu_tray.py --login -u 学号 -p 密码 [--save]   # 命令行登录测试
"""

import base64
import hashlib
import json
import os
import queue
import re
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

__version__ = "1.4.2"  # 1.4.2: 免流首拉失败(开机早于校园登录)改 60s 快速重试; 1.4.1: 免流数据源/仪表盘链接切至 NEU1(v6), 控制台免流卡片已用优先; 1.4.0: 免流快捷开关

IS_WIN = os.name == "nt"
if not IS_WIN:
    print("本程序仅支持 Windows (托盘图标/注册表自启)", file=sys.stderr)
    sys.exit(1)

import ctypes
from ctypes import wintypes
import winreg  # noqa: E402

# ============================================================
# 路径与配置
# ============================================================

APP_NAME = "NEUTray"
# NEUTRAY_HOME: 便携模式数据目录覆盖(默认 %APPDATA%\NEUTray)
APP_DIR = (os.environ.get("NEUTRAY_HOME")
           or os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME))
try:
    os.makedirs(APP_DIR, exist_ok=True)
except OSError:
    APP_DIR = os.path.join(tempfile.gettempdir(), APP_NAME)
    os.makedirs(APP_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_PATH = os.path.join(APP_DIR, "neu_tray.log")
ICON_DIR = APP_DIR

DEFAULT_CONFIG = {
    "username": "",
    "password": "",
    "ssid": "NEU",              # 自动连接的 WiFi 名; 置空禁用
    "wifi_enabled": True,       # 掉线时尝试 netsh wlan connect
    "poll_boot": 3,             # 冷启动/尚未连上过时的快速重试间隔(秒)
    "poll_online": 900,         # 在线保活轮询间隔(秒, 连上之后的低频巡查)
    "poll_offline": 15,         # 离线重连间隔(秒, 曾连上后掉线)
    "poll_down": 10,            # 门户不可达重试间隔(秒, 曾连上之后)
    "auto_kick": False,         # 登录被拒(设备超限)时自动踢除全部在线设备后重试
    "autostart": True,
}

_log_lock = threading.Lock()


def log(msg):
    line = "{} {}".format(time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with _log_lock:
        try:
            try:
                size = os.path.getsize(LOG_PATH)
            except OSError:
                size = 0
            if size > 512 * 1024:
                old = LOG_PATH + ".old"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(LOG_PATH, old)
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            cfg.update(stored)
    except (OSError, ValueError):
        pass
    cfg["password"] = _dpapi_unprotect(cfg.get("password", ""))
    return cfg


def save_config(cfg):
    data = dict(cfg)
    data["password"] = _dpapi_protect(cfg.get("password", ""))
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


# ============================================================
# DPAPI 保护密码 (crypt32, CRYPTPROTECT_UI_FORBIDDEN)
# ============================================================

class _CRYPT_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint), ("pbData", ctypes.c_void_p)]


def _dpapi_call(data, protect):
    if not data:
        return ""
    buf = ctypes.create_string_buffer(data, len(data))  # 保持引用至调用结束
    blob_in = _CRYPT_BLOB(len(data), ctypes.cast(buf, ctypes.c_void_p).value)
    blob_out = _CRYPT_BLOB()
    crypt32 = ctypes.windll.crypt32
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), "NEUTray",
                                      None, None, None, 0x1, ctypes.byref(blob_out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None,
                                        None, None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI call failed")
    raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(blob_out.pbData))
    return raw


def _dpapi_protect(password):
    if not password or password.startswith("dpapi:"):
        return password
    try:
        raw = _dpapi_call(password.encode("utf-8"), protect=True)
        return "dpapi:" + base64.b64encode(raw).decode("ascii")
    except Exception:
        return password  # 兜底: 明文 (本机用户目录)


def _dpapi_unprotect(stored):
    if not stored or not stored.startswith("dpapi:"):
        return stored
    try:
        raw = base64.b64decode(stored[6:])
        out = _dpapi_call(raw, protect=False)
        return out.decode("utf-8")
    except Exception:
        log("[!] DPAPI 解密失败, 视为未配置密码")
        return ""


# ============================================================
# RSA PKCS#1 v1.5 (纯实现) + SPKI 解析
# ============================================================

# 内置公钥 (学校轮换密钥时自动从 login_neu.js 在线刷新)
PUBKEY_B64 = ("MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAnjA28DLKXZzxbKmo9/1WkVLf1mr+wtL"
              "XLXt6sC4WiBCtsbzF5ewm7ARZeAdS3iZtqlYPn6IcUoOw42H8nAK/tfFcIb6dZ1K0atn0U39oWCGPz"
              "YuKtLJeMuNZiDXVuAXtojrckOjLW9B3gUnaNGLuIx0fYe66l0o9WjU2cGLNZQfiIxs2h00z1EA9I"
              "dSnVxiVQWSD+lsP3JZXh2TT287la4Y4603SQNKTK/QvXfcmccwTEd1IW6HwGxD6QrkInBiHisKW"
              "xmveN7UDSaQRZ/J97G0YC32pD38WT53izXeK0p/kU/X37VP555um1wVWFvPIuc9I7gMP1+hq5a+X"
              "6c++tQIDAQAB")

RSA_KEY_LOCK = threading.Lock()
RSA_KEY_CACHE = None


def _read_der_len(der, i):
    b = der[i]
    i += 1
    if b < 0x80:
        return b, i
    n = b & 0x7F
    return int.from_bytes(der[i:i + n], "big"), i + n


def parse_spki(b64key):
    """解析 SubjectPublicKeyInfo DER, 返回 (n, e)"""
    der = base64.b64decode(b64key)
    i = 0
    if der[i] != 0x30:
        raise ValueError("bad SPKI")
    _, i = _read_der_len(der, i + 1)
    if der[i] != 0x30:
        raise ValueError("bad AlgId")
    l, i = _read_der_len(der, i + 1)
    i += l
    if der[i] != 0x03:
        raise ValueError("bad BIT STRING")
    _, i = _read_der_len(der, i + 1)
    i += 1
    if der[i] != 0x30:
        raise ValueError("bad RSAPublicKey")
    _, i = _read_der_len(der, i + 1)
    if der[i] != 0x02:
        raise ValueError("bad n")
    l, i = _read_der_len(der, i + 1)
    n = int.from_bytes(der[i:i + l], "big")
    i += l
    if der[i] != 0x02:
        raise ValueError("bad e")
    l, i = _read_der_len(der, i + 1)
    e = int.from_bytes(der[i:i + l], "big")
    return n, e


def rsa_pkcs1v15_encrypt(n, e, data):
    k = (n.bit_length() + 7) // 8
    if len(data) > k - 11:
        raise ValueError("plaintext too long for RSA key")
    ps = bytearray()
    while len(ps) < k - len(data) - 3:
        b = os.urandom(1)[0]
        if b:
            ps.append(b)
    em = b"\x00\x02" + bytes(ps) + b"\x00" + data
    m = int.from_bytes(em, "big")
    return pow(m, e, n).to_bytes(k, "big")


def get_rsa_key(refresh=False):
    global RSA_KEY_CACHE
    with RSA_KEY_LOCK:
        if not refresh and RSA_KEY_CACHE:
            return RSA_KEY_CACHE
        if refresh:
            code, body, _ = http_fetch(CAS_LOGIN_JS, timeout=12)
            m = re.search(r'publicKeyStr\s*=\s*"([A-Za-z0-9+/=]+)"', body)
            if not m:
                raise RuntimeError("未能从 login_neu.js 提取公钥")
            RSA_KEY_CACHE = parse_spki(m.group(1))
            log("[i] 已在线刷新 CAS 公钥 ({}bit)".format(RSA_KEY_CACHE[0].bit_length()))
            return RSA_KEY_CACHE
        RSA_KEY_CACHE = parse_spki(PUBKEY_B64)
        return RSA_KEY_CACHE


# ============================================================
# 校园网客户端 (Srun 门户 + CAS 统一身份认证)
# ============================================================

PORTAL = "http://ipgw.neu.edu.cn"
CAS_LOGIN_JS = "https://pass.neu.edu.cn/tpass/comm/neu/js/login_neu.js"
AC_ID_DEFAULT = 15  # 用户门户链接 srun_portal_pc?ac_id=15&theme=pro 实证
AC_ID_LOCK = threading.Lock()
AC_ID_DETECTED = None
_ACID_PREWARM = threading.Event()


def prewarm_acid():
    """后台预热 ac_id 检测: 登录链最多等 1.2s, 未完成就用默认值(15, 实证可用)先行"""
    def _job():
        try:
            detect_ac_id()
        except Exception:
            pass
        _ACID_PREWARM.set()
    threading.Thread(target=_job, daemon=True).start()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _make_opener(verify=True):
    import http.cookiejar as cj_mod
    cj = cj_mod.CookieJar()
    # ProxyHandler({}) 强制直连: 校园网流量不能走系统代理/Clash, 劫持探测才准确
    handlers = [urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(cj),
                _NoRedirect()]
    if not verify:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def http_fetch(url, data=None, timeout=12, referer=None, verify=True, opener=None):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    if referer:
        headers["Referer"] = referer
    if isinstance(data, str):
        data = data.encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        op = opener or _make_opener(verify)
        with op.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace"), dict(e.headers)


def _is_ssl_cert_error(exc):
    msg = str(exc)
    reason = getattr(exc, "reason", None)
    return isinstance(reason, ssl.SSLError) or "CERTIFICATE" in msg or "SSL" in msg


def _cur_acid():
    with AC_ID_LOCK:
        return AC_ID_DETECTED or AC_ID_DEFAULT


def detect_ac_id():
    """从 AC 劫持 URL 提取本网段真实 ac_id (默认 16)"""
    try:
        code, body, headers = http_fetch("http://connect.rom.miui.com/generate_204", timeout=6)
    except Exception:
        return None
    if code == 204 and not body:
        return _cur_acid()
    text = body + " " + headers.get("Location", "")
    for marker in ("ac_id=", "index_"):
        m = re.search(marker + r"(\d+)", text)
        if m:
            val = int(m.group(1))
            with AC_ID_LOCK:
                global AC_ID_DETECTED
                changed = val != AC_ID_DETECTED
                AC_ID_DETECTED = val
            if changed:
                log("[i] 检测到本网段 AC 编号: {} (默认 {})".format(val, AC_ID_DEFAULT))
            return val
    return None


def query_status(timeout=5):
    """查询在线状态与用量; 返回 dict(online=True: 含 username/ip/login_ts/usage_bytes/...)"""
    try:
        _, body, _ = http_fetch(PORTAL + "/cgi-bin/rad_user_info", timeout=timeout)
    except Exception as e:
        return {"online": False, "error": "portal_unreachable", "detail": str(e)}
    if not body or "not_online" in body or body.startswith(","):
        return {"online": False, "error": "not_online"}
    f = body.split(",")
    if len(f) < 10:
        return {"online": False, "error": "bad_payload"}
    try:
        usage = int(f[6]) if f[6].isdigit() else 0
        if not usage:
            usage = (int(f[3]) if f[3].isdigit() else 0) + (int(f[4]) if f[4].isdigit() else 0)
        login_ts = int(f[1]) if f[1].isdigit() else 0
        return {
            "online": True,
            "username": f[0],
            "login_ts": login_ts,
            "login_time": time.strftime("%Y-%m-%d %H:%M", time.localtime(login_ts)) if login_ts else "?",
            "ip": f[8],
            "usage_bytes": usage,          # f[6] = 累计已用流量(门户口径)
            "session_bytes": (int(f[3]) if f[3].isdigit() else 0) + (int(f[4]) if f[4].isdigit() else 0),
            "raw": body,
        }
    except (ValueError, IndexError):
        return {"online": False, "error": "parse_failed"}


def probe_internet(timeout=5):
    """真实联网探测: 'ok' | 'hijacked'(幽灵会话) | 'unknown'"""
    for url in ("http://www.baidu.com/", "http://connect.rom.miui.com/generate_204"):
        try:
            code, body, headers = http_fetch(url, timeout=timeout)
        except Exception:
            continue
        loc = headers.get("Location", "")
        if "202.118.1.87" in loc or "srun_portal" in loc or "neu.edu.cn" in loc:
            return "hijacked"
        if "top.self.location.href" in body or "202.118.1.87" in body:
            return "hijacked"
        if code == 204 or (code == 200 and headers.get("Date")):
            return "ok"
    return "unknown"


def fix_service_url(redirect):
    """CAS service 参数追加 ac_id (缺失时只建 radius 记录, AC 不放行 → 幽灵会话)"""
    basic, sep, service_enc = redirect.rpartition("service=")
    if not sep or not service_enc:
        return redirect
    service = urllib.parse.unquote(service_enc)
    if "ac_id=" in service:
        return redirect
    service += ("&" if "?" in service else "?") + "ac_id={}".format(_cur_acid())
    return basic + "service=" + urllib.parse.quote(service, safe="")


def _cas_login(username, password, service_url, n, e, opener=None):
    """CAS 认证, 成功返回 (ticket_url, None)

    opener: 同一会话贯穿 GET→POST。CAS 的 lt 绑定服务端会话, 丢 Cookie 会被
    踢回登录页, 曾被误判为「用户名或密码错误」。
    """
    code, body, _ = http_fetch(service_url, referer=service_url, opener=opener)
    m = re.search(r'name="lt" value="(.+?)"', body)
    if not m:
        title = re.search(r"<title>(.+?)</title>", body)
        return None, "CAS 页面无 lt 令牌 (HTTP {}, title={})".format(
            code, title.group(1) if title else "?")
    lt = m.group(1)
    if not username.isascii() or not password.isascii():
        return None, "凭据含非ASCII字符"
    cipher = base64.b64encode(rsa_pkcs1v15_encrypt(n, e, (username + password).encode())).decode()
    form = urllib.parse.urlencode({
        "rsa": cipher, "ul": str(len(username)), "pl": str(len(password)),
        "lt": lt, "execution": "e1s1", "_eventId": "submit",
        "t_un": "", "t_pd": "", "t_c": "",
    })
    code, body, headers = http_fetch(service_url, data=form, referer=service_url, opener=opener)
    if code == 500:
        return None, "__KEY_ROTATED__"
    if code in (301, 302, 303, 307):
        location = headers.get("Location", "")
        if "ticket" in location:
            return location, None
        if "logout" in location or "login" in location:
            return None, "用户名或密码错误"
        return None, "CAS 跳转未携带 ticket: {}".format(location[:80])
    title = re.search(r"<title>(.+?)</title>", body)
    title = title.group(1) if title else ""
    err = (re.search(r'id="errormsg"[^>]*>\s*([^<]{2,80})', body)
           or re.search(r'class="[^"]*error[^"]*"[^>]*>\s*([^<]{2,80})', body))
    if not err:
        m2 = re.search(r"(用户名或密码错误|密码错误|密码不正确|认证失败|验证码错误|已被锁|锁定|冻结)", body)
        if m2:
            err = m2
    if err:
        return None, "CAS 拒绝: {}".format(err.group(1).strip())
    if "统一身份认证" in title:
        snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))[:120]
        return None, "CAS 表单重渲染(凭据错误/lt失效/需验证码): {}".format(snippet)
    if title == "智慧东大":
        return None, "账号需要重置密码"
    if title == "系统提示":
        return None, "账号被封禁或受限"
    return None, "CAS 登录失败 (HTTP {}, title={})".format(code, title)


def do_login(username, password, skip_preflight=False):
    """完整登录链: 状态检查(幽灵检测) → SSO → CAS(RSA) → ticket 校验 → 放行确认

    skip_preflight: 调用方刚确认过「门户可达但不在线」时置 True,
    省一次状态查询往返 (冷启动提速)。

    返回 (ok, msg)
    """
    if not skip_preflight:
        st = query_status()
        if st.get("online") and (not username or st.get("username") == username):
            probe = probe_internet()
            if probe == "ok":
                return True, "已在线: {} (IP {})".format(st["username"], st["ip"])
            if probe == "hijacked":
                log("[!] 幽灵会话(账面在线但流量被劫持), 注销重建...")
                try:
                    do_logout()
                except Exception as exc:
                    log("[!] 注销失败: {}".format(exc))

    if AC_ID_DETECTED is None and not _ACID_PREWARM.wait(1.2):
        pass  # 预热未完成: 用默认 ac_id(15)先行, 不阻塞登录链
    op = _make_opener()  # 登录链共用同一 CookieJar (lt 绑定 CAS 会话)
    code, body, _ = http_fetch(PORTAL + "/v1/srun_portal_sso?ac_id={}&theme=pro".format(_cur_acid()),
                               opener=op)
    try:
        sso = json.loads(body)
    except ValueError:
        return False, "门户响应异常: {}".format(body[:80])
    redirect = sso.get("Redirect")
    if not redirect:
        return False, "获取 SSO 入口失败: {}".format(sso.get("message", sso))
    redirect = fix_service_url(redirect)

    n, e = get_rsa_key()
    ticket_url, err = _cas_login(username, password, redirect, n, e, opener=op)
    if err == "__KEY_ROTATED__":
        log("[!] 服务端解密失败, 公钥可能已轮换, 在线刷新重试...")
        try:
            n, e = get_rsa_key(refresh=True)
        except Exception as ex:
            return False, "公钥更新失败: {}".format(ex)
        ticket_url, err = _cas_login(username, password, redirect, n, e, opener=op)
    if err and not ticket_url:
        return False, err if not err.startswith("__") else "公钥轮换后仍解密失败"

    # ticket 回门户校验 + 访问成功页完成 AC 放行
    parsed = urllib.parse.urlparse(ticket_url)
    http_fetch(PORTAL + "/v1/srun_portal_sso?{}".format(parsed.query), opener=op)
    try:
        http_fetch(PORTAL + "/srun_portal_success?ac_id={}".format(_cur_acid()), opener=op)
    except Exception:
        pass

    for _ in range(8):  # 网关放行可能有延迟, 轮询确认 (0.5s 步进, 总窗 4s)
        st = query_status()
        if st.get("online"):
            probe = probe_internet()
            if probe == "hijacked":
                return False, "会话已建立但流量仍被劫持(幽灵会话, 巡检将自动重建)"
            return True, "登录成功: {} (IP {})".format(st["username"], st["ip"])
        time.sleep(0.5)
    return False, "ticket 校验后仍未在线 (检查账号是否超3设备限制/欠费)"


def cas_check_password(username, password):
    """仅验证统一身份认证凭据: 走 SSO→CAS(RSA) 拿到 ticket 即止, 不兑换、不动当前在线会话.

    返回 (ok, msg)
    """
    if not username or not password:
        return False, "请先填写学号和密码"
    try:
        detect_ac_id()
        op = _make_opener()
        code, body, _ = http_fetch(PORTAL + "/v1/srun_portal_sso?ac_id={}&theme=pro".format(_cur_acid()),
                                   opener=op)
        sso = json.loads(body)
        redirect = sso.get("Redirect")
        if not redirect:
            return False, "获取 SSO 入口失败: {}".format(sso.get("message", sso))
        redirect = fix_service_url(redirect)
        n, e = get_rsa_key()
        ticket_url, err = _cas_login(username, password, redirect, n, e, opener=op)
        if err == "__KEY_ROTATED__":
            n, e = get_rsa_key(refresh=True)
            ticket_url, err = _cas_login(username, password, redirect, n, e, opener=op)
        if err and not ticket_url:
            return False, err if not err.startswith("__") else "公钥轮换后仍解密失败"
        return True, "统一身份认证接受该密码 (未兑换票据, 不影响当前连接)"
    except Exception as exc:
        return False, "测试失败: {}".format(exc)


def do_logout():
    st = query_status()
    if not st.get("online"):
        return "当前不在线"
    params = urllib.parse.urlencode({
        "callback": "srun", "action": "logout", "ip": st["ip"], "username": st["username"],
        "time": int(time.time() * 1000), "ac_id": _cur_acid(),
    })
    _, body, _ = http_fetch(PORTAL + "/cgi-bin/srun_portal?{}".format(params))
    text = body.strip()
    if text.startswith("srun("):
        text = text[5:-1]
    try:
        r = json.loads(text)
        return "已注销" if r.get("error") == "ok" else "注销响应: {}".format(r.get("error"))
    except ValueError:
        return "已注销"


def list_devices(username, password):
    params = urllib.parse.urlencode({
        "user_name": username,
        "password": hashlib.md5(password.encode()).hexdigest(),
    })
    _, body, _ = http_fetch(PORTAL + "/v1/srun_portal_online?{}".format(params))
    try:
        return json.loads(body)
    except ValueError:
        return {"error": "响应异常: {}".format(body[:120])}


def kick_device(username, password, ip):
    t = str(int(time.time()))
    sign = hashlib.sha1((t + username + ip + "1" + t).encode()).hexdigest()
    params = urllib.parse.urlencode({
        "callback": "srun", "ip": ip, "username": username,
        "time": t, "unbind": 1, "sign": sign,
    })
    _, body, _ = http_fetch(PORTAL + "/cgi-bin/rad_user_dm?{}".format(params))
    text = body.strip()
    if text.startswith("srun("):
        text = text[5:-1]
    try:
        return json.loads(text)
    except ValueError:
        return {"error": "响应异常: {}".format(text[:120])}


# ============================================================
# WiFi 自动连接 (netsh, 仅 Windows)
# ============================================================

_wifi_last_try = 0.0
_wifi_lock = threading.Lock()


FREEFLOW_API = os.environ.get("NEUTRAY_FREEFLOW_API", "").strip()


def query_freeflow(timeout=4):
    """可选：查询自定义免流记账后端用量（通过环境变量 NEUTRAY_FREEFLOW_API 配置）。成功返回 dict, 未配置或失败返回 None"""
    if not FREEFLOW_API:
        return None
    try:
        code, body, _ = http_fetch(FREEFLOW_API, timeout=timeout)  # 返回 (code, body, headers)
        if code != 200 or not body:
            return None
        d = json.loads(body if isinstance(body, str) else body.decode("utf-8", "replace"))
        used = (d.get("totals") or {}).get("used_bytes")
        if used is None:
            return None
        return {"used": int(used),
                "quota": int(d.get("server_monthly_quota_bytes") or 0),
                "remain": int(d.get("server_monthly_remaining_bytes") or 0),
                "month": str(d.get("traffic_month") or "")}
    except Exception:
        return None


def wifi_auto_connect(ssid):
    """未连到目标 SSID 时尝试 netsh wlan connect; 60秒内最多尝试一次"""
    global _wifi_last_try
    if not ssid:
        return None
    with _wifi_lock:
        now = time.time()
        if now - _wifi_last_try < 60:
            return None
        _wifi_last_try = now
    try:
        flags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        r = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                           text=True, timeout=10, creationflags=flags)
        cur = ""
        for line in (r.stdout or "").splitlines():
            m = re.search(r"\bSSID\s*[:：]\s*(\S.+)", line)
            if m and "BSSID" not in line:
                cur = m.group(1).strip()
        if cur == ssid:
            return None  # 已连接
        r2 = subprocess.run(["netsh", "wlan", "connect", "name=" + ssid], capture_output=True,
                            text=True, timeout=15, creationflags=flags)
        out = (r2.stdout or r2.stderr or "").strip().splitlines()
        msg = out[0] if out else "已发起连接"
        log("[i] WiFi 自动连接 [{}]: 当前={} → {}".format(ssid, cur or "无", msg))
        return msg
    except Exception as exc:
        log("[!] WiFi 自动连接失败: {}".format(exc))
        return None


def wifi_auto_connect_async(ssid):
    """netsh 在 WLAN 初始化期可能耗时数秒: 后台执行, 不拖慢巡检周期"""
    threading.Thread(target=wifi_auto_connect, args=(ssid,), daemon=True).start()


# ============================================================
# 图标生成 (运行时画, 无外部资源)
# ============================================================

STATE_COLORS = {
    "online": (46, 204, 113),      # 绿
    "offline": (231, 76, 60),      # 红
    "logging": (241, 196, 15),     # 黄
    "unconfigured": (149, 165, 166),  # 灰
}


def build_ico_bytes(size, rgb):
    """生成 32bit BGRA + alpha 抗锯齿圆盘的 ICO 文件字节"""
    r, g, b = rgb
    center = (size - 1) / 2.0
    radius = size / 2.0 - 1.0
    rows = []
    for y in range(size - 1, -1, -1):  # bottom-up
        row = bytearray()
        for x in range(size):
            dx, dy = x - center, y - center
            dist = (dx * dx + dy * dy) ** 0.5
            alpha = max(0.0, min(1.0, radius - dist + 0.5))
            a = int(alpha * 255)
            row += struct.pack("<BBBB", b, g, r, a)
        rows.append(bytes(row))
    xor = b"".join(rows)
    and_stride = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (and_stride * size)
    bmp_header = struct.pack(
        "<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(xor) + len(and_mask), 0, 0, 0, 0)
    img = bmp_header + xor + and_mask
    ico = struct.pack("<HHH", 0, 1, 1)
    ico += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(img), 22)
    ico += img
    return ico


def ensure_icons():
    paths = {}
    for state, rgb in STATE_COLORS.items():
        p = os.path.join(ICON_DIR, "icon_{}.ico".format(state))
        try:
            size = os.path.getsize(p)
            ok = size > 0
        except OSError:
            ok = False
        if not ok:
            # 多尺寸合包: 16/32/48
            imgs = []
            entries = []
            offset = 6 + 16 * 3
            for s in (16, 32, 48):
                ico = build_ico_bytes(s, rgb)
                img = ico[22:]
                entries.append(struct.pack(
                    "<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(img), offset))
                imgs.append(img)
                offset += len(img)
            data = struct.pack("<HHH", 0, 1, 3) + b"".join(entries) + b"".join(imgs)
            try:
                with open(p, "wb") as fh:
                    fh.write(data)
            except OSError:
                p2 = os.path.join(tempfile.gettempdir(), "neutray_icon_{}.ico".format(state))
                try:
                    with open(p2, "wb") as fh:
                        fh.write(data)
                    p = p2
                except OSError:
                    paths[state] = None
                    continue
        paths[state] = p
    return paths


# ============================================================
# 开机自启 (HKCU Run)
# ============================================================

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = APP_NAME


def current_pythonw():
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.basename(exe).lower() == "python.exe" and os.path.exists(pyw):
        return pyw  # 注册自启用无窗口解释器
    return exe


def autostart_command(script_path):
    return '"{}" "{}"'.format(current_pythonw(), script_path)


def get_autostart():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            val, _ = winreg.QueryValueEx(k, RUN_VALUE)
            return val
    except OSError:
        return None


def set_autostart(enabled, script_path=None):
    if enabled:
        script_path = script_path or os.path.abspath(__file__)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, autostart_command(script_path))
        log("[i] 开机自启已开启: {}".format(autostart_command(script_path)))
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, RUN_VALUE)
            log("[i] 开机自启已关闭")
        except FileNotFoundError:
            pass


# ============================================================
# 托盘 GUI (ctypes)
# ============================================================

WM_APP_TRAY = 0x8000 + 1     # Shell_NotifyIcon 回调
WM_APP_UPDATE = 0x8000 + 2   # worker → UI 状态更新
WM_TASKBARCREATED = 0

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_STATE, NIF_INFO = 1, 2, 4, 8, 0x10
NIIF_INFO, NIIF_WARNING, NIIF_ERROR = 1, 2, 3

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
SM_CXSMICON = 49

MF_STRING, MF_SEPARATOR, MF_CHECKED, MF_GRAYED = 0x0, 0x800, 0x8, 0x1
MF_OWNERDRAW = 0x100
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80
WM_MEASUREITEM, WM_DRAWITEM = 0x2C, 0x2B
ODT_MENU, ODS_SELECTED, ODS_DISABLED = 1, 0x1, 0x4
DT_SINGLELINE, DT_VCENTER = 0x20, 0x4
MENU_ITEM_W, MENU_ITEM_H = 220, 30  # owner-draw 每项像素尺寸(125%缩放下约 11pt 字)
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40

ID_EXIT = 1000
ID_LOGIN_NOW = 1001
ID_REFRESH = 1002
ID_STATUS = 1003
ID_SETTINGS = 1004
ID_CONSOLE = 1008
ID_AUTOSTART = 1005
ID_LOGOUT = 1006
ID_FREEFLOW = 1009   # 免流快捷开关

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint,
                             wintypes.WPARAM, wintypes.LPARAM)


class _NIDUnion(ctypes.Union):
    _fields_ = [("uTimeout", ctypes.c_uint), ("uVersion", ctypes.c_uint)]


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("hWnd", wintypes.HWND),
        ("uID", ctypes.c_uint),
        ("uFlags", ctypes.c_uint),
        ("uCallbackMessage", ctypes.c_uint),
        ("hIcon", wintypes.HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", ctypes.c_uint),
        ("dwStateMask", ctypes.c_uint),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", ctypes.c_uint),      # union: uTimeout / uVersion
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", ctypes.c_uint),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("message", ctypes.c_uint),
        ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
        ("time", ctypes.c_uint), ("pt", wintypes.POINT),
    ]


class MEASUREITEMSTRUCT(ctypes.Structure):
    _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT),
                ("itemID", wintypes.UINT), ("itemWidth", wintypes.UINT),
                ("itemHeight", wintypes.UINT), ("itemData", ctypes.c_size_t)]


class DRAWITEMSTRUCT(ctypes.Structure):
    _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT),
                ("itemID", wintypes.UINT), ("itemAction", wintypes.UINT),
                ("itemState", wintypes.UINT), ("hwndItem", wintypes.HWND),
                ("hDC", wintypes.HDC), ("rcItem", wintypes.RECT),
                ("itemData", ctypes.c_size_t)]


def fmt_bytes(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "?"
    if n >= 1024 ** 3:
        return "{:.2f} GB".format(n / 1024 ** 3)
    if n >= 1024 ** 2:
        return "{:.1f} MB".format(n / 1024 ** 2)
    return "{} KB".format(n // 1024)


class TrayApp:
    """主线程持有: 隐藏窗口 + 托盘图标 + 消息循环; 状态由 worker 线程更新"""

    def __init__(self, cfg, worker):
        self.cfg = cfg
        self.worker = worker
        self.hwnd = None
        self.hicons = {}
        self.current_state = None
        self.icon_paths = ensure_icons()
        self.dialog_open = {"settings": None, "status": None}  # Popen 或 None
        self._menu_strs = []  # owner-draw 项的持久字符串缓冲(菜单存指针, 必须活到菜单销毁)
        g = ctypes.windll.gdi32  # 绘制用 GDI 原型块共用(windll 缓存同一实例, 原型全程有效)
        g.CreateFontW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.LPCWSTR]
        g.CreateFontW.restype = wintypes.HFONT  # 句柄防 32 位截断
        self._menu_font = g.CreateFontW(
            -17, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Microsoft YaHei UI")
        self._proc = ctypes.windll.user32
        self._shell_notify = ctypes.windll.shell32.Shell_NotifyIconW
        self.nid = NOTIFYICONDATAW()
        # 菜单/托盘 API 原型加固 (x64 安全 + 文本传参显式化)
        u = self._proc
        u.CreatePopupMenu.argtypes = []
        u.CreatePopupMenu.restype = wintypes.HMENU
        u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        u.AppendMenuW.restype = wintypes.BOOL
        u.DestroyMenu.argtypes = [wintypes.HMENU]
        u.DestroyMenu.restype = wintypes.BOOL
        u.GetMenuItemCount.argtypes = [wintypes.HMENU]
        u.GetMenuItemCount.restype = ctypes.c_int
        u.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]
        u.GetMenuStringW.restype = ctypes.c_int
        u.TrackPopupMenuEx.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_long, ctypes.c_long,
                                       wintypes.HWND, ctypes.c_void_p]
        u.TrackPopupMenuEx.restype = wintypes.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        # owner-draw 绘制用原型 (2026-10-19 实锤): 结构体取出的 hDC/HGDIOBJ 是 64 位
        # int, 无原型直传会被按 32 位 c_int 转换 —— 句柄高位一置位即
        # OverflowError("int too long to convert"), 整项绘制失败 = 空白菜单,
        # 且随句柄数值时好时坏(悬停偶现文字)。全部按句柄类型声明后彻底根治。
        # 注意: FillRect/DrawTextW 虽然收 HDC 但在 user32, 其余在 gdi32。
        u.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        u.FillRect.restype = ctypes.c_int
        u.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                                ctypes.POINTER(wintypes.RECT), wintypes.UINT]
        u.DrawTextW.restype = ctypes.c_int
        # 剩余 5 个 gdi32 绘制 API —— 上次只保护了 user32 的 FillRect/DrawTextW,
        # 这 5 个仍裸奔: SetBkMode(di.hDC,1) 是首个爆点(argument 1: OverflowError),
        # 菜单项只剩色块没有文字。全部按句柄类型声明后根治。
        g.CreateSolidBrush.argtypes = [wintypes.COLORREF]
        g.CreateSolidBrush.restype = wintypes.HBRUSH
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL
        g.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        g.SetBkMode.restype = ctypes.c_int
        g.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        g.SetTextColor.restype = wintypes.COLORREF
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ

    # ---- 窗口与图标 ----

    def run(self):
        global WM_TASKBARCREATED
        user32 = self._proc
        # DPI 感知: unaware 进程的弹出菜单在高缩放屏(≥125%, Win11)可能整块空白
        try:
            if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass
        self.wndproc_ref = WNDPROC(self._wndproc)
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self.wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, wintypes.LPCWSTR(32512))
        wc.lpszClassName = "NEUTrayWnd"
        ctypes.windll.user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            0, "NEUTrayWnd", "NEUTray", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW failed")

        WM_TASKBARCREATED = user32.RegisterWindowMessageW("TaskbarCreated")

        size = user32.GetSystemMetrics(SM_CXSMICON)
        for state, path in self.icon_paths.items():
            h = user32.LoadImageW(None, path, IMAGE_ICON, size, size,
                                  LR_LOADFROMFILE | LR_DEFAULTSIZE)
            self.hicons[state] = h

        self._add_icon()
        self._apply_state()
        log("[i] 托盘已启动 v{} (PID {})".format(__version__, os.getpid()))
        msg = MSG()
        lpmsg = ctypes.byref(msg)
        while user32.GetMessageW(lpmsg, None, 0, 0) > 0:
            user32.TranslateMessage(lpmsg)
            user32.DispatchMessageW(lpmsg)
        self._del_icon()

    def _add_icon(self):
        self.nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self.nid.hWnd = self.hwnd
        self.nid.uID = 1
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.uCallbackMessage = WM_APP_TRAY
        self.nid.hIcon = self.hicons.get("unconfigured")
        self._shell_notify(NIM_ADD, ctypes.byref(self.nid), 0)

    def _del_icon(self):
        self._shell_notify(NIM_DELETE, ctypes.byref(self.nid), 0)

    def _apply_state(self):
        st = self.worker.snapshot()
        state = st.get("state", "unconfigured")
        if state not in self.hicons:
            state = "unconfigured"
        self.nid.uFlags = NIF_ICON | NIF_TIP
        self.nid.hIcon = self.hicons.get(state)
        self.nid.szTip = st.get("tooltip", APP_NAME)[:127]
        self._shell_notify(NIM_MODIFY, ctypes.byref(self.nid), 0)
        balloon = None
        while True:
            b = self.worker.take_balloon()
            if b is None:
                break
            balloon = b  # 只弹最后一条, 排队期间多条合并
        if balloon:
            self._balloon(balloon.get("title", APP_NAME), balloon.get("text", ""),
                          balloon.get("flags", NIIF_INFO))

    def _balloon(self, title, text, flags=NIIF_INFO):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_INFO
        nid.szInfo = (text or "")[:255]
        nid.szInfoTitle = (title or APP_NAME)[:63]
        nid.dwInfoFlags = flags
        self._shell_notify(NIM_MODIFY, ctypes.byref(nid), 0)

    # ---- 消息处理 ----

    def _wndproc(self, hwnd, msg, wparam, lparam):
        user32 = self._proc
        if msg == WM_TASKBARCREATED and WM_TASKBARCREATED:
            log("[i] explorer 重启, 重建托盘图标")
            self._add_icon()
            self._apply_state()
            return 0
        if msg == WM_APP_UPDATE:
            self._apply_state()
            return 0
        if msg == WM_APP_TRAY:
            ev = lparam & 0xFFFF
            if ev == WM_RBUTTONUP:
                self._show_menu()
            elif ev == WM_LBUTTONUP:
                self._open_status()
            return 0
        if msg == WM_MEASUREITEM and wparam == 0:
            mi = ctypes.cast(lparam, ctypes.POINTER(MEASUREITEMSTRUCT)).contents
            mi.itemWidth, mi.itemHeight = MENU_ITEM_W, MENU_ITEM_H
            return 1
        if msg == WM_DRAWITEM:
            try:
                di = ctypes.cast(lparam, ctypes.POINTER(DRAWITEMSTRUCT)).contents
                self._draw_menu_item(di)
            except Exception as exc:
                log("[!] 菜单项绘制异常: {}".format(exc))
            return 1
        if msg == WM_DESTROY:
            self._del_icon()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        """右键菜单: 仅 Win32 (DPI 感知已开)。

        Tk 菜单已移除: tcl86t.dll 在本机会 native panic(0x80000003)拖垮整个进程,
        常驻进程不允许引入 Tk —— 对话框一律走独立子进程。"""
        self._show_menu_win32()

    def _menu_actions(self, cmd):
        if cmd == ID_EXIT:
            log("[i] 用户退出")
            self._proc.DestroyWindow(self.hwnd)
        elif cmd == ID_LOGIN_NOW:
            self.worker.request("login")
        elif cmd == ID_REFRESH:
            self.worker.request("refresh")
        elif cmd == ID_STATUS:
            self._open_status()
        elif cmd == ID_SETTINGS:
            self._open_settings()
        elif cmd == ID_CONSOLE:
            webbrowser.open("http://127.0.0.1:{}".format(CONSOLE_PORT))
        elif cmd == ID_AUTOSTART:
            new = not self.cfg.get("autostart")
            self.cfg["autostart"] = new
            try:
                set_autostart(new)
            except Exception as exc:
                log("[!] 自启设置失败: {}".format(exc))
        elif cmd == ID_LOGOUT:
            self.worker.request("logout")
        elif cmd == ID_FREEFLOW:
            self.worker.request("freeflow_toggle")

    def _draw_menu_item(self, di):
        """owner-draw 菜单项: 系统菜单文字路径在本机渲染空白, 自绘绕开(字体/颜色全掌控)"""
        u, g = self._proc, ctypes.windll.gdi32
        label = ctypes.cast(ctypes.c_void_p(di.itemData), ctypes.c_wchar_p).value or ""
        rc = di.rcItem
        sel = bool(di.itemState & ODS_SELECTED)
        dis = bool(di.itemState & ODS_DISABLED)
        brush = g.CreateSolidBrush(0x00D77800 if sel else 0x00FFFFFF)  # COLORREF=BGR
        rc2 = wintypes.RECT(rc.left, rc.top, rc.right, rc.bottom)
        u.FillRect(di.hDC, ctypes.byref(rc2), brush)
        g.DeleteObject(brush)
        g.SetBkMode(di.hDC, 1)  # TRANSPARENT
        g.SetTextColor(di.hDC, 0x00FFFFFF if sel else (0x00A0A0A0 if dis else 0x00000000))
        old = g.SelectObject(di.hDC, self._menu_font)
        rc2.left += 14
        u.DrawTextW(di.hDC, label, -1, ctypes.byref(rc2), DT_SINGLELINE | DT_VCENTER)
        g.SelectObject(di.hDC, old)

    def _show_menu_win32(self):
        user32 = self._proc
        st = self.worker.snapshot()
        menu = user32.CreatePopupMenu()
        state = st.get("state", "unconfigured")
        self._menu_strs = []  # 重置: 旧菜单已销毁, 缓冲可回收

        def add_item(cmd_id, label, extra=0):
            buf = ctypes.create_unicode_buffer(label)
            self._menu_strs.append(buf)
            user32.AppendMenuW(menu, MF_OWNERDRAW | MF_STRING | extra, cmd_id,
                               ctypes.cast(buf, wintypes.LPCWSTR))

        login_label = "立即登录" if state in ("unconfigured", "offline") else "立即重连"
        add_item(ID_LOGIN_NOW, login_label)
        add_item(ID_REFRESH, "刷新流量")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        add_item(ID_STATUS, "状态详情...")
        add_item(ID_SETTINGS, "设置...")
        add_item(ID_CONSOLE, "控制台...")
        add_item(ID_AUTOSTART, ("✓ " if self.cfg.get("autostart") else "") + "开机自启")
        add_item(ID_FREEFLOW, "免流: 开 (点击关闭)" if st.get("freeflow_on", True) else "免流: 关 (点击开启)")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        add_item(ID_LOGOUT, "注销下线", MF_GRAYED if not st.get("online") else 0)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        add_item(ID_EXIT, "退出")
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenuEx(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                      pt.x, pt.y, self.hwnd, None)
        user32.DestroyMenu(menu)
        self._menu_strs = []
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        self._menu_actions(cmd)

    def _spawn_dialog(self, name, mode):
        """在独立子进程(pythonw)里开 Tk 对话框 —— Tk 崩溃不波及常驻托盘进程。"""
        p = self.dialog_open.get(name)
        if p is not None and p.poll() is None:
            return
        exe = current_pythonw()
        script = os.path.abspath(sys.argv[0])
        try:
            self.dialog_open[name] = subprocess.Popen([exe, script, "--dialog", mode])
        except Exception as exc:
            log("[!] 无法打开{}窗口: {}".format(name, exc))
            return

        def watch():
            proc = self.dialog_open.get(name)
            if proc is None:
                return
            proc.wait()
            if name == "settings":
                try:
                    self.cfg.update(load_config())  # 共享 dict, worker 同步可见
                    log("[i] 配置已从设置窗口同步")
                except Exception as exc:
                    log("[!] 配置同步失败: {}".format(exc))
                self.worker.request("login")

        threading.Thread(target=watch, daemon=True).start()

    def _open_status(self):
        self._spawn_dialog("status", "status")

    def _open_settings(self):
        self._spawn_dialog("settings", "settings")


# ============================================================
# tkinter 对话框
# ============================================================

def _tk_root():
    import tkinter as tk
    root = tk.Tk()
    root.title("NEU 校园网托盘")
    root.attributes("-topmost", True)
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass
    return root, tk


def settings_window(app=None):
    """设置窗口 (由托盘以独立子进程 --dialog settings 启动; 自读自存配置)"""
    from tkinter import ttk, messagebox
    cfg = load_config()
    root, tk = _tk_root()
    root.title("NEU 校园网托盘 - 设置")
    frm = ttk.Frame(root, padding=12)
    frm.pack(fill="both", expand=True)
    root.resizable(False, False)

    var_user = tk.StringVar(value=cfg.get("username", ""))
    var_pwd = tk.StringVar(value=cfg.get("password", ""))
    var_ssid = tk.StringVar(value=cfg.get("ssid", ""))
    var_wifi = tk.BooleanVar(value=cfg.get("wifi_enabled", True))
    var_kick = tk.BooleanVar(value=cfg.get("auto_kick", False))
    var_auto = tk.BooleanVar(value=cfg.get("autostart", True))

    def row(i, label, widget):
        ttk.Label(frm, text=label).grid(row=i, column=0, sticky="e", padx=(0, 8), pady=4)
        widget.grid(row=i, column=1, sticky="we", pady=4)

    row(0, "学号 (统一身份认证)", ttk.Entry(frm, textvariable=var_user, width=32))
    e_pwd = ttk.Entry(frm, textvariable=var_pwd, width=32, show="•")
    row(1, "密码", e_pwd)

    var_show = tk.BooleanVar(value=False)

    def toggle_show():
        e_pwd.config(show="" if var_show.get() else "•")

    ttk.Checkbutton(frm, text="显示密码明文 (防止输错)", variable=var_show,
                    command=toggle_show).grid(row=2, column=1, sticky="w", pady=2)
    row(3, "自动连接 WiFi (SSID)", ttk.Entry(frm, textvariable=var_ssid, width=32))
    ttk.Checkbutton(frm, text="掉线时自动连接该 WiFi (netsh)", variable=var_wifi).grid(
        row=4, column=1, sticky="w", pady=2)
    ttk.Checkbutton(frm, text="登录被拒(设备超限)时自动踢除全部在线设备后重试", variable=var_kick).grid(
        row=5, column=1, sticky="w", pady=2)
    ttk.Checkbutton(frm, text="开机自启动", variable=var_auto).grid(
        row=6, column=1, sticky="w", pady=2)

    def on_save():
        user = var_user.get().strip()
        pwd = var_pwd.get()
        if user and not pwd:
            messagebox.showwarning("NEU 校园网托盘", "请填写密码", parent=root)
            return
        cfg["username"] = user
        cfg["password"] = pwd
        cfg["ssid"] = var_ssid.get().strip()
        cfg["wifi_enabled"] = var_wifi.get()
        cfg["auto_kick"] = var_kick.get()
        cfg["autostart"] = var_auto.get()
        try:
            save_config(cfg)
            try:
                set_autostart(cfg["autostart"])
            except Exception as exc:
                log("[!] 自启设置失败: {}".format(exc))
            log("[i] 配置已保存 (学号={})".format(user or "未填"))
        except Exception as exc:
            messagebox.showerror("NEU 校园网托盘", "保存失败: {}".format(exc), parent=root)
            return
        root.destroy()
        # 保存后由托盘的 watch 线程同步配置并触发重连, 子进程无需 worker

    def on_test():
        user = var_user.get().strip()
        pwd = var_pwd.get()
        test_btn.config(state="disabled")

        def work():
            ok, msg = cas_check_password(user, pwd)

            def show():
                test_btn.config(state="normal")
                if ok:
                    messagebox.showinfo("测试登录", "✓ " + msg, parent=root)
                else:
                    messagebox.showwarning("测试登录", "✗ " + msg, parent=root)
            root.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    btns = ttk.Frame(frm)
    btns.grid(row=7, column=0, columnspan=2, pady=(10, 0))
    ttk.Button(btns, text="保存并连接", command=on_save).pack(side="left", padx=4)
    test_btn = ttk.Button(btns, text="测试登录", command=on_test)
    test_btn.pack(side="left", padx=4)
    ttk.Button(btns, text="取消", command=root.destroy).pack(side="left", padx=4)
    frm.columnconfigure(1, weight=1)
    root.update_idletasks()
    root.mainloop()


def status_window(app=None):
    """状态详情窗口 (独立子进程 --dialog status 运行; 自行查询门户, 不依赖托盘 worker)"""
    import tkinter as tk
    from tkinter import ttk
    root, _ = _tk_root()
    root.title("NEU 校园网托盘 - 状态详情")
    root.geometry("560x420")
    frm = ttk.Frame(root, padding=10)
    frm.pack(fill="both", expand=True)
    txt = tk.Text(frm, wrap="word", font=("Consolas", 10), state="disabled",
                  background="#101418", foreground="#d8e2ec")
    txt.pack(fill="both", expand=True)

    def login_async():
        cfg = load_config()
        user, pwd = cfg.get("username") or "", cfg.get("password") or ""
        if not user or not pwd:
            return

        def work():
            ok, msg = do_login(user, pwd)
            log("[{}] 状态窗手动登录: {}".format("+" if ok else "!", msg))

        threading.Thread(target=work, daemon=True).start()

    def refresh_text():
        try:
            info = query_status()
        except Exception as exc:
            info = {"online": False, "raw": "(查询异常: {})".format(exc)}
        try:
            net = probe_internet()
        except Exception:
            net = "unknown"
        lines = ["状态: {}".format("在线" if info.get("online") else "不在线/门户不可达"),
                 "联网探测: {}".format(net)]
        if info.get("online"):
            lines += [
                "学号: {}".format(info.get("username")),
                "IP: {}".format(info.get("ip")),
                "登录时间: {}".format(info.get("login_time")),
                "已用流量(累计, 门户口径): {}".format(fmt_bytes(info.get("usage_bytes"))),
                "本次会话流量: {}".format(fmt_bytes(info.get("session_bytes"))),
            ]
        lines += ["", "--- rad_user_info 原始数据 ---",
                  info.get("raw") or "(不在线/不可达)",
                  "", "--- 日志尾部 {} ---".format(LOG_PATH)]
        try:
            with open(LOG_PATH, encoding="utf-8", errors="replace") as fh:
                lines += fh.read().splitlines()[-12:]
        except OSError:
            lines.append("(无)")
        txt.configure(state="normal")
        txt.delete("1.0", "end")
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")
        root.after(5000, refresh_text)

    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(8, 0))
    ttk.Button(btns, text="刷新", command=refresh_text).pack(side="left", padx=3)
    ttk.Button(btns, text="立即登录", command=login_async).pack(side="left", padx=3)
    ttk.Button(btns, text="注销下线",
               command=lambda: threading.Thread(target=do_logout, daemon=True).start()).pack(side="left", padx=3)
    ttk.Button(btns, text="关闭", command=root.destroy).pack(side="right", padx=3)
    refresh_text()
    root.mainloop()


# ============================================================
# Worker 线程: 轮询 + 自动登录 + 幽灵自愈
# ============================================================

# ============================================================
# 免流快捷开关 (v1.4.0): 热切换 Clash 内核 TUN + 系统代理, 全程无重启
# 前提: Clash Verge Rev 已开 external-controller (verge.yaml enable_external_controller)
# 原理(已 E2E 实证 2026-11-07): PATCH /configs {"tun":{"enable":..}} 秒级重建/拆除 TUN;
#       系统代理走 HKCU 注册表 + wininet 刷新; 两者同切, 校园网认证由托盘登录链维持
# ============================================================

VERGE_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                         "io.github.clash-verge-rev.clash-verge-rev")
VERGE_RUNTIME = os.path.join(VERGE_DIR, "clash-verge.yaml")   # 运行时配置(含 controller 端口/secret)
VERGE_SETTINGS = os.path.join(VERGE_DIR, "verge.yaml")        # GUI 设置(持久化 tun 开关)
PROXY_REGKEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
PROXY_ADDR_DEFAULT = "127.0.0.1:7897"                         # Verge mixed-port (运行时配置实际值优先)
_last_proxy_addr = {"v": PROXY_ADDR_DEFAULT}
_ctl_cache = {"addr": None, "secret": None, "t": 0.0}


def _mihomo_ctl(refresh=False):
    """读运行时配置拿 external-controller 地址与 secret (30s 缓存)"""
    if not refresh and _ctl_cache["addr"] and time.time() - _ctl_cache["t"] < 30:
        return _ctl_cache["addr"], _ctl_cache["secret"]
    try:
        with open(VERGE_RUNTIME, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None, ""
    mp = re.search(r"(?m)^external-controller:\s*['\"]?([^'\"\s]+)", text)
    ms = re.search(r"(?m)^secret:\s*['\"]?([^'\"\s]+)", text)
    addr = mp.group(1).strip() if mp else None
    secret = ms.group(1).strip() if ms else ""
    _ctl_cache.update(addr=addr, secret=secret, t=time.time())
    return addr, secret


def _mihomo_req(method, payload=None, timeout=4):
    """GET /configs (payload=None) 或 PATCH /configs"""
    addr, secret = _mihomo_ctl()
    if not addr:
        raise RuntimeError("未找到 Clash 控制接口 (external-controller 未启用?)")
    url = "http://{}/configs".format(addr)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if secret:
        req.add_header("Authorization", "Bearer " + secret)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _wininet_refresh():
    wininet = ctypes.windll.wininet
    for opt in (39, 37):   # INTERNET_OPTION_SETTINGS_CHANGED / INTERNET_OPTION_REFRESH
        wininet.InternetSetOptionW(None, opt, None, 0)


def _set_sys_proxy(on):
    try:
        if not on:
            try:   # 关闭前记住原 ProxyServer, 开启时原样恢复
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PROXY_REGKEY) as rk:
                    val, _ = winreg.QueryValueEx(rk, "ProxyServer")
                    if val:
                        _last_proxy_addr["v"] = val
            except OSError:
                pass
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, PROXY_REGKEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1 if on else 0)
            if on:
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, _last_proxy_addr["v"])
    except OSError as exc:
        raise RuntimeError("系统代理注册表写入失败: {}".format(exc))
    _wininet_refresh()


def _sync_verge_setting(on):
    """把开关落进 verge.yaml(尽力而为): 防止内核/应用重启后 tun 状态回跳"""
    try:
        with open(VERGE_SETTINGS, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        new = re.sub(r"(?m)^enable_tun_mode:\s*\S+\s*$",
                     "enable_tun_mode: {}".format("true" if on else "false"), text, count=1)
        if new != text:
            with open(VERGE_SETTINGS, "w", encoding="utf-8") as fh:
                fh.write(new)
    except OSError:
        pass


def freeflow_state():
    """当前免流状态 (TUN 开启=免流开); 控制接口不可达时退回系统代理注册表"""
    try:
        tun = json.loads(_mihomo_req("GET")).get("tun", {}).get("enable")
        if tun is not None:
            return bool(tun), "controller:tun"
    except Exception:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PROXY_REGKEY) as k:
            val, _ = winreg.QueryValueEx(k, "ProxyEnable")
            return bool(val), "registry:proxy"
    except OSError:
        return True, "unknown(assume on)"


def set_freeflow(on):
    """热切换免流: TUN → 系统代理 → verge.yaml 同步; 返回结果描述"""
    msgs = []
    try:
        _mihomo_req("PATCH", {"tun": {"enable": bool(on)}})
        msgs.append("TUN已" + ("开启" if on else "关闭"))
    except Exception as exc:
        msgs.append("TUN切换失败({})".format(str(exc)[:80]))
    try:
        _set_sys_proxy(bool(on))
        msgs.append("系统代理已" + ("开启" if on else "关闭"))
    except Exception as exc:
        msgs.append("系统代理失败({})".format(str(exc)[:80]))
    _sync_verge_setting(bool(on))
    _ctl_cache["t"] = 0.0
    return "; ".join(msgs)


class Worker:
    def __init__(self, cfg, tray_post):
        self.cfg = cfg
        self._post = tray_post            # 回调: 向 UI 线程 PostMessage
        self._state = {
            "state": "unconfigured", "state_text": "初始化…", "tooltip": APP_NAME,
            "info": None, "last_result": "", "balloon": None,
        }
        try:
            self._state["freeflow_on"] = freeflow_state()[0]
        except Exception:
            self._state["freeflow_on"] = True
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._actions = queue.Queue()
        self._balloons = queue.Queue()
        self._ff = None        # 免流用量缓存 dict (query_freeflow)
        self._ff_last = 0.0
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._login_fail_n = 0
        self._ghost_fix_last = 0.0
        self._unconfigured_prompted = False
        self._ever_online = False   # 冷启动快速阶段标志: 首次连上后进入低频保活

    def start(self):
        self._thread.start()

    def snapshot(self):
        with self._lock:
            st = dict(self._state)
        ff = self._ff_line()
        if ff:
            tip = st.get("tooltip", "")
            lines = [ln for ln in tip.split("\n") if not ln.startswith("免流 ·")]
            st["tooltip"] = "\n".join(lines + [ff])
        return st

    def freeflow(self):
        return self._ff

    def _ff_line(self):
        d = self._ff
        if not d:
            return ""
        s = "免流 · 已用 {}".format(fmt_bytes(d["used"]))
        if d.get("quota"):
            s += " / 月配额 {}".format(fmt_bytes(d["quota"]))
        return s

    def _maybe_freeflow(self):
        """后台刷新免流用量 (15 分钟 TTL, 独立线程, 永不阻塞巡检/登录链)"""
        now = time.time()
        ttl = 900 if self._ff else 60  # 无数据(如开机首拉早于校园登录)时 60s 快速重试
        if now - self._ff_last < ttl:
            return
        self._ff_last = now

        def _job():
            d = query_freeflow()
            if d:
                changed = (self._ff is None or d["used"] != self._ff.get("used"))
                self._ff = d
                if changed:
                    log("[i] 免流用量: {} / 月配额 {} (账期 {})".format(
                        fmt_bytes(d["used"]), fmt_bytes(d["quota"]), d["month"]))
                try:
                    self._post()  # 触发托盘 tooltip 重绘
                except Exception:
                    pass

        threading.Thread(target=_job, daemon=True).start()

    def take_balloon(self):
        try:
            return self._balloons.get_nowait()
        except queue.Empty:
            return None

    def request(self, action):
        self._actions.put(action)
        self._wake.set()

    def _update(self, **kw):
        balloon = kw.pop("balloon", None)
        if balloon:
            self._balloons.put(balloon)
        with self._lock:
            self._state.update(kw)
        try:
            self._post()
        except Exception:
            pass

    def _loop(self):
        while True:
            action = None
            try:
                action = self._actions.get_nowait()
            except queue.Empty:
                pass
            try:
                interval = self._cycle(action)
            except Exception as exc:
                log("[!] 巡检异常: {}".format(exc))
                interval = 30
            t0 = time.monotonic()
            wait_s = max(1, interval)
            if self._ff is None:
                wait_s = min(wait_s, 60)  # 免流数据缺失: 缩短等待, 让下轮 _maybe_freeflow 尽快重试
            self._wake.wait(timeout=wait_s)
            self._wake.clear()
            if time.monotonic() - t0 > interval + 90:
                # 睡眠/休眠恢复(实际等待远超计划): 立即巡检, 不等下一个周期
                log("[i] 检测到系统唤醒, 立即巡检")
                continue

    def _cycle(self, action):
        cfg = self.cfg
        self._maybe_freeflow()
        if action == "logout":
            try:
                msg = do_logout()
                log("[i] 手动注销: {}".format(msg))
                self._update(last_result="注销: " + msg)
            except Exception as exc:
                log("[!] 注销失败: {}".format(exc))
            return 5

        if action == "freeflow_toggle":
            self._toggle_freeflow()
            return 5

        if action == "login":
            self._login_fail_n = 0  # 手动触发重置退避

        # 1) 查询门户状态 (冷启动未连上过: 快超时快速失败)
        st = query_status(timeout=3 if not self._ever_online else 5)
        portal_ok = "error" not in st or st.get("error") != "portal_unreachable"

        if st.get("online"):
            probe = probe_internet()
            ghost = probe == "hijacked"
            if not ghost:
                with self._lock:
                    prev = self._state["state"]
                    balloon = None
                    if prev != "online":
                        balloon = {"title": APP_NAME,
                                   "text": "已连接校园网 · 已用 {}".format(fmt_bytes(st["usage_bytes"])),
                                   "flags": NIIF_INFO}
                self._login_fail_n = 0
                self._ever_online = True
                upd = {
                    "state": "online",
                    "state_text": "在线",
                    "tooltip": "NEU校园网 · 已用 {}\n在线 · {} · {}\n学号 {}".format(
                        fmt_bytes(st["usage_bytes"]), st["ip"], st["login_time"], st["username"]),
                    "info": st,
                    "last_result": "在线 (探测: {})".format(probe),
                }
                if balloon:
                    upd["balloon"] = balloon
                self._update(**upd)
                log("[i] 在线: {} IP {} 已用 {}".format(
                    st["username"], st["ip"], fmt_bytes(st["usage_bytes"])))
                return cfg.get("poll_online", 900)

            # 幽灵会话 → 节流重建
            now = time.time()
            if now - self._ghost_fix_last > 600:
                self._ghost_fix_last = now
                log("[!] 幽灵会话, 注销重建...")
                try:
                    do_logout()
                except Exception as exc:
                    log("[!] 注销失败: {}".format(exc))
                if cfg.get("username") and cfg.get("password"):
                    ok, msg = do_login(cfg["username"], cfg["password"])
                    log("[{}] 幽灵重建: {}".format("+" if ok else "!", msg))
                    self._update(last_result="幽灵重建: " + msg)
                    if not ok:
                        self._update(state="offline", state_text="幽灵重建失败",
                                     tooltip="NEU校园网 · 幽灵重建失败\n" + msg,
                                     balloon={"title": APP_NAME, "text": "幽灵会话重建失败: " + msg,
                                              "flags": NIIF_WARNING})
                        return cfg.get("poll_offline", 15)
                self._update(state="offline", state_text="幽灵会话修复中",
                             tooltip="NEU校园网 · 幽灵会话修复中")
                return cfg.get("poll_offline", 15)
            return cfg.get("poll_offline", 15)

        # 2) 不在线
        if not portal_ok:
            detail = st.get("detail", "")
            if cfg.get("wifi_enabled") and cfg.get("ssid"):
                wifi_auto_connect_async(cfg["ssid"])
            with self._lock:
                prev = self._state["state"]
                balloon = ({"title": APP_NAME, "text": "校园网门户不可达(冷启动/断网), 自动重试中…",
                            "flags": NIIF_WARNING} if prev == "online" else None)
            upd = {"state": "offline", "state_text": "门户不可达(重试中)",
                   "tooltip": "NEU校园网 · 门户不可达\n冷启动/断网, 自动重试…",
                   "info": st, "last_result": "门户不可达: " + detail[:80]}
            if balloon:
                upd["balloon"] = balloon
            self._update(**upd)
            if self._ever_online:
                log("[i] 门户不可达, {} 秒后重试".format(cfg.get("poll_down", 10)))
                return cfg.get("poll_down", 10)
            log("[i] 门户不可达(冷启动), {} 秒后快速重试".format(cfg.get("poll_boot", 1)))
            return cfg.get("poll_boot", 1)

        # 门户可达但不在线 → 尝试登录
        if not cfg.get("username") or not cfg.get("password"):
            upd = {"state": "unconfigured", "state_text": "未配置账号",
                   "tooltip": "NEU校园网 · 未配置\n右键托盘 → 设置, 填写学号密码",
                   "info": st, "last_result": "门户可达, 但未配置账号"}
            with self._lock:
                first = not self._unconfigured_prompted
                self._unconfigured_prompted = True
            if first:
                upd["balloon"] = {"title": APP_NAME,
                                  "text": "尚未配置账号: 右键托盘图标 → 设置, 填写学号密码后自动登录",
                                  "flags": NIIF_WARNING}
            self._update(**upd)
            log("[i] 门户可达但未配置账号, 等待设置")
            return 20

        self._update(state="logging", state_text="自动登录中…",
                     tooltip="NEU校园网 · 自动登录中…", info=st)
        _base = cfg.get("poll_boot", 1) if not self._ever_online else cfg.get("poll_offline", 15)
        backoff = min(600, _base * (2 ** min(self._login_fail_n, 6)))
        if self._login_fail_n > 0:
            log("[i] 登录退避中, 等待 {} 秒后重试 (连续失败 {} 次)".format(backoff, self._login_fail_n))
            self._update(last_result="登录退避 {}s (连续失败 {} 次)".format(backoff, self._login_fail_n))
            return backoff

        ok, msg = do_login(cfg["username"], cfg["password"], skip_preflight=True)
        log("[{}] 自动登录: {}".format("+" if ok else "!", msg))
        if ok:
            self._login_fail_n = 0
            st2 = query_status()
            self._update(state="online", state_text="在线",
                         balloon={"title": APP_NAME,
                                  "text": "自动登录成功 · 已用 {}".format(
                                      fmt_bytes(st2.get("usage_bytes", 0))),
                                  "flags": NIIF_INFO},
                         last_result="登录: " + msg)
            if st2.get("online"):
                self._update(info=st2, tooltip="NEU校园网 · 已用 {}\n在线 · {} · {}\n学号 {}".format(
                    fmt_bytes(st2["usage_bytes"]), st2["ip"], st2["login_time"], st2["username"]))
            return 5

        self._login_fail_n += 1
        # 设备超限且开启自动踢
        if cfg.get("auto_kick") and ("E2620" in msg or "设备" in msg or "超" in msg):
            try:
                r = list_devices(cfg["username"], cfg["password"])
                devs = r.get("data") or []
                log("[i] 设备超限, 自动踢除 {} 台在线设备...".format(len(devs)))
                for d in devs:
                    kr = kick_device(cfg["username"], cfg["password"], d.get("ip"))
                    log("[i] 踢 {}: {}".format(d.get("ip"), kr))
                if devs:
                    ok, msg = do_login(cfg["username"], cfg["password"])
                    log("[{}] 踢后重试登录: {}".format("+" if ok else "!", msg))
                    if ok:
                        self._login_fail_n = 0
                        st2 = query_status()
                        self._update(state="online", state_text="在线", last_result="登录: " + msg,
                                     balloon={"title": APP_NAME, "text": "自动登录成功(踢设备后)",
                                              "flags": NIIF_INFO})
                        if st2.get("online"):
                            self._update(info=st2, tooltip="NEU校园网 · 已用 {}\n在线 · {} · {}".format(
                                fmt_bytes(st2["usage_bytes"]), st2["ip"], st2["login_time"]))
                        return 5
            except Exception as exc:
                log("[!] 自动踢设备失败: {}".format(exc))

        self._update(state="offline", state_text="自动登录失败",
                     tooltip="NEU校园网 · 登录失败\n{}".format(msg[:100]),
                     info=st,
                     last_result="登录失败: " + msg,
                     balloon={"title": APP_NAME, "text": "自动登录失败: {}\n将自动重试".format(msg[:200]),
                              "flags": NIIF_ERROR})
        return min(600, _base * (2 ** min(self._login_fail_n, 6)))

    def _toggle_freeflow(self):
        with self._lock:
            cur = bool(self._state.get("freeflow_on", True))
        target = not cur
        try:
            msg = set_freeflow(target)
        except Exception as exc:
            log("[!] 免流开关失败: {}".format(exc))
            self._update(last_result="免流开关失败: {}".format(str(exc)[:120]),
                         balloon={"title": APP_NAME,
                                  "text": "免流开关失败: {}".format(str(exc)[:150]),
                                  "flags": NIIF_ERROR})
            return
        log("[{}] 免流{}: {}".format("+" if target else "!", "开启" if target else "关闭", msg))
        self._update(freeflow_on=target,
                     last_result="免流已{} ({})".format("开启" if target else "关闭", msg),
                     balloon={"title": APP_NAME,
                              "text": "免流已{}\n{}".format("开启" if target else "关闭", msg),
                              "flags": NIIF_INFO if target else NIIF_WARNING})


# ============================================================
# 自检 / 命令行
# ============================================================

def self_test():
    print("[*] NEUTray 自检 v{}".format(__version__))
    ok = True
    try:
        paths = ensure_icons()
        sizes = {s: os.path.getsize(p) for s, p in paths.items()}
        print("    1. 图标生成: OK {}".format(sizes))
    except Exception as exc:
        ok = False
        print("    1. 图标生成: 失败 {}".format(exc))
    try:
        n, e = get_rsa_key()
        cipher = rsa_pkcs1v15_encrypt(n, e, b"selftest")
        assert len(cipher) == 256
        print("    2. RSA 加密: OK ({}bit, e={})".format(n.bit_length(), e))
    except Exception as exc:
        ok = False
        print("    2. RSA 加密: 失败 {}".format(exc))
    try:
        prot = _dpapi_protect("test-pwd")
        back = _dpapi_unprotect(prot)
        assert back == "test-pwd" and prot.startswith("dpapi:")
        print("    3. DPAPI 密码保护: OK")
    except Exception as exc:
        ok = False
        print("    3. DPAPI 密码保护: 失败 {}".format(exc))
    try:
        cmd = get_autostart()
        print("    4. 自启注册表: {}".format("已配置: " + cmd if cmd else "未配置"))
    except Exception as exc:
        print("    4. 自启注册表: 读取失败 {}".format(exc))
    try:
        st = query_status()
        if st.get("online"):
            print("    5. 门户状态: 在线 {} IP {} 已用 {}".format(
                st["username"], st["ip"], fmt_bytes(st["usage_bytes"])))
        else:
            print("    5. 门户状态: 不在线 ({})".format(st.get("error", "?")))
    except Exception as exc:
        print("    5. 门户状态: 查询失败 {}".format(exc))
    try:
        on, detail = freeflow_state()
        print("    6. 免流开关: {} ({})".format("开" if on else "关", detail))
    except Exception as exc:
        print("    6. 免流开关: 查询失败 {}".format(exc))
    print("[{}] 自检{}".format("+" if ok else "!", "通过" if ok else "存在异常"))
    return ok


def cli_status():
    st = query_status()
    if st.get("online"):
        print("[+] 在线: {}  IP: {}  登录: {}".format(st["username"], st["ip"], st["login_time"]))
        print("    已用流量(累计): {}".format(fmt_bytes(st["usage_bytes"])))
        print("    本次会话: {}".format(fmt_bytes(st["session_bytes"])))
        return 0
    print("[-] 不在线 ({})".format(st.get("error", "?")))
    return 1


# ============================================================
# 本机控制台 (浏览器统一入口, http://127.0.0.1:8799, 仅本机可达)
# ============================================================

CONSOLE_PORT = 8799

LAUNCH_URLS = {
    "dash": os.environ.get("NEUTRAY_DASH_URL", "").strip(),
    "nimrelay": os.environ.get("NEUTRAY_NIMRELAY_URL", "http://127.0.0.1:8790/health").strip(),
    "biller": os.environ.get("NEUTRAY_BILLER_URL", "http://127.0.0.1:8787/").strip(),
}
LAUNCH_APPS = {
    "clash": [os.environ.get("NEUTRAY_CLASH_EXE", "clash-verge.exe")],
    "im_ws": [r"C:\Windows\explorer.exe", os.environ.get("NEUTRAY_WS1", os.path.expanduser("~"))],
    "ds1_ws": [r"C:\Windows\explorer.exe", os.environ.get("NEUTRAY_WS2", os.path.expanduser("~"))],
}

_svc_cache = {"t": 0.0, "data": {}}
_dsh_cache = {"t": 0.0, "port": None}


def _probe(url, timeout=1.0):
    try:
        code, _, _ = http_fetch(url, timeout=timeout)
        return code < 500
    except Exception:
        return False


def _dsh_gui_port():
    """探测 DeepSeek Harness Web GUI 端口(重启会变): tasklist 找 PID → netstat 找本机监听端口"""
    flags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq DeepSeek Harness.exe",
                            "/FO", "CSV", "/NH"], capture_output=True, text=True,
                           timeout=5, creationflags=flags)
        pids = set(re.findall(r'"DeepSeek Harness\.exe","(\d+)"', r.stdout or ""))
        if not pids:
            return None
        r2 = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True,
                            timeout=5, creationflags=flags)
        ports = []
        for line in (r2.stdout or "").splitlines():
            if "LISTENING" not in line:
                continue
            parts = line.split()
            if len(parts) >= 4 and parts[-1] in pids and parts[1].startswith("127.0.0.1:"):
                try:
                    ports.append(int(parts[1].rsplit(":", 1)[1]))
                except ValueError:
                    pass
        return min(ports) if ports else None
    except Exception:
        return None


_CONSOLE_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NEU 控制台</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box;margin:0}
body{font-family:"Microsoft YaHei UI",system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px}
h1{font-size:20px;margin-bottom:4px}
.sub{color:#64748b;font-size:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;max-width:1080px;margin-top:18px}
.card{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:16px}
.card h2{font-size:14px;color:#94a3b8;margin-bottom:12px;display:flex;align-items:center;gap:8px}
.big{font-size:30px;font-weight:700;color:#38bdf8;margin:2px 0 6px}
.meta{font-size:12px;color:#94a3b8;line-height:1.7}
.dot{width:9px;height:9px;border-radius:50%;background:#64748b;display:inline-block}
.dot.on{background:#22c55e}.dot.off{background:#ef4444}
.btn{display:inline-block;background:#334155;color:#e2e8f0;border:0;border-radius:8px;padding:7px 13px;font-size:13px;cursor:pointer;text-decoration:none;margin:3px 4px 0 0;font-family:inherit}
.btn:hover{background:#475569}.btn.warn{background:#7f1d1d}.btn.warn:hover{background:#991b1b}
a.item{display:flex;justify-content:space-between;align-items:center;padding:8px 2px;color:#e2e8f0;text-decoration:none;font-size:13px;border-bottom:1px solid #334155}
a.item:last-child{border-bottom:0}
a.item:hover{color:#38bdf8}
#msg{position:fixed;left:24px;bottom:20px;background:#1e293b;border:1px solid #334155;border-radius:8px;padding:8px 14px;font-size:12px;color:#94a3b8;opacity:0;transition:.3s}
#msg.show{opacity:1}
</style></head><body>
<h1>NEU 控制台 <span id="ver" class="sub"></span></h1>
<div class="sub">本机统一入口 · 状态 5 秒自动刷新 · 仅 127.0.0.1 可达</div>
<div class="grid">
<div class="card">
  <h2><span id="dot1" class="dot"></span>校园网 · NEUTray</h2>
  <div class="big" id="usage">--</div>
  <div class="meta" id="meta">加载中…</div>
  <div style="margin-top:10px">
    <button class="btn" onclick="cmd('login')">立即重连</button>
    <button class="btn" onclick="cmd('refresh')">刷新流量</button>
    <button class="btn warn" onclick="cmd('logout')">注销下线</button>
    <button class="btn" onclick="dlg('settings')">设置</button>
    <button class="btn" onclick="dlg('status')">状态详情</button>
    <button class="btn" id="asbtn" onclick="cmd('autostart')">开机自启: --</button>
  </div>
</div>
<div class="card">
  <h2><span id="dot2" class="dot"></span>免流系统（可选扩展）</h2>
  <div class="big" id="ffu" style="font-size:24px;color:#22d3ee">--</div>
  <div class="meta" id="ffm">免流数据加载中…</div>
  <button class="btn" id="ffbtn" onclick="cmd('freeflow_toggle')">免流开关: --</button>
  <a class="item" style="margin-top:10px" href="/open?name=dash" target="_blank">免流仪表盘 <span>→</span></a>
</div>
<div class="card">
  <h2>本机服务</h2>
  <a class="item" href="/open?name=nimrelay" target="_blank"><span><span id="dot3" class="dot"></span> NIMRelay 中转</span> <span>→</span></a>
  <a class="item" href="/open?name=biller" target="_blank"><span><span id="dot4" class="dot"></span> Biller 面板</span> <span>→</span></a>
  <a class="item" href="#" onclick="launch('clash');return false"><span>Clash Verge</span> <span>启动 →</span></a>
</div>
<div class="card">
  <h2>AI 工作台</h2>
  <a class="item" id="dshlink" href="#" target="_blank"><span>DSH Web 工作台</span> <span id="dshport" class="meta"></span></a>
  <a class="item" href="#" onclick="launch('im_ws');return false"><span>工作区 1</span> <span>打开 →</span></a>
  <a class="item" href="#" onclick="launch('ds1_ws');return false"><span>工作区 2</span> <span>打开 →</span></a>
</div>
</div>
<div id="msg"></div>
<script>
function msg(t){var m=document.getElementById('msg');m.textContent=t;m.classList.add('show');setTimeout(function(){m.classList.remove('show')},2500)}
async function cmd(n){try{var j=await(await fetch('/cmd?name='+n)).json();msg(j.msg||('完成'+(j.autostart!==undefined?' (自启:'+(j.autostart?'开':'关')+')':'')));ref()}catch(e){msg('失败: '+e)}}
function dlg(n){fetch('/dialog?name='+n).then(function(r){return r.json()}).then(function(j){msg(j.ok?'窗口已打开':'失败')}).catch(function(e){msg('失败: '+e)})}
function launch(n){fetch('/launch?name='+n).then(function(r){return r.json()}).then(function(j){msg(j.ok?'已启动':'失败: '+(j.msg||''))}).catch(function(e){msg('失败: '+e)})}
function fmt(b){if(b==null)return'--';var u=['B','KB','MB','GB','TB'];var i=0;while(b>=1024&&i<4){b/=1024;i++}return b.toFixed(2)+' '+u[i]}
async function ref(){try{var j=await(await fetch('/api/status')).json();
document.getElementById('ver').textContent='v'+j.version;
document.getElementById('usage').textContent=fmt(j.usage_bytes);
document.getElementById('meta').innerHTML=(j.state_text||'--')+(j.ip?' · '+j.ip:'')+(j.username?' · 学号 '+j.username:'');
document.getElementById('dot1').className='dot '+(j.state==='online'?'on':'off');
document.getElementById('asbtn').textContent='开机自启: '+(j.autostart?'开':'关');
document.getElementById('dot2').className='dot '+(j.services.dash?'on':'off');
document.getElementById('dot3').className='dot '+(j.services.nimrelay?'on':'off');
document.getElementById('dot4').className='dot '+(j.services.biller?'on':'off');
document.getElementById('ffbtn').textContent='免流开关: '+(j.freeflow_on?'开 (点击关)':'关 (点击开)');
if(j.freeflow){document.getElementById('ffu').textContent=fmt(j.freeflow.used);
document.getElementById('ffm').textContent='已用 '+fmt(j.freeflow.used)+' / 配额 '+fmt(j.freeflow.quota)+' · 剩余 '+fmt(j.freeflow.remain)+(j.freeflow.month?' · 账期 '+j.freeflow.month:'');}
else{document.getElementById('ffm').textContent='免流数据暂不可达'}
if(j.dsh_port){document.getElementById('dshlink').href='http://127.0.0.1:'+j.dsh_port;document.getElementById('dshport').textContent=':'+j.dsh_port}else{document.getElementById('dshport').textContent='未检测到'}
}catch(e){}}
setInterval(ref,5000);ref();
</script></body></html>"""


def make_console_server(worker, app):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            path = urllib.parse.urlparse(self.path).path
            try:
                if path == "/":
                    body = _CONSOLE_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif path == "/api/status":
                    self._json(self._status())
                elif path == "/open":
                    url = LAUNCH_URLS.get((q.get("name") or [""])[0])
                    if url:
                        self.send_response(302)
                        self.send_header("Location", url)
                        self.end_headers()
                    else:
                        self._json({"ok": False, "msg": "未知目标"}, 404)
                elif path == "/launch":
                    argv = LAUNCH_APPS.get((q.get("name") or [""])[0])
                    if not argv:
                        self._json({"ok": False, "msg": "未知程序"}, 404)
                        return
                    flags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
                    subprocess.Popen(argv, creationflags=flags)
                    self._json({"ok": True})
                elif path == "/dialog":
                    name = (q.get("name") or [""])[0]
                    if name in ("settings", "status"):
                        app._spawn_dialog(name, name)
                        self._json({"ok": True})
                    else:
                        self._json({"ok": False, "msg": "未知对话框"}, 404)
                elif path == "/cmd":
                    name = (q.get("name") or [""])[0]
                    if name in ("login", "refresh", "logout", "freeflow_toggle"):
                        worker.request(name)
                        self._json({"ok": True, "msg": "已触发: " + name})
                    elif name == "autostart":
                        new = not app.cfg.get("autostart")
                        app.cfg["autostart"] = new
                        try:
                            set_autostart(new)
                            self._json({"ok": True, "autostart": new})
                        except Exception as exc:
                            self._json({"ok": False, "msg": str(exc)})
                    else:
                        self._json({"ok": False, "msg": "未知命令"}, 404)
                else:
                    self._json({"ok": False}, 404)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                try:
                    self._json({"ok": False, "msg": str(exc)}, 500)
                except Exception:
                    pass

        def _status(self):
            st = worker.snapshot()
            info = st.get("info") or {}
            cfg = app.cfg
            now = time.time()
            if now - _svc_cache["t"] > 15:
                _svc_cache["t"] = now
                _svc_cache["data"] = {
                    "nimrelay": _probe("http://127.0.0.1:8790/health"),
                    "biller": _probe("http://127.0.0.1:8787/"),
                    "dash": _probe(LAUNCH_URLS["dash"], 1.5),
                }
            if now - _dsh_cache["t"] > 120:
                _dsh_cache["t"] = now
                _dsh_cache["port"] = _dsh_gui_port()
            return {
                "version": __version__,
                "state": st.get("state"),
                "state_text": st.get("state_text"),
                "online": st.get("state") == "online",
                "usage_bytes": info.get("usage_bytes"),
                "ip": info.get("ip"),
                "username": info.get("username"),
                "autostart": bool(cfg.get("autostart")),
                "freeflow": worker.freeflow(),
                "freeflow_on": st.get("freeflow_on", True),
                "services": dict(_svc_cache["data"]),
                "dsh_port": _dsh_cache["port"],
            }

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    return Server(("127.0.0.1", CONSOLE_PORT), Handler)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = sys.argv[1:]
    if "--selftest" in args:
        sys.exit(0 if self_test() else 1)
    if "--status" in args:
        sys.exit(cli_status())
    if "--dialog" in args:
        i = args.index("--dialog")
        mode = args[i + 1] if len(args) > i + 1 else ""
        if mode == "settings":
            settings_window()
        elif mode == "status":
            status_window()
        else:
            print("未知对话框: {}".format(mode), file=sys.stderr)
        sys.exit(0)
    username = password = None
    save = "--save" in args
    if "--login" in args:
        i = args.index("--login")
        username = args[i + 1] if len(args) > i + 1 else None
        password = args[i + 2] if len(args) > i + 2 else None
        if not username or not password:
            print("用法: --login 学号 密码 [--save]")
            sys.exit(2)
        ok, msg = do_login(username, password)
        print("[{}] {}".format("+" if ok else "!", msg))
        if save:
            cfg = load_config()
            cfg["username"], cfg["password"] = username, password
            save_config(cfg)
            print("[i] 凭据已保存")
        sys.exit(0 if ok else 1)

    # ---- 托盘模式 ----
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\NEUTray.SingleInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        print("NEUTray 已在运行", file=sys.stderr)
        sys.exit(0)

    cfg = load_config()
    log("[i] NEUTray 启动 v{} (配置: {})".format(__version__, CONFIG_PATH))

    def tray_post():
        if tray and tray.hwnd:
            ctypes.windll.user32.PostMessageW(tray.hwnd, WM_APP_UPDATE, 0, 0)

    worker = Worker(cfg, tray_post)
    tray = TrayApp(cfg, worker)
    prewarm_acid()
    try:
        srv = make_console_server(worker, tray)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        log("[i] 控制台已启动: http://127.0.0.1:{}".format(CONSOLE_PORT))
    except Exception as exc:
        log("[!] 控制台启动失败: {}".format(exc))
    worker.start()
    if not (cfg.get("username") and cfg.get("password")):
        log("[i] 首次运行: 未配置凭据, 自动打开设置窗口")
        try:
            tray._open_settings()  # 独立子进程, Tk 崩溃不波及托盘
        except Exception as exc:
            log("[!] 设置窗口打开失败: {}".format(exc))
    try:
        tray.run()
    except Exception as exc:
        log("[!] 托盘异常退出: {}".format(exc))
        raise


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        try:
            log("[!] 致命异常:\n" + traceback.format_exc())
        except Exception:
            pass
        raise
