# Installs the Virtual Display Driver (the extra monitor) at 800x480. Asks for admin itself.
#   -Check    only look: exit code 0 if the driver works and has our settings
#   -DryRun   everything that needs no admin, in -Dir; Windows isn't changed (used by the tests)
#   -Build    pretend to be this Windows build (used by the tests)
#   -Elevated set by the script itself when it asks for admin, so it asks only once
param([switch]$Check, [switch]$DryRun, [switch]$Elevated, [string]$Dir, [int]$Build = [Environment]::OSVersion.Version.Build)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$hwid = 'Root\MttVDD'
$url = 'https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/VirtualDisplayDriver-x64.Driver.Only.zip'
$sha256 = '9238068C6288E05445381E7BFB111D71E1A554D44F5F9293D5156D181C83C066'
# Windows 10 shows no screen for this driver when its version number is 21 or higher (their issue 486)
$win10 = $Build -lt 22000
if ($win10) {  # version 11.30.4.434
    $url = 'https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/24.12.24/Signed-Driver-v24.12.24-x64.zip'
    $sha256 = 'F93E7CE3D640C83C419B1B72D2C83B2D8E34D83E8B7BA11F3328A40D2DA82FA4'
}
$ours = Join-Path $PSScriptRoot 'display\vdd_settings.xml'
if (-not $Dir) { $Dir = (Get-ItemProperty 'HKLM:\SOFTWARE\MikeTheTech\VirtualDisplayDriver' -ErrorAction SilentlyContinue).VDDPATH }
if (-not $Dir) { $Dir = 'C:\VirtualDisplayDriver' }  # where the driver looks by itself
$settings = Join-Path $Dir 'vdd_settings.xml'

function Get-Vdd { Get-PnpDevice -PresentOnly | Where-Object { $_.HardwareID -contains $hwid } | Select-Object -First 1 }
function Get-Info($d, $key) { (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName "DEVPKEY_Device_$key").Data }
function Test-Works($d) {
    if (-not $d -or [int]$d.ConfigManagerErrorCode -notin 0, 22) { return $false }  # 22: switched off, which the app does itself
    -not $win10 -or ([version](Get-Info $d 'DriverVersion')).Major -lt 21
}
function Test-Settings { (Test-Path $settings) -and (Get-FileHash $settings).Hash -eq (Get-FileHash $ours).Hash }

if ($Check) { if ((Test-Works (Get-Vdd)) -and (Test-Settings)) { exit 0 } else { exit 1 } }

