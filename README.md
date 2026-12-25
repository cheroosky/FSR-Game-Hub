# FSR Game Hub

AMD's Windows app, rebuilt for Linux: the same layout, with your Steam games, one-click presets, tuning, display and recording.

## What it does

- **Home**: recently played games, live gauges, recording and display.
- **Gaming > Games**: your Steam games with covers. Each one can have its own settings.
- **Gaming > Graphics**: the same settings for all games at once.
  - Presets: Boost, Quality, Eco and Default. Each says what it really turns on for that game.
  - FSR 4 for games with FSR 3.1, and through OptiScaler for games with only DLSS, XeSS or older FSR.
  - Frame generation (experimental) and the OptiScaler menu.
  - Super Resolution, Anti-Lag, sharpening, FPS limit, V-Sync, anisotropic filtering, metrics overlay.
- **Gaming > Display**: resolution, refresh rate, FreeSync, HDR, wide color and brightness (KDE Plasma).
- **Record & Stream**: Instant Replay with [Serana](https://github.com/cheroosky/clipping-software-linux).
- **Performance > Metrics**: live graphs of the graphics card, processor and memory.
- **Performance > Tuning**: clock speed, voltage, memory, fan and power limit, with Quiet, Balanced and Rage presets. It all goes through [LACT](https://github.com/ilya-zlobintsev/LACT), changes only what you change, and goes back by itself unless you press Keep.

A setting a game can't use is locked, and it says why. The hub never says FSR 4 is running because of some files: turn on **FSR Label** and look for FSR's own label in the game.

## What Windows has and this doesn't

- Fluid Motion Frames in every game. On Linux that is lsfg-vk, which needs Lossless Scaling from Steam.
- Anti-Lag in every game. Here it only works in games with an Anti-Lag 2 option.
- Radeon Boost, Noise Suppression, the stress test, automatic overclocking, and streaming without OBS.
- Ryzen power limits (PPT, TDC, EDC). AMD's Linux driver for them is not in the kernel yet.

## How it works

You press **Set up Steam** once. Steam closes, the hub puts its small launcher into your games' launch options, and Steam opens again. What you had there stays, a backup goes to `~/.local/share/fsr-game-hub/steam-backups`, and **Undo** in Settings takes the launcher out. Steam's files are only written while Steam is closed, and only if reading the result back shows that nothing else changed.

After that a game's settings are looked up each time it starts. If the hub is missing or broken, the game just starts as normal. Nothing is copied into your game folders. The first start with FSR 4 can take longer, because GE-Proton downloads AMD's files.

**Anti-cheat:** OptiScaler and sharpening are locked for games where the hub finds anti-cheat. It can't know every kind, so be careful with online games.

## What you need

- An AMD graphics card, Steam (not the Flatpak one), Python and PySide6
- [GE-Proton](https://github.com/GloriousEggroll/proton-ge-custom) for FSR 4, Anti-Lag, upscaling and sharpening
- [LACT](https://github.com/ilya-zlobintsev/LACT) for tuning
- Optional: MangoHud, GameMode, What Lagged, Serana

FSR 4 is made for RX 9000 cards.

## Run it

```
./run-fsr-game-hub
```

Set `FSR_GAME_HUB_PYTHON` to use another Python that has PySide6. On NixOS there is `package.nix`.

Tests: `QT_QPA_PLATFORM=offscreen python3 -m unittest`

Not made by AMD or Valve. MIT, see [LICENSE](LICENSE).
