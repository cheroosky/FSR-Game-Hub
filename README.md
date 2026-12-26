# FSR Game Hub

AMD's Windows app, rebuilt for Linux: the same layout, with your games, one-click presets, tuning, display and recording.

![The game library](screenshots/games.png)

![One game's page](screenshots/game.png)

The games in these pictures are made up.

## What it does

- **Home**: recently played games, live gauges, recording and display.
- **Gaming > Games**: your games with covers, from Steam and elsewhere. Each one can have its own settings.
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

## Games outside Steam

The hub finds them by itself: games in your app menu, Lutris, Heroic, launch scripts in `~/Games`, and game folders in `~/Games`. For anything else there is **Add a game**, and **Hide** takes one out again.

- Start them from the hub to use its settings. They work when the game's launcher uses GE-Proton.
- A launcher with frame generation of its own is left alone. Its other modes are under **More ways to play**.
- A shortcut whose game is gone says **Not installed**.
- A game folder without a launcher is started with [umu](https://github.com/Open-Wine-Components/umu-launcher).
- Games from Lutris and Heroic keep the settings from there.

## Extra frames, Anti-Lag and Boost in any game

These are the hub's own work, in [`native/`](native). A layer sits between a game and the screen. It works with 64-bit games that use Vulkan, which includes DirectX 9 to 12 games in Proton. It is new and has only been tried in a small test program so far, not in real games.

- **Fluid Motion Frames** guesses the motion between two frames and draws the one in between.
- **Anti-Lag** keeps frames from queueing up. **Max** lets none wait.
- **Boost** draws scenery at half detail while the picture turns fast. It needs Vulkan 1.3.

It is not better than DLSS or FSR's own frame generation. Those get exact motion from the game, so use **AI Frame Generation** when a game has FSR 3.1 frame generation.

Build it with `make` in `native/` (needs a C compiler, glslang, the Vulkan loader and Vulkan headers 1.4.317 or newer, which are newer than the ones in Ubuntu 24.04).

## Noise Suppression

Makes a second microphone called "Noise Suppressed Mic" with [RNNoise](https://github.com/werman/noise-suppression-for-voice). Your real microphone and your default one stay as they are. It needs `librnnoise_ladspa.so`, which the Nix package brings along. From a plain checkout on NixOS: `nix build nixpkgs#rnnoise-plugin.ladspa -o native/build/rnnoise`.

## What Windows has and this doesn't

- Automatic overclocking, and streaming without OBS.
- Ryzen power limits (PPT, TDC, EDC). AMD's Linux driver for them is not in the kernel yet.

## How it works

For Steam games you press **Set up Steam** once. Steam closes, the hub puts its small launcher into your games' launch options, and Steam opens again. What you had there stays, a backup goes to `~/.local/share/fsr-game-hub/steam-backups`, and **Undo** in Settings takes the launcher out. Steam's files are only written while Steam is closed, and only if reading the result back shows that nothing else changed.

After that a game's settings are looked up each time it starts. If the hub is missing or broken, the game just starts as normal. Nothing is copied into your game folders. The first start with FSR 4 can take longer, because GE-Proton downloads AMD's files.

**Anti-cheat:** OptiScaler, sharpening and the hub's own layer are locked for games where the hub finds anti-cheat. It can't know every kind, so be careful with online games.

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
