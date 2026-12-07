# D120 (owner, 2026-12-05, "Browser tab on the PC"): keeps the keyholder account (AI_Coach_Keyholder) online in Chaster.
#
# Chaster shows every wearer "Your keyholder is inactive" with "Unlock now" once the keyholder account has not been online for more than
# 7 days, and the bot's API calls don't count. This opens chaster.app in a separate Edge profile (its own sign-in, apart from the owner's
# normal browser) and keeps it open, so the account is online through Chaster's own website. The owner signs in to that window ONCE as the
# keyholder account; nothing here knows or stores a password. If the window closes or the session ends, the bot's warning (from day 5,
# system/keyholder_activity.py) says so.
#
#   Start it now (does nothing when it is already open):
#     powershell -ExecutionPolicy Bypass -File <repo>\windows\keyholder_browser.ps1
#   Open it at every login and re-open it daily at 05:00 if it was closed (a task for the current user, no admin needed):
#     powershell -ExecutionPolicy Bypass -File <repo>\windows\keyholder_browser.ps1 -Install
#   Undo:
#     powershell -ExecutionPolicy Bypass -File <repo>\windows\keyholder_browser.ps1 -Uninstall
#   Show the hidden window (to sign in again, or to check it), and hide it again:
#     powershell -ExecutionPolicy Bypass -File <repo>\windows\keyholder_browser.ps1 -Show
#     powershell -ExecutionPolicy Bypass -File <repo>\windows\keyholder_browser.ps1
#
# D139 (owner, 2026-12-07: "I don't like that the window is open. It's a way to do something unauthorized to my lock"; chose "Detect + hide
# window"): the window is hidden once it has opened (no taskbar button, not in Alt+Tab); the page keeps running. Hiding is only cosmetic:
# what is done to his lock as the keyholder and the bot did not do is a tampering finding (infractions/keyholder_action.py).
#
# A browser window needs a logged-in Windows session: after a reboot it opens when the owner logs in (the bot itself starts at boot).

param([switch]$Install, [switch]$Uninstall, [switch]$Show)
$ErrorActionPreference = "Stop"

$taskName = "AI Coach Keyholder Browser"
$profileDir = Join-Path $env:LOCALAPPDATA "AICoachKeyholder\keyholder-edge"
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false }
    Write-Output "Removed the task. The profile (and its sign-in) stays in $profileDir; delete that folder to forget it."
    return
}

if ($Install) {
    $user = "$env:USERDOMAIN\$env:USERNAME"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    $atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
    $atLogon.Delay = "PT1M"
    $daily = New-ScheduledTaskTrigger -Daily -At "05:00"
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($atLogon, $daily) -Principal $principal -Settings $settings `
        -Description "Keeps chaster.app open as the keyholder account so Chaster never calls it inactive (D120)." -Force | Out-Null
    Write-Output "Installed '$taskName' (at login and daily at 05:00)."
}

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public static class KeyholderWindow {
    delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc callback, IntPtr lParam);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr hWnd, int cmd);
    // The titled top-level windows of these processes only (the keyholder profile runs as its own Edge process; the owner's Edge is untouched).
    public static int Set(uint[] pids, bool show) {
        var ids = new HashSet<uint>(pids);
        int n = 0;
        EnumWindows((h, l) => {
            uint pid; GetWindowThreadProcessId(h, out pid);
            if (ids.Contains(pid) && GetWindowTextLength(h) > 0 && IsWindowVisible(h) != show) { ShowWindow(h, show ? 4 : 0); n++; }
            return true;
        }, IntPtr.Zero);
        return n;
    }
}
"@

function Get-KeyholderEdge {
    @(Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*AICoachKeyholder\keyholder-edge*" })
}

function Set-KeyholderWindow([bool]$visible, [int]$waitSeconds) {
    # Waits for the window to appear (a fresh start takes a few seconds), then shows or hides it.
    for ($i = 0; $i -le $waitSeconds; $i++) {
        $ids = [uint32[]]@(Get-KeyholderEdge | ForEach-Object { [uint32]$_.ProcessId })
        if ($ids.Count -gt 0 -and [KeyholderWindow]::Set($ids, $visible) -gt 0) { return $true }
        if ($i -lt $waitSeconds) { Start-Sleep -Seconds 1 }
    }
    return $false
}

if (-not $edge) { throw "Microsoft Edge was not found." }
if ((Get-KeyholderEdge).Count -gt 0) {
    if ($Show) {
        [void](Set-KeyholderWindow $true 0)
        Write-Output "The keyholder window is shown. Run this script again without -Show to hide it."
    } else {
        [void](Set-KeyholderWindow $false 0)
        Write-Output "The keyholder window is already open (hidden)."
    }
    return
}
New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
# Its own profile; the page keeps running while minimized or covered (Chaster's site holds a live connection while it is open).
# English UI, so Edge never offers to translate Chaster, and no Edge sync of the owner's Microsoft account into this window
# (owner, 2026-12-06: "I don't wanna see this pop up").
$arguments = @("--user-data-dir=`"$profileDir`"", "--no-first-run", "--no-default-browser-check", "--app=https://chaster.app/",
    "--lang=en-US", "--disable-sync",
    "--window-size=1100,850", "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows")
Start-Process -FilePath $edge -ArgumentList $arguments -WindowStyle Minimized
if ($Show) {
    Write-Output "Opened chaster.app in the keyholder profile. Sign in there once as the keyholder account if it asks; run this script again without -Show to hide it."
} elseif (Set-KeyholderWindow $false 30) {
    Write-Output "Opened chaster.app in the keyholder profile, hidden. To sign in again, run this script with -Show."
} else {
    Write-Output "Opened chaster.app in the keyholder profile, but its window could not be hidden."
}
