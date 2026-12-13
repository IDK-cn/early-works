package com.biller.notify;

import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;

// v2.4 自愈闹钟接收器（由 BillListener 每 10 分钟调度一次）：
// 1. requestRebind 拉活通知监听——进程被系统杀掉后，闹钟唤醒本进程并请求系统重新绑定监听服务；
// 2. 顺带同步一次离线记录，让"电脑可达时自动上传"更及时。
// 无任何界面/通知栏元素，符合零窗口原则。
public class KeepAliveReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        try {
            BillListener.requestRebind(new ComponentName(ctx, BillListener.class));
        } catch (Exception ignored) { }
        final PendingResult pr = goAsync();
        final Context app = ctx.getApplicationContext();
        new Thread(() -> {
            try { Sync.sync(app); } catch (Exception ignored) { }
            finally { pr.finish(); }
        }).start();
    }
}
