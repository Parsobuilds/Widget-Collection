# Now Playing Widget

VLC-powered local-music desktop card (`468x72` visible card, `480x84` window with `6 px` transparent glow margin) built on `widget_core`.

The card surface is the one Desktop Monitor and Usage Monitor paint, shared through `widget_core/appearance.py`: the shared background image (or the frosted wallpaper) behind a dark tint, a five-stroke rust glow, a crisp `#F59A63` rim and `14 px` corners. Changing the background in any widget's **Background & Blur** settings updates this card within about `1.5 s`.

## Layout & controls
- **Left (`52x52`):** album art in priority order: embedded picture (ID3 `APIC`, FLAC picture, MP4 `covr`, Ogg/Opus `metadata_block_picture`, ASF `WM/Picture`) -> folder image (`cover.jpg`, `cover.png`, `folder.jpg`, `folder.png`, `front.jpg`) -> deterministic warm generated cover.
- **Middle:** bold title with ellipsis, muted `artist · album` line (separator hidden when either field is blank; briefly shows `Volume: XX%` on scroll wheel), clickable/draggable progress bar with elapsed and total times.
- **Right (`160 px`):** `● NOW PLAYING` status indicator (green playing, amber paused, grey idle) with `FOLDER` pill (or `IDLE` + `Choose folder` button when no folder is chosen), and vector-drawn transport controls: `Prev`, `-10s`, `Play/Pause`, `+10s`, `Next`.
- **Volume:** scroll the mouse wheel over the card in steps of `5` (`0-100`).
- **Volume normalization:** built-in non-destructive EBU R128 loudness normalization (enabled by default; toggle in **Settings...** under **Loudness**, with a **Target loudness** slider from `-20` to `-10 LUFS`, default `-14 LUFS`). Measures tracks in the background via `ffmpeg`, caches results in `loudness_cache.json` next to `config.json` without modifying music files, and applies pure flat preamp gain with `-1 dBTP` true-peak clipping protection; changing Target loudness recalculates gain live from cache without rescanning.
- **Prev:** restarts the track when position is `> 3 s`, otherwise goes to the previous track (wrapping to the last).
- **Empty & missing-VLC states:** never crashes when the music folder is missing/empty or `libvlc` is unavailable.

## Right-click menu
Built with `widget_core.menu.build_widget_menu`:
1. `Shuffle` (checkable)
2. `Loop: Off`, `Loop: Folder`, `Loop: Track` (mutually exclusive checkable items)
3. `Choose folder...`, `Play default folder` (loads paused; disabled when no default is set), `Set current folder as default`, `Choose default folder...`
4. Canonical block: `Settings...`, `Lock Position`, `Move Widget`, `Rearrange Desktop Layout (Ctrl+Alt+L)`, `Global Layout Lock`, `Opacity`, `Background & Blur`, `Start with Windows` / `Start when I sign in`, `Quit`

## Persistence
Settings are stored in `%APPDATA%\DesktopWidgets\NowPlaying\config.json` (Windows) or `~/.config/DesktopWidgets/NowPlaying/config.json` (Linux) with unknown keys preserved. On launch, folder, track, and position are restored **paused** (never auto-plays). Position is saved every `5 s` and on quit.

## Dependencies (`now_playing/requirements.txt`)
- `python-vlc==3.0.21203`
- `mutagen==1.48.1`
- Optional: `ffmpeg` on `PATH` for automatic EBU R128 volume normalization (gracefully skipped when absent).

Both Python packages are omitted from `requirements-build-linux.txt` so Linux CI runs safely without `libvlc` or `mutagen`.

## Run (`cmd`)
`build.py` freezes it as `dist\DesktopWidgets\NowPlaying.exe`, next to the other widgets and sharing their `_internal` folder. Installed:
```cmd
"%LOCALAPPDATA%\Programs\DesktopWidgets\NowPlaying.exe"
```
**Start with Windows** (right-click menu) writes `DesktopWidgets.NowPlaying` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, pointing at the exe it runs from; the installer's startup task writes the same value.

From source:
```cmd
.build-venv\Scripts\pythonw.exe now_playing\now_playing.py
```

## Run tests (`cmd`)
```cmd
set QT_QPA_PLATFORM=offscreen
.build-venv\Scripts\python.exe -m unittest discover -s now_playing\tests -p "test_*.py" -v
```

## Selftest (`cmd`)
```cmd
set QT_QPA_PLATFORM=offscreen
.build-venv\Scripts\python.exe now_playing\now_playing.py --selftest
```
