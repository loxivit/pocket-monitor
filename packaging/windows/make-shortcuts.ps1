param([string]$Dest)
# Start Menu + Desktop shortcuts for the tray app (pythonw = no console window).
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    # an install from before the rename left this shortcut
    Remove-Item -LiteralPath (Join-Path $folder '3DS Monitor.lnk') -ErrorAction SilentlyContinue
    $lnk = $shell.CreateShortcut((Join-Path $folder 'Pocket Monitor.lnk'))
    $lnk.TargetPath = Join-Path $Dest 'venv\Scripts\pythonw.exe'
    $lnk.Arguments = '"' + (Join-Path $Dest 'app\3DS Monitor.pyw') + '"'
    $lnk.WorkingDirectory = Join-Path $Dest 'app'
    $lnk.Description = 'Pocket Monitor'
    $lnk.IconLocation = Join-Path $Dest 'app\pocket-monitor.ico'
    $lnk.Save()
}
Write-Host '  Shortcuts added (Start menu and Desktop).'
