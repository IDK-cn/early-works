package com.biller.notify;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.os.Build;

/**
 * v2.6 自检通知：App 向自己发一条真实系统通知，文本带支付关键词与金额，
 * 让 BillListener 走完整捕获链（通知→监听→入库→同步）。
 * 若记录列表 10 秒内没出现对应条目，即监听链路断裂（授权/绑定/前台拦截），诊断有据。
 */
public final class NotificationHelper {

    private NotificationHelper() {
    }

    private static final String CH = "biller_selftest";

    public static void sendTest(Context ctx) {
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) throw new IllegalStateException("NotificationManager 不可用");

        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CH, "Biller 链路测试",
                    NotificationManager.IMPORTANCE_HIGH);
            ch.setDescription("验证通知监听链路是否工作");
            nm.createNotificationChannel(ch);
        }

        String hhmmss = new java.text.SimpleDateFormat("HHmmss", java.util.Locale.CHINA)
                .format(new java.util.Date());
        String title = "Biller测试";
        String text = "微信支付：已支付¥0.01（链路测试" + hhmmss + "）";

        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(ctx, CH)
                : new Notification.Builder(ctx);
        b.setSmallIcon(android.R.drawable.ic_dialog_info) // 框架图标，无需工程资源
                .setContentTitle(title)
                .setContentText(text)
                .setAutoCancel(true)
                .setWhen(System.currentTimeMillis());
        nm.notify(90001 + (hhmmss.hashCode() & 0x7ff), b.build());
    }
}
