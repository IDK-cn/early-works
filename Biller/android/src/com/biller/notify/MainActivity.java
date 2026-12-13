package com.biller.notify;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.provider.Settings;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {

    private TextView status;
    private TextView counts;
    private EditText url;
    private EditText relayUrl;
    private EditText relayToken;
    private ListView recordsList;
    private TextView dbg;
    private ArrayAdapter<String> recordsAdapter;
    private final List<BillDatabase.Rec> currentRecs = new ArrayList<>();
    private final Handler uiHandler = new Handler();
    private final Runnable refresher = new Runnable() {
        @Override
        public void run() {
            refreshAll();
            uiHandler.postDelayed(this, 3000);
        }
    };

    private boolean listenerEnabled() {
        try {
            String s = Settings.Secure.getString(
                    getContentResolver(), "enabled_notification_listeners");
            return s != null && s.contains(getPackageName());
        } catch (Exception e) {
            return false;
        }
    }

    private void refreshStatus() {
        boolean ok = listenerEnabled();
        boolean bound = BillListener.BOUND;
        if (!ok) {
            status.setText("状态：✗ 未授权！点下面按钮去打开开关");
            status.setTextColor(Color.rgb(255, 200, 100));
        } else if (!bound) {
            status.setText("状态：已授权，但监听服务未连接——"
                    + "重开授权开关可立即拉起；否则等 10 分钟自愈闹钟");
            status.setTextColor(Color.rgb(255, 200, 100));
        } else {
            status.setText("状态：监听运行中 ✓（收到 "
                    + BillListener.CNT_RECV.get() + " · 捕获 "
                    + BillListener.CNT_CAP.get() + " · 跳过 "
                    + BillListener.CNT_SKIP.get() + "）");
            status.setTextColor(Color.rgb(61, 220, 151));
        }
    }

    private void refreshRecords() {
        BillDatabase db = new BillDatabase(this);
        List<BillDatabase.Rec> recs = db.recent(7);
        int unpushed = db.countUnpushed();
        db.close();

        currentRecs.clear();
        currentRecs.addAll(recs);
        int synced = recs.size() - unpushed;
        counts.setText("近7天 " + recs.size() + " 条 · 待同步 " + unpushed + " · 已同步 " + synced
                + " · 长按记录可删除");

        recordsAdapter.clear();
        for (BillDatabase.Rec r : recs) {
            String mark = r.pushed == 1 ? "✓已同步" : "⏳待同步";
            recordsAdapter.add("[" + r.ts.substring(5, 16) + "] "
                    + (r.app.equals("wechat") ? "微信" : "支付宝") + " "
                    + (r.direction.equals("收入") ? "+" : "-") + "¥"
                    + String.format(java.util.Locale.CHINA, "%.2f", r.amount)
                    + "  " + mark);
        }
        if (recs.isEmpty()) recordsAdapter.add("(近7天暂无记录——支付一笔后出现)");
        recordsAdapter.notifyDataSetChanged();
    }

    private void refreshDebug() {
        List<String> evs = BillListener.EVENTS;
        StringBuilder sb = new StringBuilder();
        synchronized (BillListener.EVENTS) {
            for (String e : evs) sb.append(e).append('\n');
        }
        if (sb.length() == 0)
            sb.append("(暂无捕获事件——付款一笔后这里会出现记录；\n若始终为空，说明通知根本没到达本服务，\n通常是权限未授权或微信/支付宝被系统杀后台)");
        dbg.setText(sb.toString());
        refreshStatus();
    }

    private void refreshAll() {
        refreshStatus();
        refreshRecords();
        refreshDebug();
    }

    private void deleteRecordAt(int position) {
        if (position < 0 || position >= currentRecs.size()) return;
        BillDatabase.Rec r = currentRecs.get(position);
        new AlertDialog.Builder(this)
                .setTitle("删除记录")
                .setMessage("删除 " + r.ts + " 的这条记录？")
                .setPositiveButton("删除", (d, w) -> {
                    BillDatabase db = new BillDatabase(this);
                    db.deleteById(r.id);
                    db.close();
                    refreshRecords();
                })
                .setNegativeButton("取消", null)
                .show();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshAll();
        uiHandler.postDelayed(refresher, 3000);
    }

    @Override
    protected void onPause() {
        super.onPause();
        uiHandler.removeCallbacks(refresher);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        ScrollView scroll = new ScrollView(this);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(56, 80, 56, 56);
        root.setBackgroundColor(Color.rgb(16, 20, 28));
        scroll.addView(root);
        setContentView(scroll);

        TextView title = new TextView(this);
        title.setText("Biller 通知监听 v2.6");
        title.setTextSize(24);
        title.setTextColor(Color.WHITE);
        root.addView(title);

        TextView guide = new TextView(this);
        guide.setText("支付通知 → 本地保存 → 双路自动同步：\n\n"
                + "1. 点「打开通知使用权设置」→ Biller记账 → 打开开关\n"
                + "2. 确认电脑面板地址 → 保存\n"
                + "3. 同步顺序：优先直传电脑（家里 Wi-Fi）；\n"
                + "   电脑不可达时自动改传云中转站（任何网络可用），\n"
                + "   电脑开机后面板每 60 秒自动取回，不会丢也不会重\n\n"
                + "v2.6：App 每次同步自动回传运行诊断到电脑面板\n"
                + "（监听是否在跑/收到几条/跳过几条/上次错误），\n"
                + "捕获失败可直接在电脑上远程看原因；\n"
                + "新增「发送测试通知」自检完整监听链路。\n"
                + "微信要打开「设置→新消息通知→通知显示消息详情」，\n"
                + "并把微信/支付宝/Biller 加入电池白名单。");
        guide.setTextSize(15);
        guide.setTextColor(Color.rgb(200, 208, 224));
        guide.setPadding(0, 28, 0, 28);
        root.addView(guide);

        url = new EditText(this);
        SharedPreferences sp = getSharedPreferences("biller", MODE_PRIVATE);
        url.setText(sp.getString("pc_url", "http://192.168.1.100:8787"));
        url.setHint("电脑面板地址（如 http://192.168.1.100:8787）");
        url.setTextColor(Color.WHITE);
        url.setHintTextColor(Color.GRAY);
        root.addView(url);

        relayUrl = new EditText(this);
        relayUrl.setText(sp.getString("relay_url", ""));
        relayUrl.setHint("云中转站地址（可选，如 https://your-relay.example.com/biller）");
        relayUrl.setTextColor(Color.WHITE);
        relayUrl.setHintTextColor(Color.GRAY);
        root.addView(relayUrl);

        relayToken = new EditText(this);
        relayToken.setText(sp.getString("relay_token", ""));
        relayToken.setHint("云中转站令牌（可选）");
        relayToken.setTextColor(Color.WHITE);
        relayToken.setHintTextColor(Color.GRAY);
        root.addView(relayToken);

        Button save = new Button(this);
        save.setText("保存地址");
        root.addView(save);

        Button test = new Button(this);
        test.setText("发送测试数据");
        root.addView(test);

        // v2.6：发一条真实系统通知（App 自己的"测试通知"），走完整监听链：
        // 通知 → 监听服务捕获 → 入库 → 同步。几秒内没出现在记录里 = 监听链断了。
        Button selftest = new Button(this);
        selftest.setText("发送测试通知（验监听链路）");
        selftest.setOnClickListener(v -> {
            try {
                NotificationHelper.sendTest(this);
                status.setText("测试通知已发出——10 秒内看记录列表是否自动出现一条 selftest");
            } catch (Exception e) {
                status.setText("发送失败: " + e);
            }
        });
        root.addView(selftest);

        status = new TextView(this);
        status.setText("状态：检查中…");
        status.setPadding(0, 16, 0, 0);
        root.addView(status);

        Button sync = new Button(this);
        sync.setText("立即同步到电脑");
        sync.setOnClickListener(v -> {
            status.setText("同步中…");
            new Thread(() -> {
                final String r = Sync.sync(getApplicationContext());
                runOnUiThread(() -> {
                    status.setText("同步: " + r);
                    refreshAll();
                });
            }).start();
        });
        root.addView(sync);

        Button perm = new Button(this);
        perm.setText("打开通知使用权设置");
        perm.setOnClickListener(v ->
                startActivity(new Intent("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS")));
        root.addView(perm);

        counts = new TextView(this);
        counts.setTextColor(Color.rgb(160, 200, 255));
        counts.setPadding(0, 24, 0, 8);
        root.addView(counts);

        recordsList = new ListView(this);
        recordsAdapter = new ArrayAdapter<String>(this, android.R.layout.simple_list_item_1) {
            @Override
            public View getView(int position, View convertView, ViewGroup parent) {
                View v = super.getView(position, convertView, parent);
                ((TextView) v).setTextColor(Color.WHITE);
                ((TextView) v).setTextSize(14);
                return v;
            }
        };
        recordsList.setAdapter(recordsAdapter);
        recordsList.setOnItemLongClickListener((parent, view, position, id) -> {
            deleteRecordAt(position);
            return true;
        });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 700);
        recordsList.setLayoutParams(lp);
        root.addView(recordsList);

        TextView dbgTitle = new TextView(this);
        dbgTitle.setText("诊断日志（含被跳过的通知）");
        dbgTitle.setTextColor(Color.WHITE);
        dbgTitle.setPadding(0, 30, 0, 12);
        root.addView(dbgTitle);

        dbg = new TextView(this);
        dbg.setTextColor(Color.rgb(190, 255, 210));
        dbg.setTextSize(13);
        dbg.setPadding(16, 16, 16, 16);
        dbg.setBackgroundColor(Color.rgb(12, 16, 26));
        root.addView(dbg);

        save.setOnClickListener(v -> {
            sp.edit()
              .putString("pc_url", url.getText().toString().trim())
              .putString("relay_url", relayUrl.getText().toString().trim())
              .putString("relay_token", relayToken.getText().toString().trim())
              .apply();
            refreshStatus();
        });

        test.setOnClickListener(v -> {
            status.setText("发送中…");
            new Thread(() -> {
                final String r = BillListener.pushTest(getApplicationContext(),
                        "微信支付：￥1.00（Biller测试）", "wechat");
                runOnUiThread(() -> {
                    status.setText("测试: " + r);
                    refreshAll();
                });
            }).start();
        });
    }
}
