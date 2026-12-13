# -*- coding: utf-8 -*-
# Biller v1.0 - 微信/支付宝账单整合分类记账面板
# 单文件 · 仅标准库 · 本地网页面板（手机同局域网可访问）
#
# 用法: python biller.py [--port 8787] [--lan]
# 数据: data/biller.db (SQLite)   收件箱: inbox/*.csv → 处理后移入 processed/
#
# 账单来源（自动识别）:
#   微信: 我→服务→钱包→账单→导出 (UTF-8-BOM CSV, 表头含 交易时间)
#   支付宝: 我的→账单→开具交易流水 (GBK CSV, 表头含 交易号)

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA_DIR, "biller.db")
INBOX = os.path.join(BASE, "inbox")
PROCESSED = os.path.join(BASE, "processed")

CATEGORIES = ["餐饮", "交通", "购物", "娱乐", "游戏", "订阅", "医疗", "红包转账", "工资收入", "其他"]

DEFAULT_RULES = [
    ("工资", "工资收入"), ("薪酬", "工资收入"), ("奖金", "工资收入"), ("报销", "工资收入"),
    ("红包", "红包转账"), ("转账", "红包转账"), ("亲属卡", "红包转账"), ("零钱", "红包转账"),
    ("赞赏", "红包转账"), ("收款码", "红包转账"),
    ("会员", "订阅"), ("vip", "订阅"), ("自动续费", "订阅"), ("订阅", "订阅"),
    ("网盘", "订阅"), ("icloud", "订阅"), ("adobe", "订阅"), ("office", "订阅"),
    ("chatgpt", "订阅"), ("claude", "订阅"), ("azure", "订阅"),
    ("米哈游", "游戏"), ("原神", "游戏"), ("崩坏", "游戏"), ("星穹", "游戏"),
    ("绝区零", "游戏"), ("腾讯游戏", "游戏"), ("网易游戏", "游戏"),
    ("王者", "游戏"), ("和平精英", "游戏"), ("点券", "游戏"), ("steam", "游戏"),
    ("epic", "游戏"),
    ("医院", "医疗"), ("药店", "医疗"), ("药房", "医疗"), ("诊所", "医疗"),
    ("体检", "医疗"), ("口腔", "医疗"), ("牙科", "医疗"), ("疫苗", "医疗"),
    ("滴滴", "交通"), ("高德", "交通"), ("地铁", "交通"), ("公交", "交通"),
    ("12306", "交通"), ("铁路", "交通"), ("火车", "交通"), ("机票", "交通"),
    ("航空", "交通"), ("加油", "交通"), ("中石油", "交通"), ("中石化", "交通"),
    ("出租", "交通"), ("网约车", "交通"), ("哈啰", "交通"), ("单车", "交通"),
    ("停车", "交通"), ("etc", "交通"),
    ("美团", "餐饮"), ("饿了么", "餐饮"), ("肯德基", "餐饮"), ("麦当劳", "餐饮"),
    ("星巴克", "餐饮"), ("瑞幸", "餐饮"), ("库迪", "餐饮"), ("奈雪", "餐饮"),
    ("喜茶", "餐饮"), ("蜜雪", "餐饮"), ("餐厅", "餐饮"), ("外卖", "餐饮"),
    ("小吃", "餐饮"), ("奶茶", "餐饮"), ("咖啡", "餐饮"), ("食堂", "餐饮"),
    ("烧烤", "餐饮"), ("火锅", "餐饮"), ("汉堡", "餐饮"),
    ("电影", "娱乐"), ("影院", "娱乐"), ("万达", "娱乐"), ("猫眼", "娱乐"),
    ("淘票票", "娱乐"), ("腾讯视频", "娱乐"), ("爱奇艺", "娱乐"), ("优酷", "娱乐"),
    ("芒果", "娱乐"), ("哔哩", "娱乐"), ("bilibili", "娱乐"), ("音乐", "娱乐"),
    ("ktv", "娱乐"), ("密室", "娱乐"), ("剧本杀", "娱乐"), ("景区", "娱乐"),
    ("旅游", "娱乐"), ("酒店", "娱乐"),
    ("淘宝", "购物"), ("天猫", "购物"), ("京东", "购物"), ("拼多多", "购物"),
    ("苏宁", "购物"), ("唯品会", "购物"), ("得物", "购物"), ("闲鱼", "购物"),
    ("超市", "购物"), ("便利店", "购物"), ("山姆", "购物"), ("盒马", "购物"),
    ("大润发", "购物"), ("永辉", "购物"), ("屈臣氏", "购物"), ("名创", "购物"),
]


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(INBOX, exist_ok=True)
    os.makedirs(PROCESSED, exist_ok=True)
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS txns(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          src TEXT, ts TEXT, direction TEXT, amount REAL,
          counterparty TEXT, item TEXT, type TEXT, pay_method TEXT,
          status TEXT, order_no TEXT, remark TEXT,
          category TEXT, manual INTEGER DEFAULT 0,
          dedup TEXT UNIQUE
        );
        CREATE TABLE IF NOT EXISTS rules(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          keyword TEXT, category TEXT
        );
        """
    )
    if conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0:
        conn.executemany("INSERT INTO rules(keyword, category) VALUES(?,?)", DEFAULT_RULES)
    conn.commit()
    conn.close()


def load_rules():
    conn = db()
    rows = conn.execute("SELECT keyword, category FROM rules ORDER BY id").fetchall()
    conn.close()
    return [(r["keyword"], r["category"]) for r in rows]


def classify(counterparty, item, type_, direction, rules):
    blob = " ".join(x or "" for x in (counterparty, item, type_)).lower()
    for kw, cat in rules:
        if kw.lower() in blob:
            return cat
    return "其他"


def parse_amount(s):
    if s is None:
        return 0.0
    s = re.sub(r"[¥￥,\s元]", "", str(s))
    try:
        return round(float(s), 2)
    except ValueError:
        return 0.0


def dedup_key(src, order_no, ts, amount, counterparty, item):
    if order_no:
        return src + "|" + order_no
    raw = f"{src}|{ts}|{amount}|{counterparty}|{item}"
    return src + "|" + hashlib.md5(raw.encode("utf-8")).hexdigest()


def detect_source(text):
    head = text[:4000]
    if "交易时间" in head and ("交易单号" in head or "支付方式" in head):
        return "wechat"
    if "交易号" in head and ("交易创建时间" in head or "商品名称" in head):
        return "alipay"
    if "交易对方" in head:
        return "wechat"
    return None


def decode_bytes(raw):
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "replace"


def parse_wechat(text):
    rows = list(csv.reader(io.StringIO(text)))
    start = None
    for i, r in enumerate(rows):
        if r and "交易时间" in "".join(r) and "交易单号" in "".join(r):
            start = i
            break
    if start is None:
        return []
    header = [h.strip() for h in rows[start]]
    idx = {name: header.index(name) for name in header if name}
    out = []
    for r in rows[start + 1:]:
        if len(r) < len(header) - 2:
            continue
        def g(col):
            i = idx.get(col)
            return r[i].strip() if i is not None and i < len(r) else ""
        ts = g("交易时间")
        try:
            ts = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        out.append({
            "ts": ts,
            "type": g("交易类型"),
            "counterparty": g("交易对方"),
            "item": g("商品"),
            "direction": (g("收/支") or "不计收支").strip(),
            "amount": parse_amount(g("金额(元)")),
            "pay_method": g("支付方式"),
            "status": g("当前状态"),
            "order_no": g("交易单号"),
            "remark": g("备注"),
        })
    return out


def parse_alipay(text):
    rows = list(csv.reader(io.StringIO(text)))
    start = None
    for i, r in enumerate(rows):
        if r and "交易号" in "".join(r) and ("交易创建时间" in "".join(r) or "商品名称" in "".join(r)):
            start = i
            break
    if start is None:
        return []
    header = [h.strip() for h in rows[start]]
    idx = {name: header.index(name) for name in header if name}

    def g2(r, col):
        i = idx.get(col)
        return r[i].strip() if i is not None and i < len(r) else ""

    out = []
    for r in rows[start + 1:]:
        if len(r) < len(header) - 3:
            continue
        ts = g2(r, "交易创建时间")
        try:
            ts = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        out.append({
            "ts": ts,
            "type": g2(r, "类型"),
            "counterparty": g2(r, "交易对方"),
            "item": g2(r, "商品名称"),
            "direction": g2(r, "收/支") or "不计收支",
            "amount": parse_amount(g2(r, "金额（元）") or g2(r, "金额(元)")),
            "pay_method": g2(r, "收/支方式") or g2(r, "付款方式"),
            "status": g2(r, "交易状态"),
            "order_no": g2(r, "交易号"),
            "remark": g2(r, "备注"),
        })
    return out


def import_text(name, text):
    src = detect_source(text)
    if src == "wechat":
        rows = parse_wechat(text)
    elif src == "alipay":
        rows = parse_alipay(text)
    else:
        return {"error": "无法识别账单格式（既不是微信也不是支付宝导出）", "inserted": 0, "skipped": 0}
    rules = load_rules()
    conn = db()
    inserted = skipped = 0
    for r in rows:
        dk = dedup_key(src, r["order_no"], r["ts"], r["amount"], r["counterparty"], r["item"])
        cat = classify(r["counterparty"], r["item"], r["type"], r["direction"], rules)
        try:
            conn.execute(
                "INSERT OR IGNORE INTO txns(src,ts,direction,amount,counterparty,item,type,pay_method,"
                "status,order_no,remark,category,manual,dedup) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
                (src, r["ts"], r["direction"], r["amount"], r["counterparty"], r["item"], r["type"],
                 r["pay_method"], r["status"], r["order_no"], r["remark"], cat, dk))
            inserted += 1
        except sqlite3.IntegrityError:
            skipped += 1
    conn.commit()
    conn.close()
    return {"inserted": inserted, "skipped": skipped, "source": src, "file": name}


def scan_inbox():
    results = []
    for fn in sorted(os.listdir(INBOX)):
        if not fn.lower().endswith(".csv"):
            continue
        path = os.path.join(INBOX, fn)
        raw = open(path, "rb").read()
        text, enc = decode_bytes(raw)
        res = import_text(fn, text)
        res["encoding"] = enc
        results.append({"file": fn, **res})
        os.replace(path, os.path.join(PROCESSED, fn + "." + str(int(time.time())) + ".done"))
    return results


def state_for(ym, day=""):
    conn = db()
    if day:
        match = "strftime('%Y-%m-%d',ts)=?"
        param = day
    else:
        match = "strftime('%Y-%m',ts)=?"
        param = ym
    q = "SELECT COALESCE(SUM(amount),0) FROM txns WHERE direction=? AND " + match
    expense = conn.execute(q, ("支出", param)).fetchone()[0]
    income = conn.execute(q, ("收入", param)).fetchone()[0]
    count = conn.execute("SELECT COUNT(*) FROM txns WHERE " + match, (param,)).fetchone()[0]
    by_cat = conn.execute(
        "SELECT category, SUM(amount) a, COUNT(*) c FROM txns WHERE direction='支出' AND " + match
        + " GROUP BY category ORDER BY a DESC", (param,)).fetchall()
    # 前一日/前一月环比基准
    if day:
        import datetime as _dt
        try:
            prev_param = (_dt.datetime.strptime(day, "%Y-%m-%d") - _dt.timedelta(days=1)).strftime("%Y-%m-%d")
        except ValueError:
            prev_param = ""
    else:
        import datetime as _dt
        try:
            base = _dt.datetime.strptime(ym, "%Y-%m")
            prev_param = ((base - _dt.timedelta(days=1)).strftime("%Y-%m"))
        except ValueError:
            prev_param = ""
    prev_e = prev_i = 0.0
    if prev_param:
        prev_e = conn.execute(q, ("支出", prev_param)).fetchone()[0]
        prev_i = conn.execute(q, ("收入", prev_param)).fetchone()[0]
    monthly = conn.execute(
        "SELECT strftime('%Y-%m',ts) ym, SUM(CASE WHEN direction='支出' THEN amount END) e, SUM(CASE WHEN direction='收入' THEN amount END) i FROM txns GROUP BY ym ORDER BY ym DESC LIMIT 12").fetchall()
    daily = conn.execute(
        "SELECT strftime('%Y-%m-%d',ts) d, SUM(CASE WHEN direction='支出' THEN amount END) e, SUM(CASE WHEN direction='收入' THEN amount END) i FROM txns GROUP BY d ORDER BY d DESC LIMIT 30").fetchall()
    conn.close()
    return {
        "ym": ym, "day": day,
        "expense": round(expense, 2), "income": round(income, 2), "count": count,
        "prev_expense": round(prev_e, 2), "prev_income": round(prev_i, 2),
        "byCategory": [{"category": r["category"], "amount": round(r["a"], 2), "count": r["c"]} for r in by_cat],
        "monthly": [{"ym": r["ym"], "expense": round(r["e"] or 0, 2), "income": round(r["i"] or 0, 2)} for r in reversed(monthly)],
        "daily": [{"d": r["d"], "expense": round(r["e"] or 0, 2), "income": round(r["i"] or 0, 2)} for r in reversed(daily)],
    }


def load_panel():
    """面板页面从 panel/index.html 读取（每次请求实时读取，改界面免重启）"""
    try:
        with open(os.path.join(BASE, "panel", "index.html"), encoding="utf-8") as f:
            return f.read()
    except Exception:
        return "<!DOCTYPE html><html><body><h1>Biller</h1><p>panel/index.html 缺失</p></body></html>"


NOTIFY_SRCS = ("wechat-notify", "alipay-notify")
# 模糊去重窗口（秒）：同来源+同方向+同金额在此窗口内视为同一笔。
# 用于拦截：① MacroDroid 与 App 双路径同报一次支付 ② 服务重启后系统重放通知 ③ 折叠通知重渲染。
# 代价：同金额的两笔真实支付若落在 120 秒内会被并作一笔（罕见，可手动补记）。
NOTIFY_DEDUP_WINDOW = 120


def parse_notify_amount(text):
    m = re.search(r"[¥￥]\s*([0-9]+(?:\.[0-9]+)?)|人民币\s*([0-9]+(?:\.[0-9]+)?)|([0-9]+(?:\.[0-9]+)?)\s*元", text or "")
    if m:
        for gv in m.groups():
            if gv:
                try:
                    return float(gv)
                except ValueError:
                    pass
    return 0.0


def loads_utf8(raw):
    """JSON 解码容错：优先 UTF-8（App/面板标准），失败退 GB18030（部分自动化工具的请求体）"""
    try:
        return json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return json.loads(raw.decode("gb18030", errors="replace"))


def log_phone_diag(device, text):
    """手机端诊断回传（app=diag）→ data/phone_diag.log，不入账。
    超过 512KB 自动截半，防止无限增长。"""
    try:
        p = os.path.join(DATA_DIR, "phone_diag.log")
        if os.path.exists(p) and os.path.getsize(p) > 512 * 1024:
            with open(p, "rb") as f:
                tail = f.read()[-256 * 1024:]
            with open(p, "wb") as f:
                f.write(tail)
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " [" + str(device)[:40] + "] "
                    + str(text).replace("\n", " ")[:500] + "\n")
    except Exception:
        pass


def ingest_notification(text, app, device, ts):
    """通知统一入库（GET 单条 / POST 单条 / 批量 三条通道共用）。
    精确去重（dedup 键，幂等承接重复推送）+ 模糊去重（120 秒窗口）。"""
    if app == "diag":  # 手机诊断回传：记日志，不入账
        log_phone_diag(device, text)
        return {"ok": True, "diag": True}
    if not text:
        return {"ok": False, "reason": "empty text"}
    amount = parse_notify_amount(text)
    if amount <= 0:
        return {"ok": False, "reason": "no amount in notification (ignored)"}
    direction = "收入" if ("收款" in text or "收钱" in text or "到账" in text or "已存入" in text) else "支出"
    if app == "selftest":  # App 内「监听自检」按钮发出的测试通知（可从来源筛选=通知 中看到并删除）
        srcn = "selftest-notify"
    else:
        srcn = NOTIFY_SRCS[0] if app == "wechat" else NOTIFY_SRCS[1]
    rules = load_rules()
    cat = classify(text, "", "", direction, rules)
    dk = "notify|" + hashlib.md5((device + "|" + text + "|" + ts).encode("utf-8")).hexdigest()
    conn = db()
    try:
        dup = bool(conn.execute("SELECT 1 FROM txns WHERE dedup=?", (dk,)).fetchone())
        if not dup:
            dup = bool(conn.execute(
                "SELECT 1 FROM txns WHERE src IN (?,?) AND direction=? AND ABS(amount-?)<0.005 "
                "AND ABS(julianday(ts)-julianday(?))*86400<=? LIMIT 1",
                (NOTIFY_SRCS[0], NOTIFY_SRCS[1], direction, amount, ts, NOTIFY_DEDUP_WINDOW)).fetchone())
        if not dup:
            conn.execute(
                "INSERT INTO txns(src,ts,direction,amount,counterparty,item,type,pay_method,"
                "status,order_no,remark,category,manual,dedup) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
                (srcn, ts, direction, amount, text[:40], text[:60], "通知", "", "", "", "", cat, dk))
            conn.commit()
    finally:
        conn.close()
    return {"ok": True, "amount": amount, "category": cat, "direction": direction, "duplicate": dup}


# ---------------------------------------------------------------------------
# 云端中转站拉取（跨网同步：手机 → 自建中转站 → 本面板）
# 配置文件 relay.json 与本脚本同目录，缺省关闭；字段：
#   {"enabled":true, "url":"https://your-relay.example.com/biller", "token":"YOUR_TOKEN", "interval_sec":60}
RELAY_CFG_PATH = os.path.join(BASE, "relay.json")
RELAY_STATE = {"enabled": False, "last": "", "ok": None, "got": 0}


def load_relay_cfg():
    try:
        with open(RELAY_CFG_PATH, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("enabled") and c.get("url") and c.get("token"):
            return c
    except Exception:
        pass
    return None


def relay_pull_once():
    """取回一轮：GET /pull（领取）→ 逐条走 ingest_notification（精确+模糊去重，幂等）→ POST /ack 确认。
    电脑宕机未确认的记录，中转站 1 小时后自动重新投递；重复推送由 dedup 键吸收，不产生重复账单。"""
    import urllib.request
    cfg = load_relay_cfg()
    if not cfg:
        RELAY_STATE.update(enabled=False)
        return None
    RELAY_STATE.update(enabled=True)
    base = cfg["url"].rstrip("/")
    headers = {"Authorization": "Bearer " + cfg["token"]}
    got = 0
    try:
        req = urllib.request.Request(base + "/pull", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        items = data.get("items", [])
        for it in items:
            rr = ingest_notification(
                it.get("text", ""), it.get("app", "wechat"), it.get("device", ""),
                it.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S"))
            if rr.get("ok"):
                got += 1
        if items:
            body = json.dumps({"ids": [it.get("id") for it in items]}).encode("utf-8")
            req2 = urllib.request.Request(base + "/ack", data=body, method="POST",
                                          headers=dict(headers, **{"Content-Type": "application/json"}))
            urllib.request.urlopen(req2, timeout=15).read()
        RELAY_STATE.update(ok=True, last=time.strftime("%Y-%m-%d %H:%M:%S"), got=got)
        return got
    except Exception as e:
        RELAY_STATE.update(ok=False, last=time.strftime("%Y-%m-%d %H:%M:%S") + " " + str(e)[:100])
        return None


def relay_loop():
    while True:
        cfg = load_relay_cfg()
        interval = 60
        if cfg:
            try:
                interval = max(30, int(cfg.get("interval_sec", 60)))
            except Exception:
                pass
            relay_pull_once()
        time.sleep(interval)


class Handler(BaseHTTPRequestHandler):
    def _nocache(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._nocache()
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._nocache()
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *a):
        try:
            line = "[%s] %s %s <- %s" % (time.strftime("%H:%M:%S"), self.command, self.path, self.client_address[0])
            with open(os.path.join(BASE, "requests.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/":
                return self._html(load_panel())
            if u.path == "/m":
                html = open(os.path.join(BASE, "mobile.html"), encoding="utf-8").read()
                return self._html(html.replace("__CLIENT_IP__", self.client_address[0]))
            if u.path == "/m":
                return self._html(open(os.path.join(BASE, "mobile.html"), encoding="utf-8").read())
            if u.path == "/api/state":
                ym = q.get("ym", [time.strftime("%Y-%m")])[0]
                day = q.get("day", [""])[0]
                return self._json(state_for(ym, day))
            if u.path == "/api/months":
                conn = db()
                rows = conn.execute("SELECT DISTINCT strftime('%Y-%m',ts) ym FROM txns ORDER BY ym DESC").fetchall()
                conn.close()
                return self._json({"months": [r["ym"] for r in rows]})
            if u.path == "/api/import-notification":
                q2 = parse_qs(u.query)
                text = unquote(q2.get("text", [""])[0])
                app = q2.get("app", ["wechat"])[0]
                dev = q2.get("device", ["macrodroid"])[0]
                ts = q2.get("ts", [time.strftime("%Y-%m-%d %H:%M:%S")])[0]
                return self._json(ingest_notification(text, app, dev, ts))
            if u.path == "/api/relay-status":
                return self._json(RELAY_STATE)
            if u.path == "/api/phone-diag":
                # 手机端回传的运行诊断（最近 60 行，新在前）
                p = os.path.join(DATA_DIR, "phone_diag.log")
                lines = []
                try:
                    if os.path.exists(p):
                        with open(p, "r", encoding="utf-8", errors="replace") as f:
                            lines = f.readlines()[-60:]
                except Exception as ex:
                    lines = ["读取失败: " + str(ex)]
                lines.reverse()
                return self._json({"lines": [l.rstrip("\n") for l in lines]})
            if u.path == "/api/calendar":
                ym = q.get("ym", [time.strftime("%Y-%m")])[0]
                conn = db()
                rows = conn.execute("SELECT strftime('%Y-%m-%d',ts) d, SUM(CASE WHEN direction='支出' THEN amount END) e, SUM(CASE WHEN direction='收入' THEN amount END) i, COUNT(*) c FROM txns WHERE strftime('%Y-%m',ts)=? GROUP BY d ORDER BY d", (ym,)).fetchall()
                conn.close()
                return self._json({"ym": ym, "days": [{"d": r["d"], "expense": round(r["e"] or 0, 2), "income": round(r["i"] or 0, 2), "count": r["c"]} for r in rows]})
            if u.path == "/api/txns":
                ym = q.get("ym", [""])[0]
                cat = q.get("cat", [""])[0]
                qs = q.get("q", [""])[0]
                where, params = ["1=1"], []
                if ym:
                    where.append("strftime('%Y-%m',ts)=?")
                    params.append(ym)
                day = q.get("day", [""])[0]
                if day:
                    where.append("strftime('%Y-%m-%d',ts)=?")
                    params.append(day)
                if cat:
                    where.append("category=?")
                    params.append(cat)
                src = q.get("src", [""])[0]
                if src:
                    if src == "manual":
                        where.append("src=?")
                        params.append("manual")
                    elif src == "notify":
                        where.append("src LIKE ?")
                        params.append("%notify%")
                    else:
                        where.append("src LIKE ?")
                        params.append(src + "%")
                if qs:
                    where.append("(counterparty LIKE ? OR item LIKE ? OR type LIKE ?)")
                    params += ["%" + qs + "%"] * 3
                w = " AND ".join(where)
                conn = db()
                total = conn.execute("SELECT COUNT(*) FROM txns WHERE " + w, params).fetchone()[0]
                rows = conn.execute(
                    "SELECT * FROM txns WHERE " + w + " ORDER BY ts DESC LIMIT 200", params).fetchall()
                conn.close()
                return self._json({"total": total, "rows": [dict(r) for r in rows]})
            if u.path == "/api/rules":
                conn = db()
                rows = conn.execute("SELECT * FROM rules ORDER BY id").fetchall()
                conn.close()
                return self._json({"rules": [dict(r) for r in rows]})
            if u.path == "/api/export":
                conn = db()
                rows = conn.execute("SELECT * FROM txns ORDER BY ts").fetchall()
                conn.close()
                buf = io.StringIO()
                wtr = csv.writer(buf)
                wtr.writerow(["时间", "来源", "类别", "收支", "金额", "对方", "商品", "类型", "支付方式", "状态", "单号"])
                for r in rows:
                    wtr.writerow([r["ts"], r["src"], r["category"], r["direction"], r["amount"],
                                  r["counterparty"], r["item"], r["type"], r["pay_method"], r["status"], r["order_no"]])
                body = "\ufeff" + buf.getvalue()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", "attachment; filename=biller-export.csv")
                self.send_header("Content-Length", str(len(body.encode("utf-8"))))
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))
                return
            return self._json({"error": "not found"}, 404)
        except Exception as ex:
            return self._json({"error": str(ex)}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        try:
            ln = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(ln) if ln else b""
            if u.path == "/api/import-text":
                q = parse_qs(u.query)
                name = unquote(q.get("name", ["upload.csv"])[0])
                text = raw.decode("utf-8", errors="replace")
                return self._json(import_text(name, text))
            if u.path == "/api/import-notification":
                d = loads_utf8(raw)
                return self._json(ingest_notification(
                    d.get("text", ""), d.get("app", "wechat"),
                    d.get("device", "android"), d.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S")))
            if u.path == "/api/import-notifications":
                d = loads_utf8(raw)
                items = d.get("items", [])
                inserted = skipped = duplicates = 0
                for it in items:
                    r = ingest_notification(
                        it.get("text", ""), it.get("app", ""),
                        it.get("device", "android"),
                        it.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S"))
                    if r.get("diag"):
                        pass  # 诊断回传：已记日志，不计入任何统计
                    elif r.get("ok"):
                        if r.get("duplicate"):
                            duplicates += 1
                        else:
                            inserted += 1
                    else:
                        skipped += 1
                return self._json({"inserted": inserted, "skipped": skipped, "duplicates": duplicates})
            if u.path == "/api/scan-inbox":
                return self._json({"results": scan_inbox()})
            if u.path == "/api/set-category":
                d = json.loads(raw.decode("utf-8"))
                conn = db()
                conn.execute("UPDATE txns SET category=?, manual=1 WHERE id=?", (d["category"], d["id"]))
                conn.commit()
                conn.close()
                return self._json({"ok": True})
            if u.path == "/api/set-note":
                d = json.loads(raw.decode("utf-8"))
                note = (d.get("counterparty") or "").strip()[:60]
                conn = db()
                conn.execute("UPDATE txns SET counterparty=? WHERE id=?", (note, d["id"]))
                conn.commit()
                conn.close()
                return self._json({"ok": True})
            if u.path == "/api/rules/add":
                d = json.loads(raw.decode("utf-8"))
                conn = db()
                conn.execute("INSERT INTO rules(keyword, category) VALUES(?,?)", (d["keyword"], d["category"]))
                conn.commit()
                conn.close()
                return self._json({"ok": True})
            if u.path == "/api/rules/delete":
                d = json.loads(raw.decode("utf-8"))
                conn = db()
                conn.execute("DELETE FROM rules WHERE id=?", (d["id"],))
                conn.commit()
                conn.close()
                return self._json({"ok": True})
            if u.path == "/api/add-txn":
                d = json.loads(raw.decode("utf-8"))
                date = d.get("date", time.strftime("%Y-%m-%d"))
                ts = date + " 12:00:00" if len(date) == 10 else date
                direction = d.get("direction", "支出")
                amount = float(d.get("amount") or 0)
                item = d.get("item", "")
                counterparty = d.get("counterparty", "")
                if amount <= 0:
                    return self._json({"ok": False, "reason": "金额必须大于0"})
                dk = "manual|" + hashlib.md5((ts + "|" + str(amount) + "|" + item + "|" + direction).encode("utf-8")).hexdigest()
                conn = db()
                exists = conn.execute("SELECT 1 FROM txns WHERE dedup=?", (dk,)).fetchone()
                if exists:
                    conn.close()
                    return self._json({"ok": False, "reason": "该记录已存在"})
                rules = load_rules()
                cat = d.get("category") or classify(counterparty, item, "手动", direction, rules)
                conn.execute("INSERT INTO txns(src,ts,direction,amount,counterparty,item,type,pay_method,status,order_no,remark,category,manual,dedup) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
                    ("manual", ts, direction, amount, counterparty, item, "手动", "", "", "", "", cat, dk))
                conn.commit()
                conn.close()
                return self._json({"ok": True, "category": cat})
            if u.path == "/api/delete-txn":
                d = json.loads(raw.decode("utf-8"))
                conn = db()
                conn.execute("DELETE FROM txns WHERE id=?", (d["id"],))
                conn.commit()
                conn.close()
                return self._json({"ok": True})
            if u.path == "/api/reclassify":
                rules = load_rules()
                conn = db()
                rows = conn.execute("SELECT id, counterparty, item, type, direction FROM txns WHERE manual=0").fetchall()
                n = 0
                for r in rows:
                    cat = classify(r["counterparty"], r["item"], r["type"], r["direction"], rules)
                    conn.execute("UPDATE txns SET category=? WHERE id=?", (cat, r["id"]))
                    n += 1
                conn.commit()
                conn.close()
                return self._json({"updated": n})
            return self._json({"error": "not found"}, 404)
        except Exception as ex:
            return self._json({"error": str(ex)}, 500)


def say(*a):
    try:
        print(*a)
    except Exception:
        pass


def rotate_file(path, max_bytes=1_000_000, keep=3):
    """日志轮转限量：超 1MB 依次顺移 .1 .2 .3"""
    try:
        if os.path.exists(path) and os.path.getsize(path) > max_bytes:
            for i in range(keep - 1, 0, -1):
                if os.path.exists(path + "." + str(i)):
                    os.replace(path + "." + str(i), path + "." + str(i + 1))
            os.replace(path, path + ".1")
    except Exception:
        pass


def main():
    port, lan = 8787, False
    a = sys.argv[1:]
    if "--port" in a:
        port = int(a[a.index("--port") + 1])
    if "--lan" in a:
        lan = True
    try:
        init_db()
        host = "0.0.0.0" if lan else "127.0.0.1"
        # 云端中转站拉取线程（daemon，relay.json 未启用时空转）
        import threading
        threading.Thread(target=relay_loop, daemon=True).start()
        srv = ThreadingHTTPServer((host, port), Handler)
        say("Biller 记账面板: http://127.0.0.1:" + str(port) + ("  (LAN 已开放，手机可访问)" if lan else ""))
        say("收件箱:", INBOX, " 按 Ctrl+C 停止")
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception:
        # 崩溃原因落盘（轮转限量），面板"悄悄消失"时可查 crash.log
        import traceback
        rotate_file(os.path.join(BASE, "crash.log"))
        try:
            with open(os.path.join(BASE, "crash.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " 启动/运行异常\n")
                f.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
