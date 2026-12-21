# Mobile Companion & Sync Server

Monitor and control your Desktop Widgets from any phone on your local Wi-Fi or Tailscale network — works straight in your mobile browser (installable as a full-screen PWA on Android and iOS) or packaged as an Android APK with Capacitor.

## What it does

- **Hardware Monitor:** Live CPU model, load & temperature, GPU/VRAM/temperature (NVIDIA), RAM usage & DDR speed/type, storage drives with **NVMe SSD / SATA SSD / HDD** badges, top processes, and hardware history.
- **To-Do & SMART Goals:** Two-way live sync with your Desktop Widgets To-Do list and SMART Goals.
- **AI Usage Monitor:** Live limits, favourites, and credits from your configured Usage Monitor providers.
- **Widget Background Controls:** Live frosted-glass blur, dark tint, brightness, and saturation sliders.
- **Optional Multi-Machine Monitoring:** Optionally add Linux servers (over SSH) in `sync_config.json` to get a top host switcher tab with live Linux hardware, Docker containers, and `systemd` service status.

## Calendar
In the Android APK, open Calendar and allow read access. It uses visible phone calendars, including Google calendars synced to Android. No PC connection is needed for this tab. Long-press the home screen, choose Widgets, then Desktop Widgets > Calendar. Tap a day to select it or the heading to open the two-week view. Resize vertically for more events. Android schedules updates roughly every 30 minutes. Opening Calendar also refreshes the card.

The browser view uses the Windows GCal Week Widget cache instead. Set a server token and enter it in Settings. Only dates in the next fortnight with saved data can be shown. The cache timestamp is for the last desktop fetch, which may cover a different date range. Calendar access is read-only.

For Android builds run `npm run sync` after generating the Android project. This copies the tracked native widget sources and registers the provider.

## Quick Start (3 steps)

1. **Install dependencies:**

   ```text
   cd mobile-companion
   pip install -r requirements.txt
   ```

2. **Start the sync server on your PC (Windows or Linux):**

   ```text
   python sync_server.py
   ```

   It automatically detects your hostname, local Wi-Fi IP, and Tailscale IP (if installed), prints a **scannable terminal QR code**, and hosts a `/pair` QR page.

3. **Open on your phone:**
   - Scan the terminal QR code (or open `http://<your-ip>:8888/pair` on your PC) to jump straight into the app.
   - Use **Add to Home Screen** in Chrome or Safari to install it as a full-screen PWA, or download the Android APK from the GitHub Releases page (built automatically by `.github/workflows/build-android.yml`).

*Prefer no Python?* Tick **Mobile Companion Server** during the Windows (`DesktopWidgets-Setup.exe`) or Linux (`./install.sh --components todo,usage,desktop,companion`) installation to install the standalone `CompanionServer` executable.

## Optional: Configuration & Remote Linux Hosts

Copy `sync_config.example.json` to `sync_config.json` (or place it in `%APPDATA%\DesktopWidgets\sync_config.json` on Windows / `~/.config/DesktopWidgets/sync_config.json` on Linux):

- **`port`**: Change the listen port (default `8888`, or set `WIDGET_SYNC_PORT`).
- **`token`**: Set a shared secret (or `WIDGET_SYNC_TOKEN` env var) to require `Authorization: Bearer <token>` on all `/api/*` calls. Enter the same token in the app's Settings modal.
- **`remote_hosts`**: Add any Linux box reachable via passwordless SSH (`user@ip`) to enable the top machine switcher tab with live CPU/GPU/RAM/SSD-HDD drives, Docker container list, and `systemd` unit checks. Leave empty (`[]`) for a clean single-PC view.

## Security

- Accepts connections only from **loopback**, **private RFC1918 LANs** (`10/8`, `172.16/12`, `192.168/16`), and **Tailscale** (`100.64/10`).
- Validates `Host` and `Origin` headers dynamically to block DNS-rebinding and drive-by browser requests.
- Protects critical OS processes from termination via `/api/desktop-monitor/kill-process`.

## Optional: Build an Android APK

```text
cd mobile-companion
npm install
npx cap add android
npm run sync
```

Then open `android/` in Android Studio or run `android/gradlew assembleDebug`.
