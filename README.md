# AG IPTV

Desktop IPTV player built with PySide6 and mpv.

## Run

```powershell
.\.venv\Scripts\python.exe main.py
```

## Build EXE

```powershell
.\scripts\build_exe.ps1
```

The portable app is created at:

```text
dist\AG IPTV\AG IPTV.exe
```

## Build Installer

Install Inno Setup 6, then run:

```powershell
.\scripts\build_installer.ps1
```

The installer is created in:

```text
installer_output\
```

`test4.py` is now only a compatibility launcher. The production entry point is `main.py`.

## Structure

- `main.py` - application entry point and login bootstrap
- `ag_iptv/core.py` - API, cache, stream resolution, subtitles, thumbnails, shared config
- `ag_iptv/ui/login.py` - login dialog and saved settings UI
- `ag_iptv/ui/main_window.py` - main TV guide/player window
- `ag_iptv/ui/fullscreen.py` - fullscreen player overlay
- `ag_iptv/ui/media_list.py` - virtualized media list model/delegate
- `legacy/` - pre-refactor monolith backup

Runtime logs, cache, posters, and thumbnails are stored under the current user's AppData folder.
