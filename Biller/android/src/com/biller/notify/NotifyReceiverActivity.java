package com.biller.notify;

import android.app.Activity;
import android.net.Uri;
import android.os.Bundle;
import android.widget.Toast;

// 隐形接收页：MacroDroid「打开网址」动作 → biller://notify?text=...&app=...
// 收到后：存入本地 SQLite → 触发同步 → 立即消失（无界面感知）
public class NotifyReceiverActivity extends Activity {

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        finish(); // 立即退出，用户无感知
        try {
            Uri u = getIntent().getData();
            if (u == null) return;
            String text = u.getQueryParameter("text");
            String app = u.getQueryParameter("app");
            if (text == null || text.trim().isEmpty()) return;
            if (app == null || app.isEmpty()) app = "wechat";

            double amount = BillListener.parseAmount(text);
            String direction = BillListener.directionOf(text);
            String ts = BillListener.now();
            String dev = BillListener.dev();

            BillDatabase db = new BillDatabase(this);
            db.insert(ts, app, text, amount, direction, dev);
            db.close();

            Toast.makeText(this,
                    amount > 0 ? "已捕获 ¥" + amount + " ✓"
                               : "已捕获（无金额）✓",
                    Toast.LENGTH_SHORT).show();

            BillListener.addEvent(BillListener.now() + " [MacroDroid] " + app + " ¥" + amount + " " + BillListener.trunc(text, 50));

            // 触发同步（后台线程）
            new Thread(() -> { try { Sync.sync(this); } catch (Exception ignored) { } }).start();
        } catch (Exception e) {
            try { Toast.makeText(this, "捕获失败: " + e.getMessage(), Toast.LENGTH_SHORT).show(); } catch (Exception ignored) { }
        }
    }
}
