package com.biller.notify;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;

import java.util.ArrayList;
import java.util.List;

public class BillDatabase extends SQLiteOpenHelper {

    private static final String DB_NAME = "biller.db";
    private static final int DB_VERSION = 1;

    public BillDatabase(Context c) {
        super(c, DB_NAME, null, DB_VERSION);
    }

    @Override
    public void onCreate(SQLiteDatabase d) {
        d.execSQL("CREATE TABLE IF NOT EXISTS records("
                + "_id INTEGER PRIMARY KEY AUTOINCREMENT,"
                + "ts TEXT, app TEXT, text TEXT, amount REAL, direction TEXT,"
                + "category TEXT, pushed INTEGER DEFAULT 0, device TEXT)");
    }

    @Override
    public void onUpgrade(SQLiteDatabase d, int oldV, int newV) {
    }

    public long insert(String ts, String app, String text, double amount,
                       String direction, String device) {
        ContentValues v = new ContentValues();
        v.put("ts", ts);
        v.put("app", app);
        v.put("text", text);
        v.put("amount", amount);
        v.put("direction", direction);
        v.put("pushed", 0);
        v.put("device", device);
        return getWritableDatabase().insert("records", null, v);
    }

    public static class Rec {
        public long id;
        public String ts, app, text, direction, category;
        public double amount;
        public int pushed;
    }

    private List<Rec> query(String where, String[] params, String limit) {
        List<Rec> out = new ArrayList<>();
        Cursor c = getReadableDatabase().query(
                "records", null, where, params, null, null, "ts DESC", limit);
        while (c.moveToNext()) {
            Rec r = new Rec();
            r.id = c.getLong(c.getColumnIndexOrThrow("_id"));
            r.ts = c.getString(c.getColumnIndexOrThrow("ts"));
            r.app = c.getString(c.getColumnIndexOrThrow("app"));
            r.text = c.getString(c.getColumnIndexOrThrow("text"));
            r.amount = c.getDouble(c.getColumnIndexOrThrow("amount"));
            r.direction = c.getString(c.getColumnIndexOrThrow("direction"));
            r.category = c.getString(c.getColumnIndexOrThrow("category"));
            r.pushed = c.getInt(c.getColumnIndexOrThrow("pushed"));
            out.add(r);
        }
        c.close();
        return out;
    }

    public List<Rec> unpushedWithAmount() {
        return query("pushed=0 AND amount>0", null, null);
    }

    public List<Rec> recent(int days) {
        return query("ts >= datetime('now','localtime','-" + days + " days')", null, "200");
    }

    public int countUnpushed() {
        Cursor c = getReadableDatabase().rawQuery(
                "SELECT COUNT(*) FROM records WHERE pushed=0", null);
        c.moveToFirst();
        int n = c.getInt(0);
        c.close();
        return n;
    }

    public void markPushed(long id) {
        getWritableDatabase().execSQL("UPDATE records SET pushed=1 WHERE _id=?",
                new Object[]{id});
    }

    public void deleteById(long id) {
        getWritableDatabase().execSQL("DELETE FROM records WHERE _id=?",
                new Object[]{id});
    }

    // 清理：已同步且超过 days 天的记录删除；未同步的永久保留（数据不丢）
    public void cleanup(int days) {
        getWritableDatabase().execSQL(
                "DELETE FROM records WHERE pushed=1 AND ts < datetime('now','localtime','-" + days + " days')");
    }
}
