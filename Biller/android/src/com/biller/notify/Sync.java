package com.biller.notify;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * v2.6 双目标同步 + 诊断回传：
 *  - 数据：优先直推电脑面板（局域网），失败改推云中转站（Azure，面板每 60 秒拉取）
 *  - 诊断：每次同步把 版本/监听绑定状态/捕获计数/最近事件/上次错误 一并发出——
 *      电脑可达：随数据 payload 走（或无数据时单独心跳）；电脑不可达：诊断每 10 分钟走一次中转站。
 *      电脑端 app=diag 的条目记入 data/phone_diag.log，不入账。
 * 任一目标成功即视为已同步：推到中转站后，电脑拉取时按 dk=notify|md5(device|text|ts) 精确去重；
 * 手机不会对同一条记录发第二次，天然无跨路径重复。
 * 阻塞式——必须在后台线程调用。
 */
public final class Sync {

    private Sync() {
    }

    // 中转站单次推送上限 100 条（超过分批）
    private static final int RELAY_BATCH = 100;
    // 诊断走中转站的最小间隔（电脑不可达时降频，避免灌爆中转站）
    private static final long RELAY_DIAG_MIN_MS = 600_000;

    // v2.6 最近一次同步结果（App 界面显示 + 随诊断回传电脑）
    public static volatile String LAST_RESULT = "";
    public static volatile String LAST_ERR = "";
    public static volatile String LAST_PATH = "";
    public static volatile long LAST_AT = 0;
    private static volatile long lastRelayDiagAt = 0;

    public static String sync(Context ctx) {
        BillDatabase db = new BillDatabase(ctx);
        LAST_AT = System.currentTimeMillis();
        try {
            SharedPreferences sp = ctx.getSharedPreferences("biller", 0);
            String base = sp.getString("pc_url", "http://192.168.1.100:8787");
            String relayUrl = sp.getString("relay_url", "");
            String relayToken = sp.getString("relay_token", "");

            List<BillDatabase.Rec> items = db.unpushedWithAmount();
            String diag = diagLine(db);

            if (items.isEmpty()) {
                db.cleanup(7);
                // v2.6：无待同步数据也发诊断心跳；电脑不可达时每 10 分钟走一次中转站
                boolean pcOk = false;
                try {
                    post(base + "/api/import-notifications",
                            "{\"items\":[" + diagItem(diag) + "]}", null);
                    pcOk = true;
                    LAST_PATH = "pc";
                    LAST_ERR = "";
                    LAST_RESULT = "心跳已发 → 电脑";
                } catch (Exception e) {
                    LAST_ERR = trunc(String.valueOf(e), 160);
                    LAST_PATH = "pc-fail";
                }
                if (!pcOk && relayToken.length() > 0
                        && System.currentTimeMillis() - lastRelayDiagAt > RELAY_DIAG_MIN_MS) {
                    try {
                        post(relayUrl + "/push", "{\"items\":[" + diagItem(diag) + "]}",
                                "Bearer " + relayToken);
                        lastRelayDiagAt = System.currentTimeMillis();
                        LAST_PATH = "relay";
                        LAST_RESULT = "电脑不可达，诊断已中转（电脑开机后自动取）";
                    } catch (Exception e) {
                        LAST_ERR = trunc(String.valueOf(e), 160);
                        LAST_PATH = "none";
                        LAST_RESULT = "同步失败：电脑与中转站均不可达（记录保留，稍后自动重试）";
                    }
                }
                return LAST_RESULT;
            }

            // 目标1：电脑直推（诊断随数据一起走）
            try {
                String resp = post(base + "/api/import-notifications",
                        buildPayload(items, sp, diag), null);
                markAllPushed(db, items);
                db.cleanup(7);
                LAST_PATH = "pc";
                LAST_ERR = "";
                LAST_RESULT = "已同步 " + items.size() + " 条 → 电脑 " + trunc(resp, 80);
                return LAST_RESULT;
            } catch (Exception e) {
                LAST_ERR = trunc(String.valueOf(e), 160);
                LAST_PATH = "pc-fail";
            }

            // 目标2：云中转站（诊断只随第一批走，避免刷屏）
            if (relayToken.length() > 0) {
                try {
                    int sent = 0, batches = 0;
                    while (sent < items.size()) {
                        int end = Math.min(sent + RELAY_BATCH, items.size());
                        List<BillDatabase.Rec> chunk = items.subList(sent, end);
                        post(relayUrl + "/push",
                                buildPayload(chunk, sp, batches == 0 ? diag : null),
                                "Bearer " + relayToken);
                        sent = end;
                        batches++;
                    }
                    markAllPushed(db, items);
                    db.cleanup(7);
                    lastRelayDiagAt = System.currentTimeMillis();
                    LAST_PATH = "relay";
                    LAST_RESULT = "电脑不可达，已中转 " + items.size() + " 条"
                            + (batches > 1 ? "（" + batches + " 批）" : "")
                            + " → 电脑开机后自动取";
                    return LAST_RESULT;
                } catch (Exception e) {
                    LAST_ERR = trunc(String.valueOf(e), 160);
                    LAST_PATH = "none";
                }
            }
            LAST_RESULT = "同步失败：电脑与中转站均不可达（记录保留，稍后自动重试）";
            return LAST_RESULT;
        } finally {
            db.close();
        }
    }

