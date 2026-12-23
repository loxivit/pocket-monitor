"""Turn the Virtual Display Driver (the 3DS monitor) on and off.

Switching a device needs admin rights, but the tray app runs as a normal user
(so the Firefox windows it opens aren't admin windows). So, once, with one UAC
prompt, two scheduled tasks are created that switch the device with Windows' own
PowerShell command; after that the app just starts those tasks, with no prompt.
"""
import ctypes
import subprocess
import sys
import time

IS_WIN = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
TASK = {True: "3DS Monitor - display on", False: "3DS Monitor - display off"}
VERB = {True: "Enable-PnpDevice", False: "Disable-PnpDevice"}

# The driver shows up as "Virtual Display Driver"; older builds used other ids.
_FIND = ("Get-PnpDevice | Where-Object { $_.FriendlyName -like '*Virtual Display Driver*' "
         "-or $_.InstanceId -like 'ROOT\\VDD*' -or $_.InstanceId -like '*MttVDD*' } | "
         "Select-Object -First 1 -ExpandProperty InstanceId")


def is_admin():
    if not IS_WIN:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run(cmd, timeout=25):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                       creationflags=CREATE_NO_WINDOW if IS_WIN else 0)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def _ps(script):
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])


def device_id():
    code, out, err = _ps(_FIND)
    if code != 0 or not out:
        raise RuntimeError("Virtual Display Driver not found in Device Manager" + (f" ({err})" if err else ""))
    return out.splitlines()[0].strip()


def set_enabled_direct(on):
    """Needs admin. Used when already elevated."""
    dev = device_id().replace("'", "''")
    verb = VERB[on]
    code, _, err = _ps(f"{verb} -InstanceId '{dev}' -Confirm:$false")
    if code != 0:
        raise RuntimeError(f"{verb} failed: {err or code}")


def tasks_exist(current=False):
    """current: also ask that they're today's kind. Those up to 22 Dec 2026 ran pnputil,
    which can't switch the display on again after a restart, so they get replaced."""
    for on in (True, False):
        code, out, _ = _run(["schtasks", "/query", "/tn", TASK[on], "/xml"])
        if code != 0 or not ("S-1-5-18" in out and VERB[on] in out or "pnputil.exe" in out and not current):
            return False
    return True


def create_tasks():
    """Needs admin. The tasks run as Windows' SYSTEM account: started with the user's own account,
    PowerShell would load what other programs can put in that user's settings, with admin rights.
    People logged in at the PC (IU) may start the tasks, not change them.
    shortcut: the device ID is fixed at setup; if the driver is reinstalled under another
    ID, delete both tasks and restart the app."""
    dev = device_id()
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
    for on in (True, False):
        code, out, err = _ps(f"""$ErrorActionPreference = 'Stop'
            $action = New-ScheduledTaskAction -Execute '{buf.value}\\WindowsPowerShell\\v1.0\\powershell.exe' -Argument (
                '-NoProfile -NonInteractive -Command {VERB[on]} -InstanceId ''{dev}'' -Confirm:$false')
            $who = New-ScheduledTaskPrincipal -UserId SYSTEM -LogonType ServiceAccount -RunLevel Highest
            $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            Register-ScheduledTask -TaskName '{TASK[on]}' -Action $action -Principal $who -Settings $set -Force | Out-Null
            $tasks = New-Object -ComObject Schedule.Service
            $tasks.Connect()
            $tasks.GetFolder('\\').GetTask('{TASK[on]}').SetSecurityDescriptor(
                'D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;IU)', 0)""")
        if code != 0:
            raise RuntimeError(f"couldn't create task '{TASK[on]}': {err or out}")


def is_on():
    """Whether Windows has our screen's adapter running (used or not)."""
    class Adapter(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("name", ctypes.c_wchar * 32), ("text", ctypes.c_wchar * 128),
                    ("flags", ctypes.c_uint32), ("id", ctypes.c_wchar * 128), ("key", ctypes.c_wchar * 128)]
    a, i = Adapter(), 0
    a.cb = ctypes.sizeof(a)
    while ctypes.windll.user32.EnumDisplayDevicesW(None, i, ctypes.byref(a), 0):
        if "Virtual Display Driver" in a.text:
            return True
        i += 1
    return False


def extend():
    """Choose Extend (Win+P) if our screen is there: Windows may start by duplicating it or
    leaving it out. False if it isn't there; then the user's own screens are left alone."""
    return is_on() and ctypes.windll.user32.SetDisplayConfig(0, None, 0, None, 0x84) == 0  # apply + extend


def set_enabled(on):
    """Switch the virtual display and check that it happened. Raises RuntimeError if not."""
    if not IS_WIN:
        raise RuntimeError("only on Windows")
    if is_admin():
        set_enabled_direct(on)
    elif not tasks_exist():
        raise RuntimeError("not set up yet: restart the tray app and approve the one-time admin prompt")
    else:
        code, out, err = _run(["schtasks", "/run", "/tn", TASK[on]])
        if code != 0:
            raise RuntimeError(f"couldn't start task '{TASK[on]}': {err or out}")
    t0 = time.time()
    while is_on() != on:
        if time.time() - t0 > 10:
            raise RuntimeError("Windows didn't do it within 10 s")
        time.sleep(0.1)
