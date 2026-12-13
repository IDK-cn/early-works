param(
    [switch]$List,     # Diagnostic: dump all Process Lasso windows (incl. hidden) and buttons
    [switch]$Test,     # Dry-run: ONE scan pass, log what WOULD be clicked, then exit
    [int]$Seconds = 0  # Override watch duration
)

# =====================================================================
#  NagCloser v2.7 - auto-dismisses Process Lasso nag popups at logon
#  FAST path: 150ms polling + fire-and-forget clicks (no blocking waits).
#  A popup is typically clicked within 150ms of appearing and fully
#  dismissed within ~0.5s - visually near-instant.
#
#  State machine per scan pass (priority order):
#    1. dialog with [Skip]           -> click Skip   (escalating: bm_click
#       -> wm_command -> uia -> real mouse, one level per re-sighting)
#    2. dialog with [Activate My License] -> click it ONCE per hwnd
#       (opens the Skip dialog; the Skip rule then finishes the job)
#    3. dialog with [Continue]       -> click it (same escalation)
#  Exit (save memory): 12s after last handled popup, or 5 min without
#  ProcessLasso.exe, or 1h deadline. Elevated via scheduled task.
#  Reversible: schtasks /delete /tn NagCloser /f + delete this folder.
# =====================================================================

# ------------------------- CONFIG ------------------------------------
$MaxWatchSeconds    = 3600
$PollMs             = 80
$QuietExitSeconds   = 12
$NoLassoExitMinutes = 5
$MaxDialogWidth     = 1800
$MaxDialogHeight    = 1600
$MainClass          = 'Class_PLMain'
$ProcPattern        = '^ProcessLasso$'
# ---------------------------------------------------------------------

# Chinese strings from codepoints (file stays ASCII-safe)
$ActLicense = -join [char[]](0x6FC0,0x6D3B,0x6211,0x7684,0x8BB8,0x53EF,0x8BC1)  # Activate My License
$Skip       = -join [char[]](0x8DF3,0x8FC7)                                     # Skip
$Continue   = -join [char[]](0x7EE7,0x7EED)                                     # Continue

if (-not $PSScriptRoot) { $PSScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path }
$LogFile = Join-Path $PSScriptRoot 'nagcloser.log'
function Write-Log([string]$msg) { Add-Content -Path $LogFile -Value ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg) -Encoding UTF8 }

$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Global\NagCloser_v23_Mutex', [ref]$created)
if (-not $created) { exit 0 }

Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public class NWin {
    public delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr h, EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int m);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int m);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, int dx, int dy, uint data, UIntPtr extra);
    [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr ctx);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    public static List<IntPtr> Top()   { var l=new List<IntPtr>(); EnumWindows(delegate(IntPtr h,IntPtr p){l.Add(h);return true;},IntPtr.Zero); return l; }
    public static List<IntPtr> Kids(IntPtr h){ var l=new List<IntPtr>(); EnumChildWindows(h,delegate(IntPtr c,IntPtr p){l.Add(c);return true;},IntPtr.Zero); return l; }
    public static string Text(IntPtr h){ var s=new StringBuilder(256); GetWindowText(h,s,256); return s.ToString(); }
    public static string Cls(IntPtr h) { var s=new StringBuilder(256); GetClassName(h,s,256); return s.ToString(); }
}
"@

# Per-Monitor-V2 (mixed-DPI multi-monitor correct), fallback to system aware
$ctx = [NWin]::SetThreadDpiAwarenessContext([IntPtr](-4))
if ($ctx -eq [IntPtr]::Zero) { }