# By ID, not by name: other languages call the group something else (Administratoren), and then this is never true.
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -and -not $DryRun) {
    if ($Elevated) {
        Write-Host '  Windows did not give admin rights, so the driver was not installed.' -ForegroundColor Red
        Read-Host '  Copy this text if you need help, then press Enter'
        exit
    }
    try { Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Elevated" }
    catch { Write-Host '  Windows did not get the admin approval.' }
    exit
}

Add-Type @'
using System; using System.ComponentModel; using System.Runtime.InteropServices; using System.Text;
public static class Vdd {
    [StructLayout(LayoutKind.Sequential)] struct Info { public int Size; public Guid Class; public uint Inst; public IntPtr Reserved; }
    const string S = "setupapi.dll";
    [DllImport(S, SetLastError = true)] static extern IntPtr SetupDiCreateDeviceInfoList(ref Guid cls, IntPtr wnd);
    [DllImport(S, SetLastError = true, CharSet = CharSet.Unicode)] static extern bool SetupDiCreateDeviceInfoW(IntPtr set, string name, ref Guid cls, string desc, IntPtr wnd, int flags, ref Info d);
    [DllImport(S, SetLastError = true, CharSet = CharSet.Unicode)] static extern bool SetupDiSetDeviceRegistryPropertyW(IntPtr set, ref Info d, int prop, byte[] buf, int size);
    [DllImport(S, SetLastError = true)] static extern bool SetupDiCallClassInstaller(int what, IntPtr set, ref Info d);
    [DllImport(S)] static extern bool SetupDiDestroyDeviceInfoList(IntPtr set);
    [DllImport("newdev.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern bool UpdateDriverForPlugAndPlayDevicesW(IntPtr wnd, string hwid, string inf, int flags, out bool reboot);
    static void Ok(bool ok) { if (!ok) throw new Win32Exception(Marshal.GetLastWin32Error()); }

    // create: add the device first. dry: stop before Windows is changed. Returns true if a restart is needed.
    public static bool Install(string hwid, string inf, bool create, bool dry) {
        var cls = new Guid("4d36e968-e325-11ce-bfc1-08002be10318");  // display adapters
        var d = new Info(); d.Size = Marshal.SizeOf(typeof(Info));
        IntPtr set = SetupDiCreateDeviceInfoList(ref cls, IntPtr.Zero);
        Ok(set != new IntPtr(-1));
        bool added = false, done = false, reboot = false;
        try {
            if (create) {
                bool ok = SetupDiCreateDeviceInfoW(set, "DISPLAY", ref cls, null, IntPtr.Zero, 1, ref d);  // 1: number it
                if (dry && !ok && Marshal.GetLastWin32Error() == 5) return false;  // Windows wants admin from here on
                Ok(ok);
                byte[] id = Encoding.Unicode.GetBytes(hwid + "\0\0");
                Ok(SetupDiSetDeviceRegistryPropertyW(set, ref d, 1, id, id.Length));  // 1: hardware ID
                if (dry) return false;
                Ok(SetupDiCallClassInstaller(0x19, set, ref d));  // register
                added = true;
            }
            Ok(UpdateDriverForPlugAndPlayDevicesW(IntPtr.Zero, hwid, inf, 1, out reboot));  // 1: force
            done = true;
            return reboot;
        } finally {
            if (added && !done) SetupDiCallClassInstaller(5, set, ref d);  // no driver: take the device away again
            SetupDiDestroyDeviceInfoList(set);
        }
    }
}
'@

try {
    # Settings first: the driver reads them when it starts.
    New-Item -ItemType Directory -Force $Dir | Out-Null
    if (-not (Test-Settings)) {
        $backup = Join-Path $Dir 'vdd_settings.backup.xml'
        if ((Test-Path $settings) -and -not (Test-Path $backup)) {
            Copy-Item $settings $backup
            Write-Host "  Your earlier display settings: $backup"
        }
        Copy-Item $ours $settings -Force
    }
    $vdd = Get-Vdd
    if ($DryRun -or -not (Test-Works $vdd)) {
        if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'This installer only has the driver for ordinary (x64) PCs.' }
        Write-Host '  Downloading the Virtual Display Driver...'
        [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
        $zip = Join-Path $Dir 'driver.zip'
        Invoke-WebRequest $url -OutFile $zip -UseBasicParsing
        if ((Get-FileHash $zip).Hash -ne $sha256) { Remove-Item $zip; throw 'The downloaded driver is not the expected file.' }
        $files = Join-Path $Dir 'driver'
        Expand-Archive $zip $files -Force
        Remove-Item $zip
        Write-Host '  Installing it. If Windows asks "Would you like to install this device software?", choose Install.'
        $before = if ($vdd) { Get-Info $vdd 'DriverInfPath' }
        if ($vdd -and -not $DryRun -and [int]$vdd.ConfigManagerErrorCode -eq 22) {
            Enable-PnpDevice -InstanceId $vdd.InstanceId -Confirm:$false  # Windows can't update it while it's off
        }
        $reboot = [Vdd]::Install($hwid, (Join-Path $files 'MttVDD.inf'), ($DryRun -or -not $vdd), $DryRun)
        if ($win10 -and $before -and -not $DryRun -and (Get-Info (Get-Vdd) 'DriverInfPath') -ne $before) {
            pnputil /delete-driver $before | Out-Null  # or Windows may go back to it later
        }
        if ($reboot) { Write-Host '  Windows wants a restart to finish. Restart the PC, then run install.bat again.'; Read-Host '  Press Enter' }
    } elseif ([int]$vdd.ConfigManagerErrorCode -eq 0) {
        pnputil /restart-device $vdd.InstanceId | Out-Null  # so it reads the settings
    }
} catch {
    Write-Host "`n  The driver could not be installed: $($_.Exception.Message)" -ForegroundColor Red
    if ($DryRun) { exit 1 }
    Read-Host '  Copy this text if you need help, then press Enter'
}
