package com.biller.notify;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class BillListener extends NotificationListenerService {

    public static final String VER = "2.6";

    private static final Set<String> PACKAGES = new HashSet<>();
    static {
        PACKAGES.add("com.tencent.mm");              // 微信
        PACKAGES.add("com.eg.android.AlipayGphone"); // 支付宝
    }

    // 支付关键词（微信通知常写"人民币45.00"，支付宝写"付款15.30元"）
    private static final Pattern PAY = Pattern.compile(
            "支付|付款|收款|到账|转账|红包|人民币|金额|[¥￥]");

    // 诊断环缓冲：最近 60 条通知事件（含被跳过的）—— MainActivity 读取显示 + Sync 回传电脑
    public static final List<String> EVENTS = new ArrayList<>();

    // v2.6 诊断计数与绑定状态（随 Sync 回传电脑 phone_diag.log）
    public static final AtomicInteger CNT_RECV = new AtomicInteger(); // 收到的目标包通知数
    public static final AtomicInteger CNT_CAP = new AtomicInteger();  // 捕获入库数
    public static final AtomicInteger CNT_SKIP = new AtomicInteger(); // 无关键词跳过数
    public static volatile long LAST_EVT_AT = 0;
    public static volatile boolean BOUND = false;

    // v2.4 去重规则：key+文本。
    // 同 key 同文本 = 系统重放/重复投递，忽略；
    // 同 key 新文本 = 微信把多条支付折叠成"[2条]微信支付: 已支付¥xx"的原位更新，必须当新的一笔捕获。
    // LRU 上限 800，替代旧的"满500全清"（全清会放大重启后重复入库的窗口）。
    private static final Map<String, Boolean> seen = new LinkedHashMap<String, Boolean>(64, 0.75f, true) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, Boolean> eldest) {
            return size() > 800;
        }
    };

    private static final long SYNC_INTERVAL_MS = 60_000;
    private static final long KEEPALIVE_MS = 600_000; // 10 分钟自愈自检
    private volatile boolean syncLoopAlive = false;

    /** 返回 true 表示首次出现（应处理），false 表示已见过（忽略） */
    private static boolean markSeenOnce(String key) {
        synchronized (seen) {
            return seen.put(key, Boolean.TRUE) == null;
        }
    }

    public static void addEvent(String s) {
        LAST_EVT_AT = System.currentTimeMillis();
        synchronized (EVENTS) {
            EVENTS.add(0, s);
            while (EVENTS.size() > 60) EVENTS.remove(EVENTS.size() - 1);
        }
    }

    public static String trunc(String s, int n) {
        if (s == null) return "";
        s = s.replace('\n', ' ').replace('\r', ' ');
        return s.length() > n ? s.substring(0, n) + "..." : s;
    }

    public static double parseAmount(String s) {
        if (s == null) return 0;
        Matcher m = Pattern.compile(
                "[¥￥]\\s*([0-9]+(?:\\.[0-9]+)?)|人民币\\s*([0-9]+(?:\\.[0-9]+)?)|([0-9]+(?:\\.[0-9]+)?)\\s*元")
                .matcher(s);
        if (m.find()) {
            for (int i = 1; i <= m.groupCount(); i++) {
                if (m.group(i) != null) {
                    try { return Double.parseDouble(m.group(i)); } catch (Exception e) { return 0; }
                }
            }
        }
        return 0;
    }

    public static String directionOf(String s) {
        if (s == null) return "支出";
        if (s.contains("收款") || s.contains("收钱") || s.contains("到账") || s.contains("转入") || s.contains("已存入"))
            return "收入";
        return "支出";
    }

    public static String now() {
        return new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.CHINA).format(new Date());
    }

    public static String dev() {
        return android.os.Build.MODEL == null ? "android" : android.os.Build.MODEL;
    }

    private static String cs(CharSequence c) {
        return c == null ? "" : c.toString();
    }

    // 系统连接监听服务时调用（授权+绑定后触发一次；进程被杀后系统重绑也会触发）
    @Override
    public void onListenerConnected() {
        super.onListenerConnected();
        BOUND = true;
        seedActiveNotifications();
        if (!syncLoopAlive) {
            syncLoopAlive = true;
            // 周期同步放后台线程（网络调用禁止在主线程）
            Thread t = new Thread(() -> {
                while (syncLoopAlive) {
                    try { Sync.sync(this); } catch (Exception ignored) { }
                    try { Thread.sleep(SYNC_INTERVAL_MS); } catch (InterruptedException e) { return; }
                }
            });
            t.setDaemon(true);
            t.start();
            addEvent(now() + " 监听已连接（Android " + android.os.Build.VERSION.RELEASE
                    + " / SDK" + android.os.Build.VERSION.SDK_INT + "），离线同步循环启动");
        } else {
            addEvent(now() + " 监听重连（进程存活，循环不变）");
        }
        scheduleKeepAlive();
        LocalServer.start(this);
    }

    // v2.6：解绑与销毁都要留痕——诊断回传里 listener:0 一眼可见"服务没在跑"
    @Override
    public boolean onUnbind(android.content.Intent intent) {
        BOUND = false;
        addEvent(now() + " 监听被系统解绑（常见于省电策略杀服务，10 分钟内闹钟会尝试拉回）");
        return super.onUnbind(intent);
    }

    @Override
    public void onDestroy() {
        BOUND = false;
        syncLoopAlive = false;
        addEvent(now() + " 监听服务销毁");
        super.onDestroy();
    }

    // v2.4：用当前活动通知预填去重集合。
    // 系统重连监听时会重放抽屉快照，不预填就会把抽屉里未清理的旧支付通知再次入库（重复记账来源之一）。
    private void seedActiveNotifications() {
        try {
            StatusBarNotification[] act = getActiveNotifications();
            if (act == null) return;
            int n = 0;
            for (StatusBarNotification s : act) {
                if (!PACKAGES.contains(s.getPackageName())) continue;
                Notification nn = s.getNotification();
                if (nn == null || nn.extras == null) continue;
                String title = cs(nn.extras.getCharSequence(Notification.EXTRA_TITLE));
                String text = cs(nn.extras.getCharSequence(Notification.EXTRA_TEXT));
                String full = (title.isEmpty() ? "" : title + " ") + text;
                if (markSeenOnce(s.getKey() + "|" + full)) n++;
            }
            if (n > 0) addEvent(now() + " 重连预填：忽略抽屉中已有通知 " + n + " 条");
        } catch (Exception e) {
            addEvent("ERR seed: " + e);
        }
    }

    // v2.4：每 10 分钟自愈闹钟（见 KeepAliveReceiver）——进程被系统杀掉后由闹钟唤醒并 requestRebind 拉活，
    // 摆脱对 MacroDroid 的依赖。ELAPSED_REALTIME_WAKEUP 确保息屏时也能自检。
    private void scheduleKeepAlive() {
        try {
            AlarmManager am = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (am == null) return;
            Intent i = new Intent(this, KeepAliveReceiver.class);
            PendingIntent pi = PendingIntent.getBroadcast(this, 1001, i,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            long at = android.os.SystemClock.elapsedRealtime() + KEEPALIVE_MS;
            am.setInexactRepeating(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, KEEPALIVE_MS, pi);
        } catch (Exception e) {
            addEvent("ERR alarm: " + e);
        }
    }

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        try {
            String pkg = sbn.getPackageName();
            // v2.6 自检通道：App 自己发出的「Biller测试」通知也走完整捕获链（验证监听真的在工作）
            boolean selftest = "com.biller.notify".equals(pkg);
            if (!PACKAGES.contains(pkg) && !selftest) return;

            Notification n = sbn.getNotification();
            if (n == null || n.extras == null) {
                addEvent(now() + " [跳过-无内容] " + pkg + "（extras 为空）");
                return;
            }

            String title = cs(n.extras.getCharSequence(Notification.EXTRA_TITLE));
            String text = cs(n.extras.getCharSequence(Notification.EXTRA_TEXT));
            String full = (title.isEmpty() ? "" : title + " ") + text;
            String app = selftest ? "selftest"
                    : ("com.tencent.mm".equals(pkg) ? "wechat" : "alipay");
            if (selftest && !title.contains("Biller测试")) return; // 自己的其他通知不碰

            CNT_RECV.incrementAndGet();

            // 候选文本：折叠多行通知(InboxStyle)逐行各算一笔；普通通知取 标题+文本(+大文本)
            List<String> cands = new ArrayList<>();
            CharSequence[] lines = n.extras.getCharSequenceArray(Notification.EXTRA_TEXT_LINES);
            if (lines != null && lines.length > 1) {
                for (CharSequence l : lines) {
                    String s = cs(l).trim();
                    if (!s.isEmpty()) cands.add(title.isEmpty() ? s : title + " " + s);
                }
            } else {
                String big = cs(n.extras.getCharSequence(Notification.EXTRA_BIG_TEXT));
                String main = full;
                if (!big.isEmpty() && !full.contains(big)) main = full + " " + big;
                cands.add(main);
            }

            List<String> hits = new ArrayList<>();
            for (String c : cands) if (PAY.matcher(c).find()) hits.add(c);
            if (hits.isEmpty()) {
                CNT_SKIP.incrementAndGet();
                addEvent(now() + " [跳过-无关键词] " + app + ": " + trunc(full, 60));
                return;
            }

            // v2.4 核心：key+文本 去重。文本变化（如"[2条]微信支付: 已支付¥12.00"）视为新的一笔
            List<String> fresh = new ArrayList<>();
            synchronized (seen) {
                for (String c : hits) {
                    if (seen.put(sbn.getKey() + "|" + c, Boolean.TRUE) == null) fresh.add(c);
                }
            }
            if (fresh.isEmpty()) {
                addEvent(now() + " [重复投递] " + app + ": " + trunc(full, 50));
                return;
            }

            boolean collapsed = full.contains("条]") || full.contains("条】");
            BillDatabase db = new BillDatabase(this);
            boolean anyAmount = false;
            try {
                for (String c : fresh) {
                    double amount = parseAmount(c);
                    db.insert(now(), app, c, amount, directionOf(c), dev());
                    CNT_CAP.incrementAndGet();
                    if (amount > 0) {
                        anyAmount = true;
                        addEvent(now() + " [捕获] " + app + " ¥" + amount + " " + trunc(c, 50)
                                + (collapsed ? "（折叠通知，按最新一笔解析）" : ""));
                    } else {
                        addEvent(now() + " [捕获-无金额] " + app + " " + trunc(c, 50) + "（仅本地保存）");
                    }
                }
            } finally {
                db.close();
            }

            if (anyAmount) {
                // 立即尝试推送（失败则留在本地，等 60 秒周期同步自动补推）
                new Thread(() -> { try { Sync.sync(this); } catch (Exception ignored) { } }).start();
            }
        } catch (Exception e) {
            addEvent("ERR: " + e);
        }
    }

    // 发送测试数据：插入本地 + 同步，返回结果（供 MainActivity 显示）
    public static String pushTest(android.content.Context ctx, String text, String app) {
        BillDatabase db = new BillDatabase(ctx);
        String ts = now();
        double amount = parseAmount(text);
        db.insert(ts, app, text, amount, directionOf(text), dev());
        db.close();
        return Sync.sync(ctx);
    }

    // 兼容旧调用
    public static void push(android.content.Context ctx, String text, String app) {
        Thread t = new Thread(() -> { try { Sync.sync(ctx); } catch (Exception ignored) { } });
        t.start();
    }
}
