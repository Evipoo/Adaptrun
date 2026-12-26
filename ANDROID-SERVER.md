# Run AdaptRun on an Android tablet (home server)

One always-on tablet runs AdaptRun. Your phone and desktop open it in a browser, so every device
sees the same plan, history and settings, and only one copy syncs with Intervals.icu.

This guide is written for **Android 13**. Allow about 30 minutes, most of it waiting for the install.

```
   phone ──┐
           ├──► tablet (AdaptRun + your data) ──► Intervals.icu / Open-Meteo
 desktop ──┘
```

---

## What you need

- **The tablet**: Android 7 or newer, plugged in, on your home Wi-Fi.
- **Termux from [F-Droid](https://f-droid.org/packages/com.termux/)** on the tablet. Don't use the
  Play Store version: it has no add-ons. The installer offers the two add-ons for you, from the same
  source as your Termux:
  - **Termux:Boot**: starts AdaptRun again after the tablet restarts.
  - **Termux:Widget** (optional): home-screen buttons for start/stop/update.
- **Tailscale** (Play Store, free) on the tablet, phone and desktop. You only need it to use AdaptRun
  away from home. You can add it later.

---

## Step 1: Bring your existing data (skip if you're starting fresh)

1. On the device you use AdaptRun on now, open the **System** tab and tap **Download SQLite DB Backup**.
   You get a file called `adaptrun-backup-YYYY-MM-DD.db`. *(Downloaded backups scrub plaintext secrets — `intervals_api_key` and `notification_webhook_url` — so you will re-enter them in **System** after importing.)*
2. Put that file in the tablet's **Download** folder (USB cable, Google Drive, email or Quick Share
   all work). The installer finds it there and imports it. After the first login, open **System** and
   re-enter your Intervals.icu API key (and webhook URL, if used).

## Step 2: Install

1. Open **Termux** on the tablet.
2. Type (or paste) this line and press Enter:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Evipoo/Adaptrun/main/install-termux.sh | bash -s -- --server
   ```

3. Tap **Allow** when Android asks for storage access.
4. Wait 10–20 minutes. Near the end it offers **Termux:Boot** and **Termux:Widget**. Answer **Y**,
   and for each one:
   - the first time only, Android asks to allow Termux to *install unknown apps*: turn it on and go back;
   - tap **Install**;
   - return to Termux and press Enter.

   It then opens Termux:Boot once by itself (that's what lets it run at startup). Just come back to Termux.
5. When it finishes, it prints a box like this:

   ```
    Status:   RUNNING
    Open one of these on your phone or desktop:
      At home (same Wi-Fi):   http://192.168.1.23:8000
      Anywhere (Tailscale):   http://100.101.102.103:8000
    Access token (type it when asked, once per device):
      k7m2p-x9q4r-h3tnw-a8ycz
   ```

   **Take a screenshot.** You can show this box again at any time by running `~/adaptrun-info.sh`
   (or tapping **AdaptRun-Info** on the widget).

## Step 3: Stop Android from shutting AdaptRun down

Android closes background apps to save battery. Do all four of these, or AdaptRun will stop after
a few hours.

1. **Check start-at-boot:** the installer opens Termux:Boot once for you. If you skipped it or it
   didn't open, open the **Termux:Boot** app once from your app drawer. Nothing visible happens;
   opening it is enough.
2. **Set battery to Unrestricted:** go to *Settings → Apps → Termux → App battery usage* and choose
   **Unrestricted**. Do the same for **Termux:Boot** and **Tailscale**.
   On Samsung, also go to *Settings → Battery → Background usage limits → Never sleeping apps* and add all three.
3. **Turn off the child process limit.** Android 12 and newer stop processes that apps start in the
   background. Use **one** of these:
   - **On the tablet:** go to *Settings → About tablet* and tap **Build number** 7 times to unlock
     Developer options. Then open *Settings → System → Developer options → Feature flags* and turn
     **off** `settings_enable_monitor_phantom_procs`.
   - **From a computer** (if your tablet has no *Feature flags* menu): turn on *USB debugging* in
     Developer options, connect the tablet, and run:
     ```bash
     adb shell settings put global settings_enable_monitor_phantom_procs false
     ```

   Either way, the setting survives restarts.
4. **Leave Termux in the background.** Keep its notification (it says *wake lock held*). Don't tap
   **Exit** on that notification.

## Step 4: Connect your phone and desktop

### At home

1. On your phone or desktop, open the **At home** address from the box, e.g. `http://192.168.1.23:8000`.
2. Enter the **access token** when the page asks. Each browser asks only once.
3. On your phone, open Chrome's **⋮** menu and choose **Add to Home screen** to get an app icon.

