# Weather Summary Integration Note

The unified `widget_core` patch previously staged here (`weather_widget_unified.patch`) has now been adopted directly into [`weather_widget/`](../../weather_widget/README.md) with:

- Stdlib `urllib.request` Open-Meteo fetching + WMO condition decoding + plain-English fallback + optional local Ollama summaries ([`weather_summarizer.py`](../../weather_widget/weather_summarizer.py))
- Non-blocking `QThread` refresh, configurable auto-refresh timer, system tray icon, editable **Weather** settings tab, native DPI geometry sync, OS autostart, and `--selftest` ([`weather_widget.py`](../../weather_widget/weather_widget.py))
- Direct contract tests in [`widget_core/tests/test_weather_widget.py`](../../widget_core/tests/test_weather_widget.py)

To scaffold a brand-new custom widget instead, run:
```cmd
python scripts\new_widget.py "My Weather Widget"
```
