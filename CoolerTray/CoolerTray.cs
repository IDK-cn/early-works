// CoolerTray.cs
// 外接显示器使用中、蓝牙散热器未连接时提醒"忘插电"的托盘小程序（零依赖，.NET Framework 4.x + PowerShell 5.1 WinRT 蓝牙）
// 编译: build.cmd

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

namespace CoolerTray
{
    // ---------- 配置 ----------
    public class Config
    {
        public string DeviceName { get; set; }
        public string DeviceMac { get; set; }
        public bool AutoConnect { get; set; }
        public string BleService { get; set; }
        public string BleChar { get; set; }
        public string BleHex { get; set; }
        public int PollSeconds { get; set; }
        public int RemindMinutes { get; set; }
        public Config()
        {
            DeviceName = ""; DeviceMac = ""; AutoConnect = true;
            BleService = ""; BleChar = ""; BleHex = ""; PollSeconds = 3;
            RemindMinutes = 10;
        }
    }

    // ---------- 可写目录 ----------
    static class Dirs
    {
        public static string EnsureWritable(params string[] candidates)
        {
            foreach (string c in candidates)
            {
                try
                {
                    Directory.CreateDirectory(c);
                    string probe = Path.Combine(c, ".probe");
                    File.WriteAllText(probe, "x");
                    File.Delete(probe);
                    return c;
                }
                catch { }
            }
            throw new InvalidOperationException("no writable directory");
        }
    }