function Get-ProcName([IntPtr]$h) {
    $p = [uint32]0; [void][NWin]::GetWindowThreadProcessId($h, [ref]$p)
    try { return (Get-Process -Id $p -ErrorAction Stop).ProcessName } catch { return '' }
}
function Test-LassoRunning { return ($null -ne (Get-Process -Name 'ProcessLasso' -ErrorAction SilentlyContinue)) }
function Get-Buttons([IntPtr]$h) {
    $out = @()
    foreach ($c in [NWin]::Kids($h)) {
        if ([NWin]::Cls($c) -imatch 'button') { $out += [pscustomobject]@{ Hwnd = $c; Text = [NWin]::Text($c) } }
    }
    return $out
}
# Escalation ladder, one level per re-sighting of the same dialog hwnd.
# Level 0 bm_click is enough on the elevated path (verified in the field).
function Send-Click([IntPtr]$dlg, [IntPtr]$btn, [int]$attempt) {
    switch ($attempt) {
        0 { [void][NWin]::PostMessage($btn, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero); return 'bm_click' }
        1 { $id = [NWin]::GetDlgCtrlID($btn); [void][NWin]::PostMessage($dlg, 0x0111, [IntPtr]$id, $btn); return 'wm_command' }
        2 {
            try {
                Add-Type -AssemblyName UIAutomationClient
                $ae = [System.Windows.Automation.AutomationElement]::FromHandle($btn)
                $inv = $ae.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
                $inv.Invoke(); return 'uia_invoke'
            } catch { return 'uia_failed' }
        }
        default {
            [void][NWin]::ShowWindow($dlg, 5)   # SW_SHOW: real mouse needs visibility
            $r = New-Object NWin+RECT; [void][NWin]::GetWindowRect($btn, [ref]$r)
            $cx = [int](($r.L + $r.R) / 2); $cy = [int](($r.T + $r.B) / 2)
            [void][NWin]::SetForegroundWindow($dlg); Start-Sleep -Milliseconds 80
            [void][NWin]::SetCursorPos($cx, $cy); Start-Sleep -Milliseconds 60
            [NWin]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 40
            [NWin]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
            return 'mouse'
        }
    }
}

# ---------------- MODE: -List ----------------
if ($List) {
    foreach ($t in [NWin]::Top()) {
        $proc = Get-ProcName $t
        if ($proc -notmatch $ProcPattern) { continue }
        $vis = [NWin]::IsWindowVisible($t)
        $r = New-Object NWin+RECT; [void][NWin]::GetWindowRect($t, [ref]$r)
        Write-Output ("WINDOW vis={0} hwnd={1} class={2} size={3}x{4} title='{5}'" -f $vis, $t, [NWin]::Cls($t), ($r.R-$r.L), ($r.B-$r.T), [NWin]::Text($t))
        if ($vis) { foreach ($b in (Get-Buttons $t)) { Write-Output ("    BUTTON text='{0}'" -f $b.Text) } }
    }
    return
}

# ---------------- MODE: -Test (single dry pass) ----------------
if ($Test) {
    $n = 0
    foreach ($t in [NWin]::Top()) {
        if (-not [NWin]::IsWindowVisible($t)) { continue }
        if ((Get-ProcName $t) -notmatch $ProcPattern) { continue }
        if ([NWin]::Cls($t) -eq $MainClass) { continue }
        $r = New-Object NWin+RECT; [void][NWin]::GetWindowRect($t, [ref]$r)
        $w = $r.R - $r.L; $h = $r.B - $r.T
        if ($w -le 0 -or $w -gt $MaxDialogWidth -or $h -gt $MaxDialogHeight) { continue }
        $btns = Get-Buttons $t
        foreach ($want in @($Skip, $ActLicense, $Continue)) {
            if ($btns | Where-Object { $_.Text.Trim() -ceq $want }) {
                Write-Log ("WOULD click [{0}] on '{1}' ({2}x{3})" -f $want, [NWin]::Text($t).Trim(), $w, $h)
                Write-Output ("WOULD click [{0}]" -f $want); $n++; break
            }
        }
    }
    Write-Output ("test pass complete, {0} popup(s) would be handled" -f $n)
    return
}

