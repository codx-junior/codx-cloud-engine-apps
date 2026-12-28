# Android Emulator

KVM-accelerated Android device in the browser, built on
[Docker-Android](https://github.com/budtmo/docker-android). The app publishes
the emulator screen through noVNC, keeps the emulator data on the app volume
and optionally exposes an Appium endpoint.

## Requirements

The server must expose `/dev/kvm` (nested virtualization is enabled on the
engine host). The app stops with a clear error when the device is missing.
Allow 4 CPUs, 8 GB of RAM and 80 GB of disk for Android 14. The first boot of
the emulator takes a few minutes.

## Endpoints

The installer writes the generated credentials to the deployment usage text.

- **Screen:** `https://<host>/?autoconnect=true&password=<VNC password>`.
  The VNC password is required by the emulator's VNC server.
- **Appium:** `https://<host>/appium/`, HTTP basic auth with user `appium` and
  the generated Appium password. Set `APPIUM_ENABLED=false` to disable it.
- **ADB:** inside the server, `docker exec -it cj-android adb devices`. The
  container publishes ADB on `127.0.0.1:5555`; use an SSH tunnel to reach it
  from a workstation.

## Testing apps and websites

Install an APK from inside the server:

```bash
docker exec -it cj-android adb install /path/to/app.apk
```

The emulator image contains Chrome, so a mobile website can be opened at the
emulator's browser, or automated through Appium. Use the `emulator_playstore_*`
image tag when Google Play services or the Play Store are needed:

```json
{ "ANDROID_IMAGE": "budtmo/docker-android:emulator_playstore_14.0" }
```

## Data

`/opt/cj-android/data` is the emulator home and the app's persistent folder.
It holds the AVD user data, installed apps, accounts, browser profiles and the
emulator configuration. Map a server volume or host share to that folder to
keep the same device across server rebuilds.