    static class App
    {
        public static readonly string ScriptDir =
            Dirs.EnsureWritable(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "CoolerTray"),
                Path.Combine(Path.GetTempPath(), "CoolerTray"));
        public static readonly string ConfigDir =
            Dirs.EnsureWritable(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "CoolerTray"),
                Path.Combine(Path.GetTempPath(), "CoolerTray"));
        public static string ConfigPath { get { return Path.Combine(ConfigDir, "config.json"); } }
        public static string LogPath { get { return Path.Combine(ScriptDir, "log.txt"); } }
    }

    static class Log
    {
        static readonly object gate = new object();
        public static void Write(string msg)
        {
            try
            {
                lock (gate)
                {
                    string p = App.LogPath;
                    if (File.Exists(p) && new FileInfo(p).Length > 512 * 1024)
                    {
                        string old = File.ReadAllText(p, Encoding.UTF8);
                        if (old.Length > 100 * 1024) old = old.Substring(old.Length - 100 * 1024);
                        File.WriteAllText(p, old, Encoding.UTF8);
                    }
                    File.AppendAllText(p, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + msg + "\r\n", Encoding.UTF8);
                }
            }
            catch { }
        }
    }

    // ---------- 配置读写 ----------
    static class ConfigStore
    {
        static JavaScriptSerializer Json = new JavaScriptSerializer();
        public static Config Load()
        {
            Config cfg = new Config();
            try
            {
                if (File.Exists(App.ConfigPath))
                {
                    Config c = Json.Deserialize<Config>(File.ReadAllText(App.ConfigPath, Encoding.UTF8));
                    if (c != null) cfg = c;
                }
            }
            catch (Exception ex) { Log.Write("config load: " + ex.Message); }
            if (cfg.PollSeconds < 2) cfg.PollSeconds = 2;
            if (cfg.RemindMinutes < 0) cfg.RemindMinutes = 10;
            if (cfg.DeviceMac == null) cfg.DeviceMac = "";
            if (cfg.DeviceName == null) cfg.DeviceName = "";
            if (cfg.BleService == null) cfg.BleService = "";
            if (cfg.BleChar == null) cfg.BleChar = "";
            if (cfg.BleHex == null) cfg.BleHex = "";
            return cfg;
        }
        public static void Save(Config cfg)
        {
            try { File.WriteAllText(App.ConfigPath, Json.Serialize(cfg), Encoding.UTF8); }
            catch (Exception ex) { Log.Write("config save: " + ex.Message); }
        }
    }

    // ---------- PowerShell 助手 ----------
    static class PsRunner
    {
        public static string ScriptPath { get { return Path.Combine(App.ScriptDir, "bt_helper.ps1"); } }

        public static void EnsureScript()
        {
            string src = null;
            var asm = System.Reflection.Assembly.GetExecutingAssembly();
            foreach (string name in asm.GetManifestResourceNames())
            {
                if (name.EndsWith("bt_helper.ps1"))
                {
                    using (var s = asm.GetManifestResourceStream(name))
                    using (var r = new StreamReader(s, Encoding.UTF8))
                        src = r.ReadToEnd();
                    break;
                }
            }
            if (src == null) throw new InvalidOperationException("embedded bt_helper.ps1 not found");
            bool need = true;
            try
            {
                if (File.Exists(ScriptPath) && File.ReadAllText(ScriptPath, Encoding.UTF8) == src) need = false;
            }
            catch { }
            if (need) File.WriteAllText(ScriptPath, src, new UTF8Encoding(true));
        }

        // 返回 stdout；超时杀进程
        public static void Run(string mode, Dictionary<string, string> args, int timeoutMs,
            out string stdout, out string stderr)
        {
            EnsureScript();
            StringBuilder sb = new StringBuilder();
            sb.Append("-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"").Append(ScriptPath).Append("\"");
            sb.Append(" -Mode ").Append(mode);
            if (args != null)
                foreach (KeyValuePair<string, string> kv in args)
                    sb.Append(" -").Append(kv.Key).Append(" \"").Append(kv.Value ?? "").Append("\"");
            var psi = new ProcessStartInfo();
            psi.FileName = Environment.GetFolderPath(Environment.SpecialFolder.System) +
                "\\WindowsPowerShell\\v1.0\\powershell.exe";
            psi.Arguments = sb.ToString();
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;

                string so = "", se = "";
                using (Process p = Process.Start(psi))
                {
                    var errLock = new object();
                    p.ErrorDataReceived += (s, e) => { if (e.Data != null) { lock (errLock) { se += e.Data + "\n"; } } };
                    Task<string> soTask = Task.Factory.StartNew(() => p.StandardOutput.ReadToEnd());
                    p.BeginErrorReadLine();
                    if (!p.WaitForExit(timeoutMs))
                    {
                        try { p.Kill(); } catch { }
                        se += "[timeout]";
                    }
                    // 防止被杀子进程 stdout 管道未闭合导致 ReadToEnd 永久阻塞
                    try { if (!soTask.Wait(8000)) { try { p.Kill(); } catch { } } } catch { }
                    try { so = soTask.Result; } catch { so = ""; }
                    try { p.WaitForExit(1000); } catch { }
                }
                stdout = so; stderr = se;
        }

        public static Dictionary<string, object> RunJson(string mode, Dictionary<string, string> args,
            int timeoutMs, out string err)
        {
            err = null;
            string so, se;
            try { Run(mode, args, timeoutMs, out so, out se); }
            catch (Exception ex) { err = ex.Message; return null; }
            string t = so == null ? "" : so.Trim();
            if (t.Length == 0) { err = "no output" + (se == null || se.Trim().Length == 0 ? "" : (": " + se.Trim())); return null; }
            int i = t.IndexOf('{');
            if (i < 0) { err = t; return null; }
            string json = t.Substring(i);
            try
            {
                var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
                if (d == null) { err = json; return null; }
                object e2;
                if (d.TryGetValue("error", out e2) && e2 != null && e2.ToString().Length > 0)
                { err = e2.ToString(); return null; }
                return d;
            }
            catch (Exception ex) { err = "parse: " + ex.Message; return null; }
        }
    }

    // ---------- 蓝牙设备 ----------
    public class BtDevice
    {
        public string Name = "";
        public string Id = "";
        public string Mac = "";
        public bool Connected;
    }

    static class Bt
    {
        public static string NormMac(string s)
        {
            if (s == null) return "";
            StringBuilder sb = new StringBuilder();
            foreach (char ch in s) if (Uri.IsHexDigit(ch)) sb.Append(char.ToUpperInvariant(ch));
            return sb.ToString();
        }

        public static List<BtDevice> ParseDevices(Dictionary<string, object> data)
        {
            var res = new List<BtDevice>();
            if (data == null) return res;
            object devs;
            if (!data.TryGetValue("devices", out devs) || devs == null) return res;
            var arr = devs as System.Collections.IEnumerable;
            if (arr == null) return res;
            foreach (object o in arr)
            {
                var d = o as Dictionary<string, object>;
                if (d == null) continue;
                var b = new BtDevice();
                object v;
                if (d.TryGetValue("name", out v) && v != null) b.Name = v.ToString();
                if (d.TryGetValue("id", out v) && v != null) b.Id = v.ToString();
                if (d.TryGetValue("mac", out v) && v != null) b.Mac = NormMac(v.ToString());
                if (d.TryGetValue("connected", out v) && v != null)
                { try { b.Connected = Convert.ToBoolean(v); } catch { } }
                if (b.Mac.Length == 0 && b.Name.Length == 0) continue;
                res.Add(b);
            }
            return res;
        }

        public static List<BtDevice> Dedupe(List<BtDevice> list)
        {
            var res = new List<BtDevice>();
            foreach (var d in list)
            {
                if (d.Mac.Length > 0)
                {
                    BtDevice ex = null;
                    foreach (var x in res) if (x.Mac == d.Mac) { ex = x; break; }
                    if (ex != null)
                    {
                        if (d.Connected && !ex.Connected) { res.Remove(ex); res.Add(d); }
                        continue;
                    }
                }
                res.Add(d);
            }
            return res;
        }
    }

    // ---------- 显示器 ----------
    static class MonitorWatch
    {
        delegate bool MonitorEnumDelegate(IntPtr hMonitor, IntPtr hdcMonitor, ref RECT lprcMonitor, IntPtr dwData);
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr lprcClip, MonitorEnumDelegate lpfnEnum, IntPtr dwData);
        [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
        struct RECT { public int Left, Top, Right, Bottom; }
        static int _count;
        static bool Cb(IntPtr h, IntPtr hdc, ref RECT r, IntPtr d) { _count++; return true; }
        public static int CountMonitors()
        {
            _count = 0;
            EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, Cb, IntPtr.Zero);
            return _count;
        }

        public static bool ClassifyExternal(int monitorCount, string wmiJson)
        {
            if (!string.IsNullOrEmpty(wmiJson))
            {
                try
                {
                    var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(wmiJson);
                    if (d != null)
                    {
                        object empty;
                        bool wmiEmpty = false;
                        if (d.TryGetValue("wmiEmpty", out empty) && empty != null) wmiEmpty = Convert.ToBoolean(empty);
                        if (!wmiEmpty)
                        {
                            object ea;
                            if (d.TryGetValue("externalActive", out ea) && ea != null)
                                return Convert.ToBoolean(ea);
                        }
                    }
                }
                catch { }
            }
            return monitorCount >= 2;
        }
    }

    // ---------- 自检 ----------
    static class SelfTest
    {
        public static void Run()
        {
            try { Console.OutputEncoding = Encoding.UTF8; } catch { }
            int n = MonitorWatch.CountMonitors();
            Console.WriteLine("monitorCount=" + n);
            string err;
            var wmi = PsRunner.RunJson("wmi", null, 20000, out err);
            string wmiJson = "";
            if (wmi != null) wmiJson = new JavaScriptSerializer().Serialize(wmi);
            Console.WriteLine("wmiErr=" + (err == null ? "" : err));
            Console.WriteLine("wmi=" + wmiJson);
            Console.WriteLine("externalInUse=" + MonitorWatch.ClassifyExternal(n, wmiJson));
            var bt = PsRunner.RunJson("list", null, 30000, out err);
            Console.WriteLine("btErr=" + (err == null ? "" : err));
            if (bt != null)
            {
                var devs = Bt.ParseDevices(bt);
                Console.WriteLine("btDevices=" + devs.Count);
                foreach (var d in Bt.Dedupe(devs))
                    Console.WriteLine("  " + (d.Connected ? "[已连接] " : "[未连接] ") + d.Name + " mac=" + d.Mac);
            }
        }
    }

    // ---------- 托盘主程序 ----------
    class TrayApp : ApplicationContext
    {
        const string RunKeyPath = "Software\\Microsoft\\Windows\\CurrentVersion\\Run";
        const string RunValueName = "CoolerTray";

        Config cfg;
        NotifyIcon tray;
        ContextMenuStrip menu;
        ToolStripMenuItem miStatus, miDetect, miAuto, miAutoRun, miLog;
        ToolStripMenuItem miDevicesHost; // "选择散热器"下拉宿主
        Form ui; // UI 线程封送用
        System.Threading.Timer timer;

        int lastCount = -1;
        bool extInUse = false;
        bool coolerConnected = false;
        bool warnedNoDevice = false;
        DateTime lastClassifyAt = DateTime.MinValue;
        DateTime lastConnectAttempt = DateTime.MinValue;
        DateTime lastRemindAt = DateTime.MinValue;
        bool stintReminded = false;
        AlertForm alert;            // 未连接警示窗（UI 线程创建）
        int missStreak = 0;         // 连续"未连接"tick 数（防瞬断闪烁）
        bool connecting = false;    // 后台连接尝试进行中
        int curPeriod = 3;          // 当前 tick 周期（秒），Retune 动态调整
        IntPtr procHandle = IntPtr.Zero;
        const int SlowSeconds = 600;       // 散热器已连接后的检测周期：10 分钟
        const int IdleScreenSeconds = 10;  // 无外接屏时的查屏周期
        DateTime btCacheAt = DateTime.MinValue;
        List<BtDevice> btCache;
        int busy = 0;
        Icon iconIdle, iconWait, iconRun;

        public TrayApp()
        {
            cfg = ConfigStore.Load();

            ui = new Form();
            ui.ShowInTaskbar = false;
            ui.WindowState = FormWindowState.Minimized;
            ui.Opacity = 0;
            var _h = ui.Handle; // 强制创建句柄

            iconIdle = MakeIcon(Color.FromArgb(150, 150, 150));
            iconWait = MakeIcon(Color.FromArgb(235, 160, 40));
            iconRun = MakeIcon(Color.FromArgb(60, 170, 80));

            menu = new ContextMenuStrip();
            miStatus = new ToolStripMenuItem("正在初始化…");
            miStatus.Enabled = false;
            menu.Items.Add(miStatus);
            menu.Items.Add(new ToolStripSeparator());

            miDetect = new ToolStripMenuItem("立即检测");
            miDetect.Click += (s, e) => { ForceDetect(); };
            menu.Items.Add(miDetect);

            miDevicesHost = new ToolStripMenuItem("选择散热器设备");
            miDevicesHost.DropDownOpening += (s, e) => { RefreshDeviceMenu(); };
            menu.Items.Add(miDevicesHost);

            miAuto = new ToolStripMenuItem("外接显示器时自动连接散热器");
            miAuto.Checked = cfg.AutoConnect;
            miAuto.Click += (s, e) =>
            {
                cfg.AutoConnect = !cfg.AutoConnect;
                miAuto.Checked = cfg.AutoConnect;
                ConfigStore.Save(cfg);
                Log.Write("autoConnect=" + cfg.AutoConnect);
            };
            menu.Items.Add(miAuto);

            menu.Items.Add(new ToolStripSeparator());
            miAutoRun = new ToolStripMenuItem("开机自启");
            miAutoRun.Checked = GetAutoStart();
            miAutoRun.Click += (s, e) =>
            {
                bool on = !GetAutoStart();
                SetAutoStart(on);
                miAutoRun.Checked = on;
                Balloon(on ? "已设置开机自启" : "已取消开机自启", ToolTipIcon.Info);
            };
            menu.Items.Add(miAutoRun);

            miLog = new ToolStripMenuItem("打开日志");
            miLog.Click += (s, e) =>
            {
                try
                {
                    if (!File.Exists(App.LogPath)) File.WriteAllText(App.LogPath, "", Encoding.UTF8);
                    Process.Start(new ProcessStartInfo("notepad.exe", "\"" + App.LogPath + "\"") { UseShellExecute = true });
                }
                catch { }
            };
            menu.Items.Add(miLog);

            var miBtSettings = new ToolStripMenuItem("打开蓝牙设置");
            miBtSettings.Click += (s, e) =>
            {
                try { Process.Start(new ProcessStartInfo("ms-settings:bluetooth") { UseShellExecute = true }); }
                catch { }
            };
            menu.Items.Add(miBtSettings);

            var miExit = new ToolStripMenuItem("退出");
            miExit.Click += (s, e) => { ExitApp(); };
            menu.Items.Add(miExit);

            tray = new NotifyIcon();
            tray.Icon = iconIdle;
            tray.Text = "CoolerTray";
            tray.ContextMenuStrip = menu;
            tray.Visible = true;
            tray.DoubleClick += (s, e) => { ForceDetect(); };

            curPeriod = Math.Max(2, cfg.PollSeconds); // 开机/未连接阶段高频
            procHandle = Process.GetCurrentProcess().Handle;
            timer = new System.Threading.Timer(Tick, null, 1500, curPeriod * 1000);
            Log.Write("started, pid=" + Process.GetCurrentProcess().Id);
        }

        void ExitApp()
        {
            try { timer.Dispose(); } catch { }
            try { var a = alert; alert = null; if (a != null) { a.Close(); a.Dispose(); } } catch { }
            try { tray.Visible = false; tray.Dispose(); } catch { }
            Application.Exit();
        }

        void ForceDetect()
        {
            lastCount = -1;
            curPeriod = -1; // 强制下次 tick 重算周期
            try { timer.Change(0, Math.Max(2, cfg.PollSeconds) * 1000); } catch { }
        }

        // 空闲内存裁剪：GC 后把工作集页换出，任务管理器占用降到最低
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetProcessWorkingSetSize(IntPtr hProcess, IntPtr dwMinimumWorkingSetSize, IntPtr dwMaximumWorkingSetSize);

        void TrimMemory()
        {
            try { GC.Collect(2, GCCollectionMode.Forced); GC.WaitForPendingFinalizers(); GC.Collect(2, GCCollectionMode.Forced); } catch { }
            try
            {
                if (!SetProcessWorkingSetSize(GetCurrentProcess(), (IntPtr)(-1), (IntPtr)(-1)))
                    Log.Write("trim failed err=" + Marshal.GetLastWin32Error());
            }
            catch { }
        }

        // 按状态动态调频：无外接屏 10s 查屏；外接+未连接 高频（开机回连期）；连接成功后 10 分钟
        void Retune()
        {
            int want = !extInUse ? IdleScreenSeconds
                     : (coolerConnected ? SlowSeconds : Math.Max(2, cfg.PollSeconds));
            if (want == curPeriod) return;
            Log.Write("period " + curPeriod + "s -> " + want + "s (" + (extInUse ? "external" : "no-ext") + (coolerConnected ? ", connected" : ", disconnected") + ")");
            curPeriod = want;
            try { timer.Change(want * 1000, want * 1000); } catch { }
        }

        // ---------- 后台轮询 ----------
        void Tick(object state)
        {
            if (Interlocked.Exchange(ref busy, 1) == 1) return;
            try
            {
                int n = MonitorWatch.CountMonitors();
                bool countChanged = (n != lastCount);
                bool needClassify = countChanged || (DateTime.Now - lastClassifyAt).TotalSeconds > 60;
                if (needClassify)
                {
                    string err;
                    var wmi = PsRunner.RunJson("wmi", null, 20000, out err);
                    string wmiJson = wmi != null ? new JavaScriptSerializer().Serialize(wmi) : "";
                    if (err != null) Log.Write("wmi: " + err);
                    bool ext = MonitorWatch.ClassifyExternal(n, wmiJson);
                    lastClassifyAt = DateTime.Now;
                    if (ext != extInUse)
                    {
                        Log.Write("external " + extInUse + " -> " + ext + " (monitors=" + n + ")");
                        extInUse = ext;
                        if (!extInUse) stintReminded = false; // 外接 stint 结束，下次出现重新允许提醒
                    }
                    lastCount = n;
                }
                if (extInUse) CheckCooler();
                UpdateStatusUi();
                Retune();
                TrimMemory();
            }
            catch (Exception ex) { Log.Write("tick: " + ex.Message); }
            finally { Interlocked.Exchange(ref busy, 0); }
        }

        List<BtDevice> GetDevicesCached(int ttlSec, out string err)
        {
            err = null;
            if (btCache != null && (DateTime.Now - btCacheAt).TotalSeconds < ttlSec) return btCache;
            var d = PsRunner.RunJson("list", null, 30000, out err);
            if (d == null) return btCache; // 失败沿用旧缓存
            btCache = Bt.ParseDevices(d);
            btCacheAt = DateTime.Now;
            return btCache;
        }

        BtDevice FindCooler(List<BtDevice> list)
        {
            if (list == null) return null;
            string mac = Bt.NormMac(cfg.DeviceMac);
            if (mac.Length >= 12)
                foreach (var d in list) if (d.Mac == mac) return d;
            string nm = cfg.DeviceName;
            if (!string.IsNullOrWhiteSpace(nm))
                foreach (var d in list) if (d.Name.IndexOf(nm, StringComparison.OrdinalIgnoreCase) >= 0) return d;
            return null;
        }

        void CheckCooler()
        {
            if (Bt.NormMac(cfg.DeviceMac).Length < 12 && string.IsNullOrWhiteSpace(cfg.DeviceName))
            {
                if (!warnedNoDevice)
                {
                    warnedNoDevice = true;
                    Balloon("CoolerTray：尚未选择散热器设备\n右键托盘图标 → 选择散热器设备", ToolTipIcon.Warning, 8000);
                }
                return;
            }
            string err;
            int ttl = coolerConnected ? 30 : 10;
            var list = Bt.Dedupe(GetDevicesCached(ttl, out err));
            if (err != null && list == null) { Log.Write("bt list: " + err); return; }
            var t = FindCooler(list);
            if (t != null && t.Connected)
            {
                missStreak = 0;
                if (!coolerConnected)
                {
                    coolerConnected = true;
                    stintReminded = false;
                    Log.Write("cooler connected: " + t.Name);
                }
                if (alert != null) CloseAlert(true); // 散热器在位 → 警示窗自动关闭
                return;
            }
            // 外接屏使用中、散热器未连接（未上电，或上电但蓝牙没回连）
            coolerConnected = false;
            missStreak++;
            if (missStreak >= 2) ShowAlert(t); // 连续 2 次未连接才弹（防蓝牙瞬断闪烁），约 6 秒
            if (cfg.AutoConnect && t != null && !connecting
                && (DateTime.Now - lastConnectAttempt).TotalSeconds >= 60)
                StartConnectAttempt(t); // 后台重连，不阻塞弹窗
        }

        void ShowAlert(BtDevice t)
        {
            if (alert != null) return; // 已在场，无需重弹
            if (stintReminded)
            {
                if (cfg.RemindMinutes <= 0) return; // 0 = 手动关闭后本次外接时段不再弹
                if ((DateTime.Now - lastRemindAt).TotalMinutes < cfg.RemindMinutes) return;
            }
            stintReminded = true;
            lastRemindAt = DateTime.Now;
            string name = t != null ? t.Name : cfg.DeviceName;
            SafeUi(delegate
            {
                try
                {
                    alert = new AlertForm(name, delegate { CloseAlert(false); });
                    alert.Show();
                    Log.Write("alert show: cooler missing while external in use");
                }
                catch (Exception ex) { Log.Write("alert show: " + ex.Message); }
            });
        }

        void CloseAlert(bool auto)
        {
            SafeUi(delegate
            {
                var a = alert;
                alert = null;
                if (a == null) return;
                try { a.Close(); a.Dispose(); } catch { }
                Log.Write("alert close: " + (auto ? "auto (cooler connected)" : "manual"));
            });
        }

        void StartConnectAttempt(BtDevice t)
        {
            connecting = true;
            lastConnectAttempt = DateTime.Now;
            string name = t.Name, mac = t.Mac;
            Log.Write("connecting " + name + " " + mac);
            ThreadPool.QueueUserWorkItem(delegate
            {
                var args = new Dictionary<string, string>();
                args["Address"] = mac;
                string err;
                var r = PsRunner.RunJson("connect", args, 45000, out err);
                bool ok = false;
                if (r != null)
                {
                    object c;
                    if (r.TryGetValue("connected", out c) && c != null) { try { ok = Convert.ToBoolean(c); } catch { } }
                    object e2;
                    if (r.TryGetValue("err", out e2) && e2 != null && e2.ToString().Length > 0) Log.Write("connect err: " + e2);
                }
                else Log.Write("connect fail: " + err);
                SafeUi(delegate
                {
                    connecting = false;
                    btCacheAt = DateTime.MinValue; // 下个 tick 立即重新枚举确认真实状态
                    if (ok)
                    {
                        coolerConnected = true;
                        missStreak = 0;
                        stintReminded = false;
                        CloseAlert(true);
                        Balloon("已自动连接散热器：" + name, ToolTipIcon.Info);
                        Log.Write("connected " + name);
                    }
                    else Log.Write("connect failed " + name);
                });
            });
        }

        void RefreshDeviceMenu()
        {
            miDevicesHost.DropDownItems.Clear();
            var loading = new ToolStripMenuItem("（读取蓝牙列表…）");
            loading.Enabled = false;
            miDevicesHost.DropDownItems.Add(loading);
            ThreadPool.QueueUserWorkItem(delegate
            {
                string err;
                var list = Bt.Dedupe(GetDevicesCached(15, out err));
                SafeUi(delegate
                {
                    miDevicesHost.DropDownItems.Clear();
                    if (list == null)
                    {
                        var e1 = new ToolStripMenuItem("读取失败" + (err == null ? "" : ("：" + err)));
                        e1.Enabled = false;
                        miDevicesHost.DropDownItems.Add(e1);
                    }
                    else if (list.Count == 0)
                    {
                        var e1 = new ToolStripMenuItem("（没有已配对的蓝牙设备）");
                        e1.Enabled = false;
                        miDevicesHost.DropDownItems.Add(e1);
                    }
                    else
                    {
                        string wantMac = Bt.NormMac(cfg.DeviceMac);
                        foreach (var d in list)
                        {
                            string name = d.Name.Length == 0 ? "(未命名设备)" : d.Name;
                            string text = (d.Connected ? "● " : "○ ") + name + "  [" + MacFmt(d.Mac) + "]";
                            var item = new ToolStripMenuItem(text);
                            item.Checked = d.Mac.Length >= 12 && d.Mac == wantMac;
                            var cap = d;
                            item.Click += delegate
                            {
                                cfg.DeviceMac = cap.Mac;
                                cfg.DeviceName = cap.Name;
                                ConfigStore.Save(cfg);
                                warnedNoDevice = false;
                                coolerConnected = cap.Connected;
                                stintReminded = false;
                                btCacheAt = DateTime.MinValue;
                                curPeriod = -1; // 下个 tick 按新设备状态重算周期
                                ForceDetect();
                                Balloon("散热器设备已设为：" + cap.Name, ToolTipIcon.Info);
                                Log.Write("device set: " + cap.Name + " " + cap.Mac);
                            };
                            miDevicesHost.DropDownItems.Add(item);
                        }
                    }
                    miDevicesHost.DropDownItems.Add(new ToolStripSeparator());
                    var rf = new ToolStripMenuItem("刷新蓝牙列表");
                    rf.Click += delegate { btCacheAt = DateTime.MinValue; GetDevicesCached(0, out err); RefreshDeviceMenu(); };
                    miDevicesHost.DropDownItems.Add(rf);
                    var st = new ToolStripMenuItem("打开蓝牙设置…");
                    st.Click += delegate { try { Process.Start(new ProcessStartInfo("ms-settings:bluetooth") { UseShellExecute = true }); } catch { } };
                    miDevicesHost.DropDownItems.Add(st);
                });
            });
        }

        string MacFmt(string mac)
        {
            if (mac == null || mac.Length != 12) return mac == null ? "" : mac;
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 12; i += 2)
            {
                if (i > 0) sb.Append(':');
                sb.Append(mac.Substring(i, 2));
            }
            return sb.ToString();
        }

        void SafeUi(Action a)
        {
            try
            {
                if (ui.IsDisposed) return;
                ui.BeginInvoke(a);
            }
            catch { }
        }

        void UpdateStatusUi()
        {
            string disp = extInUse ? "外接显示器使用中" : "仅内屏";
            string cooler;
            if (Bt.NormMac(cfg.DeviceMac).Length < 12 && string.IsNullOrWhiteSpace(cfg.DeviceName)) cooler = "未配置";
            else cooler = coolerConnected ? "已连接" : (extInUse ? "未连接" : "待机");
            string tip = "显示器: " + disp + " | 散热器: " + cooler;
            Icon ic = iconIdle;
            if (extInUse) ic = coolerConnected ? iconRun : iconWait;
            SafeUi(delegate
            {
                miStatus.Text = "显示器: " + disp + " | 散热器: " + cooler;
                tray.Text = "CoolerTray — " + tip;
                if (tray.Icon != ic) tray.Icon = ic;
            });
        }

        void Balloon(string text, ToolTipIcon icon) { Balloon(text, icon, 4000); }

        void Balloon(string text, ToolTipIcon icon, int ms)
        {
            SafeUi(delegate { try { tray.ShowBalloonTip(ms, "CoolerTray", text, icon); } catch { } });
        }

        Icon MakeIcon(Color color)
        {
            using (var bmp = new Bitmap(32, 32))
            {
                using (var g = Graphics.FromImage(bmp))
                {
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    using (var ring = new Pen(Color.FromArgb(90, 90, 90), 2.5f))
                        g.DrawEllipse(ring, 3, 3, 26, 26);
                    for (int i = 0; i < 3; i++)
                    {
                        g.ResetTransform();
                        g.TranslateTransform(16f, 16f);
                        g.RotateTransform(i * 120f);
                        using (var b = new SolidBrush(color))
                            g.FillEllipse(b, -3.5f, -12.5f, 7f, 11f);
                    }
                    g.ResetTransform();
                    using (var b = new SolidBrush(Color.FromArgb(70, 70, 70)))
                        g.FillEllipse(b, 13.5f, 13.5f, 5f, 5f);
                }
                return Icon.FromHandle(bmp.GetHicon());
            }
        }

        static bool GetAutoStart()
        {
            try
            {
                using (var k = Registry.CurrentUser.OpenSubKey(RunKeyPath))
                    return k != null && k.GetValue(RunValueName) != null;
            }
            catch { return false; }
        }

        static void SetAutoStart(bool on)
        {
            try
            {
                using (var k = Registry.CurrentUser.CreateSubKey(RunKeyPath))
                {
                    if (on) k.SetValue(RunValueName, "\"" + Application.ExecutablePath + "\"");
                    else k.DeleteValue(RunValueName, false);
                }
            }
            catch (Exception ex) { Log.Write("autostart: " + ex.Message); }
        }
    }

    static class Program
    {
        [STAThread]
        static void Main(string[] args)
        {
            if (args != null && args.Length > 0 && (args[0] == "--test" || args[0] == "/test"))
            {
                SelfTest.Run();
                return;
            }
            bool createdNew;
            using (var mutex = new Mutex(true, "CoolerTray_SingleInstance", out createdNew))
            {
                if (!createdNew) return;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new TrayApp());
            }
        }
    }

    /// <summary>未连接警示窗：置顶、不抢焦点（游戏/打字不被打断），点"我知道了"手动关闭。</summary>
    class AlertForm : Form
    {
        public AlertForm(string coolerName, Action onDismiss)
        {
            Text = "散热器未连接"; // 窗口标题同时用于外部自动化识别
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            TopMost = true;
            Size = new Size(392, 172);
            BackColor = Color.White;
            var wa = Screen.PrimaryScreen.WorkingArea;
            Location = new Point(wa.Right - Width - 24, wa.Bottom - Height - 24);

            var top = new Panel { Dock = DockStyle.Top, Height = 44, BackColor = Color.FromArgb(192, 43, 43) };
            var title = new Label
            {
                Text = "⚠  散热器未连接",
                ForeColor = Color.White,
                BackColor = Color.Transparent,
                Font = new Font("Microsoft YaHei", 12.5f, FontStyle.Bold),
                AutoSize = true,
                Location = new Point(14, 9)
            };
            top.Controls.Add(title);
            Controls.Add(top);

            var body = new Label
            {
                Text = "外接显示器使用中，散热器" + (string.IsNullOrEmpty(coolerName) ? "" : "（" + coolerName + "）") + "未连接。\n可能忘记插散热器电源了——插上电源后会自动重连并关闭本提醒。",
                Font = new Font("Microsoft YaHei", 9.5f),
                ForeColor = Color.FromArgb(60, 60, 60),
                Location = new Point(16, 58),
                Size = new Size(364, 58)
            };
            Controls.Add(body);

            var btn = new Button
            {
                Text = "我知道了",
                Font = new Font("Microsoft YaHei", 9.5f),
                Size = new Size(116, 34),
                Location = new Point(Width - 130, Height - 46),
                BackColor = Color.FromArgb(192, 43, 43),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat,
                Cursor = Cursors.Hand
            };
            btn.FlatAppearance.BorderSize = 0;
            btn.Click += (s, e) => { if (onDismiss != null) onDismiss(); };
            Controls.Add(btn);
        }

        protected override CreateParams CreateParams
        {
            get
            {
                var cp = base.CreateParams;
                cp.ExStyle |= 0x08000000; // WS_EX_NOACTIVATE：不抢键盘焦点
                cp.ExStyle |= 0x00000080; // WS_EX_TOOLWINDOW：不进 Alt-Tab
                return cp;
            }
        }

        protected override bool ShowWithoutActivation { get { return true; } }
    }
}
