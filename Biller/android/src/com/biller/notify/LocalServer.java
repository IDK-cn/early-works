package com.biller.notify;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.util.HashMap;

// 仅监听 127.0.0.1:8788 —— 供 MacroDroid 的 HTTP GET 动作在同一部手机上调用
// 收到 → 存本地 SQLite → 触发同步。本机回环地址，无网络安全策略问题。
public class LocalServer {
    private static ServerSocket server;
    private static Thread thread;

    public static void start(BillListener listener) {
        stop();
        thread = new Thread(() -> {
            try {
                server = new ServerSocket(8788, 50, InetAddress.getByName("127.0.0.1"));
                BillListener.addEvent(BillListener.now() + " 本地接收服务就绪 (127.0.0.1:8788)");
                while (!server.isClosed()) {
                    Socket s = server.accept();
                    handle(s, listener);
                }
            } catch (Exception e) {
                BillListener.addEvent("本地服务: " + e.getMessage());
            }
        });
        thread.setDaemon(true);
        thread.start();
    }

    public static void stop() {
        try { if (server != null && !server.isClosed()) server.close(); } catch (Exception ignored) { }
    }

    private static void handle(Socket s, BillListener listener) {
        try {
            BufferedReader br = new BufferedReader(
                    new InputStreamReader(s.getInputStream(), "UTF-8"));
            String line = br.readLine(); // GET /notify?... HTTP/1.1
            String reply = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK";
            s.getOutputStream().write(reply.getBytes("UTF-8"));
            s.getOutputStream().flush();
            s.close();
            if (line == null) return;

            int q = line.indexOf('?');
            if (q < 0) return;
            int end = line.indexOf(' ', q);
            String query = line.substring(q + 1, end > q ? end : line.length());

            HashMap<String, String> params = new HashMap<>();
            for (String pair : query.split("&")) {
                int eq = pair.indexOf('=');
                if (eq <= 0) continue;
                String k = URLDecoder.decode(pair.substring(0, eq), "UTF-8");
                String v = URLDecoder.decode(pair.substring(eq + 1), "UTF-8");
                params.put(k, v);
            }
            String text = params.get("text");
            String app = params.get("app");
            if (text == null || text.trim().isEmpty()) return;
            if (app == null || app.isEmpty()) app = "wechat";

            double amount = BillListener.parseAmount(text);
            String direction = BillListener.directionOf(text);
            String ts = BillListener.now();
            BillDatabase db = new BillDatabase(listener);
            db.insert(ts, app, text, amount, direction, BillListener.dev());
            db.close();

            if (amount > 0) {
                BillListener.addEvent(BillListener.now() + " [MacroDroid] " + app
                        + " ¥" + amount + " " + BillListener.trunc(text, 50));
                Thread t = new Thread(() -> { try { Sync.sync(listener); } catch (Exception ignored) { } });
                t.start();
            } else {
                BillListener.addEvent(BillListener.now() + " [MacroDroid-无金额] " + app
                        + " " + BillListener.trunc(text, 50));
            }
        } catch (Exception ignored) {
        }
    }
}