> Tip: in your router's settings, reserve a fixed IP address for the tablet (often called a
> *DHCP reservation*) so this address never changes.

### Away from home (Tailscale)

1. Install **Tailscale** on the tablet and sign in. Then go to *Settings → Network & internet → VPN*,
   tap the gear next to Tailscale and turn on **Always-on VPN**.
2. Install Tailscale on your phone and desktop, signed in to the same account.
3. Run `~/adaptrun-info.sh` on the tablet again. The **Anywhere** line now shows the tablet's
   `100.x.x.x` address. The Tailscale app shows the same address.

**Use the Tailscale address on every device, even at home.** It works everywhere, never changes, and
you only enter the token once per device. Each different address counts as a separate site in your
browser, so each would ask for the token again.

> Your browser shows "Not secure" next to the address. That's expected: the tablet serves plain
> `http`. Over Tailscale the connection is still encrypted end to end. The only downside is that the
> home-screen icon opens a browser tab instead of a full offline app.

### Stop the old copies

If AdaptRun used to run on your phone (Termux) or desktop, stop it there (the **Stop-AdaptRun**
widget, or close the desktop server). Two running copies would both push workouts to your
Intervals.icu calendar.

## Step 5: Check it survives a restart

Restart the tablet, wait two minutes, then open AdaptRun on your phone. If it loads, you're done.

---

## Day to day

To get the widget buttons, long-press your home screen, choose **Widgets → Termux:Widget** and drop it on the screen.

| Task | Widget button | Termux command |
| --- | --- | --- |
| Show status, addresses and token | AdaptRun-Info | `~/adaptrun-info.sh` |
| Start (and open on the tablet) | AdaptRun | `~/run-adaptrun.sh` |
| Stop | Stop-AdaptRun | `~/stop-adaptrun.sh` |
| Update to the latest version | Update-AdaptRun | `~/update-adaptrun.sh` |

- **Updating** restarts AdaptRun automatically. Your data and token are kept. Launcher scripts live under `~/adaptrun/scripts/termux/` with thin stubs in `~/` and `~/.shortcuts/`.
- **Crash protection:** if AdaptRun crashes, it restarts by itself within ~5 seconds (backing off to 60 seconds if it crashes within the first minute). If it freezes, it restarts after 3 failed health checks (~90 seconds).
- **Backups:** AdaptRun keeps rolling backups in `~/adaptrun/backups` on the tablet. Old tablet
  storage can fail, so every few weeks use **System → Download SQLite DB Backup** on your desktop to
  keep a copy somewhere else. Exported backups omit your Intervals.icu API key and webhook URL, so re-enter them in **System** after restoring onto a new device.
- **Change the token** (e.g. a device was lost): edit `~/.adaptrun-server.env`, then run
  `~/stop-adaptrun.sh && ~/run-adaptrun.sh`. Every device asks for the new token.
- **Host header allow-list (optional pinning):** when `ADAPTRUN_AUTH_TOKEN` is set (as in server mode), AdaptRun accepts requests from your LAN and Tailscale IP addresses automatically. If you want to restrict accepted `Host` headers explicitly, set comma-separated `ADAPTRUN_ALLOWED_HOSTS=100.x.x.x,192.168.1.23` in `~/.adaptrun-server.env` (or `*` to allow any host).
- **Turn off server mode:** re-run `bash ~/adaptrun/install-termux.sh --local` (only after stopping any running instance if changing launch mode).

## Battery safety

An old battery that sits on the charger all day can swell. If the tablet has a charge-limit option
(e.g. Samsung *Protect battery*), turn it on. If not, a smart plug that charges on a schedule works
too. Keep the tablet somewhere ventilated, not in a closed cupboard, and replace it if the case starts
to bulge.

---

## Troubleshooting

| Problem | What to try |
| --- | --- |
| Phone can't reach the tablet at home | Make sure both are on the same Wi-Fi (not a guest network). Run `~/adaptrun-info.sh`; the address may have changed (see the DHCP tip). |
| Tailscale address doesn't load | Check that Tailscale says *Connected* on both devices and that Always-on VPN is set on the tablet. |
| It keeps asking for the token | The token was mistyped. Copy it exactly from `~/adaptrun-info.sh`. |
| Works for a while, then stops | Re-check Step 3, especially the battery setting and the child process limit. Look at the log: `tail -n 50 ~/adaptrun/adaptrun.log`. |
| Not running after a restart | Open the Termux:Boot app once, then check that `~/.termux/boot/start-adaptrun` exists (re-run the installer with `--server` if it doesn't). |
