# Weather Summary Widget

A `widget_core`-native PySide6 desktop card showing current weather from [Open-Meteo](https://open-meteo.com/) with optional local [Ollama](https://ollama.com/) one-sentence summaries and automatic plain-English fallback.

## Features
- Canonical right-click and system tray menu (locked and unlocked)
- 8-direction edge/corner resizing, dragging, and multi-display/DPI clamping
- Non-blocking background weather fetch with configurable auto-refresh interval
- Editable **Weather** settings tab (location label, latitude, longitude, refresh minutes, optional Ollama toggle + model) alongside shared **Appearance** and **Layout & Startup** tabs
- Zero extra HTTP dependencies (`weather_summarizer.py` uses Python stdlib `urllib.request`)

## Run (`cmd`)
From the repository root:
```cmd
.build-venv\Scripts\python.exe weather_widget\weather_widget.py
```
Quick self-test (no network call, no registry write):
```cmd
set QT_QPA_PLATFORM=offscreen
.build-venv\Scripts\python.exe weather_widget\weather_widget.py --selftest
```
Run the summarizer standalone:
```cmd
python weather_widget\weather_summarizer.py --location "London" --lat 51.5072 --lon -0.1276
```

## Make Your Own Custom Weather Widget
Edit `weather_summarizer.py` and `weather_widget.py` directly, **or** scaffold a brand-new widget with full contract tests in one command:
```cmd
python scripts\new_widget.py "My Weather Widget"
```
