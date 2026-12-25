# FSR Game Hub

AMD's Windows app has one page per game with a few switches. This is that for Linux and Steam: pick a game, pick a preset, play.

## What it does

- **Your Steam games**, with their covers. Each one has its own settings.
- **Presets**: Standard, Boost, Quality and Quiet. Each shows what it really turns on for that game.
- **FSR 4**: upgrades games that have FSR 3.1. Games with only DLSS, XeSS or older FSR get it through OptiScaler.
- **Frame generation** through OptiScaler (experimental). Games with their own use their own.
- **Anti-Lag**, for games with an Anti-Lag 2 option.
- **Resolution upscaling**: a lower fullscreen resolution, sharpened up to your screen.
- **Sharpening, FPS limit, performance overlay, GameMode.**
- **Performance page**: live graphs, and a power limit that goes back by itself unless you keep it.

A setting a game can't use is locked, and the row says why. The hub never says FSR 4 is running because of some files: turn on **Show FSR label** and look for FSR's own label in the game.

## What it does not do

- Frame generation for every game, like AMD's AFMF. On Linux that is lsfg-vk, which needs Lossless Scaling from Steam.
- Anti-Lag for every game. Only games that support Anti-Lag 2.
- Fans, clocks and voltage. LACT does those, and there is a button for it.

## How it works

You press **Set up Steam** once. Steam closes, the hub puts its small launcher into your games' launch options, and Steam opens again. What you had there stays, a backup goes to `~/.local/share/fsr-game-hub/steam-backups`, and **Undo** in Settings takes the launcher out. Steam's files are only written while Steam is closed, and only if reading the result back shows that nothing else changed.

After that a game's settings are looked up each time it starts. If the hub is missing or broken, the game just starts as normal. Nothing is copied into your game folders. The first start with FSR 4 can take longer, because GE-Proton downloads AMD's files.

**Anti-cheat:** OptiScaler and sharpening are locked for games where the hub finds anti-cheat. It can't know every kind, so be careful with online games.

## What you need

- An AMD graphics card, Steam (not the Flatpak one), Python and PySide6
- [GE-Proton](https://github.com/GloriousEggroll/proton-ge-custom) for FSR 4, Anti-Lag, upscaling and sharpening
- Optional: MangoHud, GameMode, [LACT](https://github.com/ilya-zlobintsev/LACT), What Lagged

FSR 4 is made for RX 9000 cards.

## Run it

```
./run-fsr-game-hub
```

Set `FSR_GAME_HUB_PYTHON` to use another Python that has PySide6. On NixOS there is `package.nix`.

Tests: `QT_QPA_PLATFORM=offscreen python3 -m unittest`

Not made by AMD or Valve. MIT, see [LICENSE](LICENSE).
