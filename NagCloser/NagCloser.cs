// NagCloser v3.0 - native popup dismisser for Process Lasso
// Compiled via .NET Framework csc -> NagCloser.exe (winexe: no console)
// Arms in <0.2s (no PowerShell, no Add-Type). Task runs the exe directly.
//
// Logic:
//   poll 80ms -> candidate dialogs (ProcessLasso.exe, small, not main GUI)
//   -> hide on sight -> click by button content, priority:
//   [Skip] > [Activate My License] (once per hwnd) > [Continue]
//   escalation per dialog: bm_click -> wm_command -> real mouse
//   exit: 12s after last handled / 5min without ProcessLasso / 60min max
//
// Args: /list (-> list-out.txt)   /test (-> test-result.txt)   /seconds:N

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

static class NagCloser
{
    // ---- config ----
    const int MaxWatchSeconds = 3600;
    const int PollMs = 80;
    const int QuietExitSeconds = 12;
    const int NoLassoExitMinutes = 5;
    const int MaxDialogWidth = 1800;
    const int MaxDialogHeight = 1600;
    const string MainClass = "Class_PLMain";
    const string ProcName_ = "ProcessLasso";
    static readonly string BaseDir = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string LogFile = Path.Combine(BaseDir, "nagcloser.log");

    // Chinese via escapes (source stays ASCII)
    const string ActLicense = "\u6FC0\u6D3B\u6211\u7684\u8BB8\u53EF\u8BC1"; // Activate My License
    const string Skip = "\u8DF3\u8FC7";                                     // Skip
    const string Continue_ = "\u7EE7\u7EED";                                // Continue

    static Dictionary<IntPtr, int> attempts = new Dictionary<IntPtr, int>();
    static HashSet<IntPtr> doneLicense = new HashSet<IntPtr>();
    static DateTime lastHandled = DateTime.MinValue;
    static DateTime lassoLastSeen = DateTime.Now;

    static void Log(string msg)
    {
        try { File.AppendAllText(LogFile, string.Format("[{0:yyyy-MM-dd HH:mm:ss}] {1}\r\n", DateTime.Now, msg)); }
        catch { }
    }