# ---------------- Normal watch mode ----------------
$watch = if ($Seconds -gt 0) { $Seconds } else { $MaxWatchSeconds }
$deadline = (Get-Date).AddSeconds($watch)
Write-Log ("NagCloser v2.8 started (watch {0}s, poll {1}ms, hide-on-sight)." -f $watch, $PollMs)
$lastHandled = $null
$lassoLastSeen = Get-Date
$attempts = @{}      # hwnd -> click attempt count (escalation memory)
$doneHwnds = @{}     # hwnd -> $true for license buttons already clicked once
try {
    while ((Get-Date) -lt $deadline) {
        try {
            if (Test-LassoRunning) { $lassoLastSeen = Get-Date }

            # Collect candidate dialogs once per pass
            $skipDlg = $null; $licDlg = $null; $contDlg = $null
            $skipBtn = [IntPtr]::Zero; $licBtn = [IntPtr]::Zero; $contBtn = [IntPtr]::Zero
            foreach ($t in [NWin]::Top()) {
                if (-not [NWin]::IsWindowVisible($t)) { continue }
                if ((Get-ProcName $t) -notmatch $ProcPattern) { continue }
                if ([NWin]::Cls($t) -eq $MainClass) { continue }
                $r = New-Object NWin+RECT; [void][NWin]::GetWindowRect($t, [ref]$r)
                $w = $r.R - $r.L; $h = $r.B - $r.T
                if ($w -le 0 -or $w -gt $MaxDialogWidth -or $h -gt $MaxDialogHeight) { continue }
                # Hide BEFORE handling: hidden windows still process clicks,
                # so the popup never visibly renders beyond its first frame.
                [void][NWin]::ShowWindow($t, 0)   # SW_HIDE
                $btns = Get-Buttons $t
                if (-not $btns) { continue }
                if ((-not $skipDlg) -and ($btns | Where-Object { $_.Text.Trim() -ceq $Skip }))       { $skipDlg = $t; $skipBtn = ($btns | Where-Object { $_.Text.Trim() -ceq $Skip } | Select-Object -First 1).Hwnd; continue }
                if ((-not $licDlg)  -and ($btns | Where-Object { $_.Text.Trim() -ceq $ActLicense })) { $licDlg = $t;  $licBtn  = ($btns | Where-Object { $_.Text.Trim() -ceq $ActLicense } | Select-Object -First 1).Hwnd; continue }
                if ((-not $contDlg) -and ($btns | Where-Object { $_.Text.Trim() -ceq $Continue }))   { $contDlg = $t; $contBtn = ($btns | Where-Object { $_.Text.Trim() -ceq $Continue } | Select-Object -First 1).Hwnd }
            }

            # Priority 1: Skip dialog (finishes the whole sequence)
            if ($skipDlg) {
                $key = $skipDlg
                $lvl = 0; if ($attempts.ContainsKey($key)) { $lvl = $attempts[$key] }
                $how = Send-Click $skipDlg $skipBtn $lvl
                $attempts[$key] = $lvl + 1
                Write-Log ("[skip] {0} on dialog {1} (attempt {2})." -f $how, $key, ($lvl+1))
                $lastHandled = Get-Date
            }
            # Priority 2: license button - ONCE per hwnd (fire-and-forget)
            elseif ($licDlg -and -not $doneHwnds.ContainsKey($licDlg)) {
                [void](Send-Click $licDlg $licBtn 0)
                $doneHwnds[$licDlg] = $true
                Write-Log ("[license] bm_click sent on dialog {0}; waiting for skip dialog." -f $licDlg)
                $lastHandled = Get-Date
            }
            # Priority 3: Continue fallback
            elseif ($contDlg) {
                $key = $contDlg
                $lvl = 0; if ($attempts.ContainsKey($key)) { $lvl = $attempts[$key] }
                $how = Send-Click $contDlg $contBtn $lvl
                $attempts[$key] = $lvl + 1
                Write-Log ("[continue] {0} on dialog {1} (attempt {2})." -f $how, $key, ($lvl+1))
                $lastHandled = Get-Date
            }

            # --- self-exit rules (save memory) ---
            if ($lastHandled -and ((Get-Date) - $lastHandled).TotalSeconds -gt $QuietExitSeconds) {
                Write-Log "All popups handled and quiet; exiting to free memory."
                break
            }
            if (-not $lassoRunning -and ((Get-Date) - $lassoLastSeen).TotalMinutes -gt $NoLassoExitMinutes) {
                Write-Log ("ProcessLasso.exe absent for {0} min; exiting." -f $NoLassoExitMinutes)
                break
            }
        } catch { Write-Log ("pass error: {0}" -f $_.Exception.Message) }
        Start-Sleep -Milliseconds $PollMs
    }
} finally {
    Write-Log ("watcher exiting at {0} (done / deadline / crash / kill)." -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
    try { $mutex.ReleaseMutex() } catch {}
}