    private static void markAllPushed(BillDatabase db, List<BillDatabase.Rec> items) {
        for (BillDatabase.Rec r : items) db.markPushed(r.id);
    }

    /** 诊断行：一条字符串带齐 App 状态（电脑端 phone_diag.log 直接可读） */
    private static String diagLine(BillDatabase db) {
        StringBuilder sb = new StringBuilder();
        sb.append("v").append(BillListener.VER)
          .append("|").append(BillListener.dev())
          .append("|Android").append(Build.VERSION.RELEASE)
          .append("(SDK").append(Build.VERSION.SDK_INT).append(")")
          .append("|listener:").append(BillListener.BOUND ? 1 : 0)
          .append("|rcv:").append(BillListener.CNT_RECV.get())
          .append("|cap:").append(BillListener.CNT_CAP.get())
          .append("|skip:").append(BillListener.CNT_SKIP.get())
          .append("|unpushed:").append(db.countUnpushed())
          .append("|path:").append(LAST_PATH)
          .append("|res:").append(trunc(LAST_RESULT, 60));
        if (LAST_ERR.length() > 0) sb.append("|err:").append(trunc(LAST_ERR, 100));
        if (BillListener.LAST_EVT_AT == 0) {
            sb.append("|lastEvt:never");
        } else {
            sb.append("|lastEvt:")
              .append((System.currentTimeMillis() - BillListener.LAST_EVT_AT) / 1000).append("s前");
        }
        List<String> evs;
        synchronized (BillListener.EVENTS) {
            evs = new ArrayList<>(BillListener.EVENTS.subList(
                    0, Math.min(5, BillListener.EVENTS.size())));
        }
        for (String e : evs) sb.append(" ~ ").append(trunc(e, 60));
        return sb.toString();
    }

    /** 诊断条目（app=diag，电脑端记日志不入账；中转站侧 text 截 300 字符，关键计数都在最前） */
    private static String diagItem(String diag) {
        return "{\"app\":\"diag\",\"text\":" + jstr(diag)
                + ",\"ts\":" + jstr(BillListener.now())
                + ",\"device\":" + jstr(BillListener.dev()) + "}";
    }

    private static String buildPayload(List<BillDatabase.Rec> items, SharedPreferences sp, String diag) {
        StringBuilder sb = new StringBuilder("{\"items\":[");
        boolean first = true;
        for (BillDatabase.Rec r : items) {
            if (!first) sb.append(',');
            first = false;
            sb.append("{\"text\":").append(jstr(r.text))
              .append(",\"app\":").append(jstr(r.app))
              .append(",\"ts\":").append(jstr(r.ts))
              .append(",\"device\":").append(jstr(sp.getString("device", "android")))
              .append('}');
        }
        if (diag != null) {
            if (!first) sb.append(',');
            sb.append(diagItem(diag));
        }
        return sb.append("]}").toString();
    }

    private static String trunc(String s, int n) {
        if (s == null) return "";
        return s.length() > n ? s.substring(0, n) + "..." : s;
    }

    /** POST JSON，返回响应体；非 200 抛异常（调用方据此走降级路径） */
    private static String post(String urlStr, String body, String auth) throws Exception {
        byte[] b = body.getBytes(StandardCharsets.UTF_8);
        HttpURLConnection c = (HttpURLConnection) new URL(urlStr).openConnection();
        c.setRequestMethod("POST");
        c.setDoOutput(true);
        c.setConnectTimeout(6000);
        c.setReadTimeout(20000);
        c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        if (auth != null) c.setRequestProperty("Authorization", auth);
        c.setFixedLengthStreamingMode(b.length);
        OutputStream o = c.getOutputStream();
        o.write(b);
        o.close();
        int code = c.getResponseCode();
        java.io.InputStream is = code >= 400 ? c.getErrorStream() : c.getInputStream();
        StringBuilder resp = new StringBuilder();
        if (is != null) {
            BufferedReader br = new BufferedReader(
                    new InputStreamReader(is, StandardCharsets.UTF_8));
            String line;
            while ((line = br.readLine()) != null) resp.append(line);
            br.close();
        }
        if (code != 200) throw new IllegalStateException("HTTP " + code + " " + resp);
        return resp.toString();
    }

    private static String jstr(String s) {
        if (s == null) s = "";
        StringBuilder sb = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            if (c == '"' || c == '\\') sb.append('\\');
            if (c < 0x20) sb.append(' ');
            else sb.append(c);
        }
        return sb.append('"').toString();
    }
}