    // ---- Win32 ----
    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr h, EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int m);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int m);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern int GetDlgCtrlID(IntPtr h);
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int L, T, R, B; }
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] static extern void mouse_event(uint f, int x, int y, uint d, UIntPtr e);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr ctx);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int cmd);

    static List<IntPtr> TopWindows()
    {
        var l = new List<IntPtr>();
        EnumWindows(delegate (IntPtr h, IntPtr p) { l.Add(h); return true; }, IntPtr.Zero);
        return l;
    }
    static List<IntPtr> ChildWindows(IntPtr h)
    {
        var l = new List<IntPtr>();
        EnumChildWindows(h, delegate (IntPtr c, IntPtr p) { l.Add(c); return true; }, IntPtr.Zero);
        return l;
    }
    static string WText(IntPtr h) { var s = new StringBuilder(256); GetWindowText(h, s, 256); return s.ToString(); }
    static string WCls(IntPtr h) { var s = new StringBuilder(256); GetClassName(h, s, 256); return s.ToString(); }

    static Dictionary<int, string> pnameCache = new Dictionary<int, string>();
    static string ProcName(IntPtr h)
    {
        uint p; GetWindowThreadProcessId(h, out p);
        int pid = (int)p;
        string n;
        if (pnameCache.TryGetValue(pid, out n)) return n;
        try { n = Process.GetProcessById(pid).ProcessName; } catch { n = ""; }
        pnameCache[pid] = n;
        return n;
    }

    struct Btn { public IntPtr Hwnd; public string Text; }
    static List<Btn> Buttons(IntPtr dlg)
    {
        var outp = new List<Btn>();
        foreach (var c in ChildWindows(dlg))
            if (WCls(c).ToLower().Contains("button"))
                outp.Add(new Btn { Hwnd = c, Text = WText(c).Trim() });
        return outp;
    }

    static bool LassoRunning()
    {
        return Process.GetProcessesByName(ProcName_).Length > 0;
    }

    // escalation: bm_click -> wm_command -> real mouse (field-verified set)
    static string SendClick(IntPtr dlg, IntPtr btn, int attempt)
    {
        switch (attempt)
        {
            case 0:
                PostMessage(btn, 0x00F5, IntPtr.Zero, IntPtr.Zero); // BM_CLICK
                return "bm_click";
            case 1:
                int id = GetDlgCtrlID(btn);
                PostMessage(dlg, 0x0111, (IntPtr)id, btn);          // WM_COMMAND BN_CLICKED
                return "wm_command";
            default:
                RECT rr; GetWindowRect(btn, out rr);
                int cx = (rr.L + rr.R) / 2, cy = (rr.T + rr.B) / 2;
                ShowWindow(dlg, 5); // SW_SHOW: real mouse needs visibility
                SetForegroundWindow(dlg); Thread.Sleep(80);
                SetCursorPos(cx, cy); Thread.Sleep(60);
                mouse_event(2, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(40);
                mouse_event(4, 0, 0, 0, UIntPtr.Zero);
                return "mouse";
        }
    }

    // returns action description or null
    static string HandleDialog(IntPtr dlg, bool dry)
    {
        string[] prefs = { Skip, ActLicense, Continue_ };
        var btns = Buttons(dlg);
        foreach (var want in prefs)
        {
            foreach (var b in btns)
            {
                if (b.Text != want) continue;
                if (dry) return string.Format("WOULD click [{0}]", want);
                int lvl; attempts.TryGetValue(dlg, out lvl);
                string how = SendClick(dlg, b.Hwnd, lvl);
                attempts[dlg] = lvl + 1;
                return string.Format("clicked [{0}] via {1} (attempt {2})", want, how, lvl + 1);
            }
        }
        return null;
    }

    static int ScanPass(bool dry)
    {
        int handled = 0;
        IntPtr skipDlg = IntPtr.Zero, skipBtn = IntPtr.Zero;
        IntPtr licDlg = IntPtr.Zero, licBtn = IntPtr.Zero;
        IntPtr contDlg = IntPtr.Zero, contBtn = IntPtr.Zero;

        foreach (var t in TopWindows())
        {
            if (!IsWindowVisible(t)) continue;
            if (ProcName(t) != ProcName_) continue;
            if (WCls(t) == MainClass) continue;
            RECT r; GetWindowRect(t, out r);
            int w = r.R - r.L, h = r.B - r.T;
            if (w <= 0 || w > MaxDialogWidth || h > MaxDialogHeight) continue;

            ShowWindow(t, 0); // hide on sight: user never sees it render
            var btns = Buttons(t);
            if (btns.Count == 0) continue;

            bool hasSkip = false, hasLic = false, hasCont = false;
            IntPtr sB = IntPtr.Zero, lB = IntPtr.Zero, cB = IntPtr.Zero;
            foreach (var b in btns)
            {
                if (b.Text == Skip && sB == IntPtr.Zero) { hasSkip = true; sB = b.Hwnd; }
                else if (b.Text == ActLicense && lB == IntPtr.Zero) { hasLic = true; lB = b.Hwnd; }
                else if (b.Text == Continue_ && cB == IntPtr.Zero) { hasCont = true; cB = b.Hwnd; }
            }
            if (hasSkip && skipDlg == IntPtr.Zero) { skipDlg = t; skipBtn = sB; }
            if (hasLic && licDlg == IntPtr.Zero) { licDlg = t; licBtn = lB; }
            if (hasCont && contDlg == IntPtr.Zero) { contDlg = t; contBtn = cB; }
        }

        if (skipDlg != IntPtr.Zero)
        {
            int lvl; attempts.TryGetValue(skipDlg, out lvl);
            string how = SendClick(skipDlg, skipBtn, lvl);
            attempts[skipDlg] = lvl + 1;
            Log(string.Format("[skip] {0} on {1} (attempt {2}).", how, skipDlg, lvl + 1));
            lastHandled = DateTime.Now; handled++;
        }
        else if (licDlg != IntPtr.Zero && !doneLicense.Contains(licDlg))
        {
            string how = SendClick(licDlg, licBtn, 0);
            doneLicense.Add(licDlg);
            Log(string.Format("[license] {0} on {1}; waiting for skip dialog.", how, licDlg));
            lastHandled = DateTime.Now; handled++;
        }
        else if (contDlg != IntPtr.Zero)
        {
            int lvl; attempts.TryGetValue(contDlg, out lvl);
            string how = SendClick(contDlg, contBtn, lvl);
            attempts[contDlg] = lvl + 1;
            Log(string.Format("[continue] {0} on {1} (attempt {2}).", how, contDlg, lvl + 1));
            lastHandled = DateTime.Now; handled++;
        }
        return handled;
    }

    static int Main(string[] args)
    {
        bool list = false, test = false; int seconds = 0;
        foreach (var a in args)
        {
            if (a.Equals("/list", StringComparison.OrdinalIgnoreCase)) list = true;
            else if (a.Equals("/test", StringComparison.OrdinalIgnoreCase)) test = true;
            else if (a.StartsWith("/seconds:", StringComparison.OrdinalIgnoreCase))
                int.TryParse(a.Substring(9), out seconds);
        }

        // Per-Monitor-V2 DPI before any coordinate API (mixed-DPI correct)
        try { SetThreadDpiAwarenessContext((IntPtr)(-4)); } catch { }

        if (list)
        {
            var sb = new StringBuilder();
            foreach (var t in TopWindows())
            {
                if (ProcName(t) != ProcName_) continue;
                RECT r; GetWindowRect(t, out r);
                sb.AppendFormat("WINDOW vis={0} hwnd={1} class={2} size={3}x{4} title='{5}'\r\n",
                    IsWindowVisible(t), t, WCls(t), r.R - r.L, r.B - r.T, WText(t));
                if (IsWindowVisible(t))
                    foreach (var b in Buttons(t)) sb.AppendFormat("    BUTTON text='{0}'\r\n", b.Text);
            }
            File.WriteAllText(Path.Combine(BaseDir, "list-out.txt"), sb.ToString());
            return 0;
        }

        bool created = false;
        var mutex = new Mutex(true, "Global\\NagCloser_v23_Mutex", out created);
        if (!created) return 0;

        if (test)
        {
            int n = ScanPass(true);
            File.WriteAllText(Path.Combine(BaseDir, "test-result.txt"),
                string.Format("test pass complete, {0} popup(s) would be handled\r\n", n));
            Log(string.Format("v3.0 test pass: {0} popup(s) would be handled.", n));
            mutex.ReleaseMutex();
            return 0;
        }

        int watch = seconds > 0 ? seconds : MaxWatchSeconds;
        var deadline = DateTime.Now.AddSeconds(watch);
        Log(string.Format("NagCloser v3.0 started (watch {0}s, poll {1}ms, hide-on-sight, native).", watch, PollMs));
        lassoLastSeen = DateTime.Now;
        try
        {
            while (DateTime.Now < deadline)
            {
                try
                {
                    if (LassoRunning()) lassoLastSeen = DateTime.Now;
                    ScanPass(false);
                    if (lastHandled != DateTime.MinValue && (DateTime.Now - lastHandled).TotalSeconds > QuietExitSeconds)
                    {
                        Log("All popups handled and quiet; exiting to free memory.");
                        break;
                    }
                    if (!LassoRunning() && (DateTime.Now - lassoLastSeen).TotalMinutes > NoLassoExitMinutes)
                    {
                        Log(string.Format("ProcessLasso.exe absent for {0} min; exiting.", NoLassoExitMinutes));
                        break;
                    }
                }
                catch (Exception ex) { Log("pass error: " + ex.Message); }
                Thread.Sleep(PollMs);
            }
        }
        finally
        {
            Log(string.Format("watcher exiting at {0:yyyy-MM-dd HH:mm:ss} (done / deadline / crash / kill).", DateTime.Now));
            try { mutex.ReleaseMutex(); } catch { }
        }
        return 0;
    }
}
