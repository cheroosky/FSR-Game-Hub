# FSR Game Hub

An unofficial local Linux app for managing OptiScaler installations in Steam games. OptiScaler has no official manager app. This project uses releases only from the OptiScaler GitHub repository, lets the user inspect the target executable directory, records every copied file, and supports restore. It never applies a DLL to every game merely because a game is installed.

## Product behavior

- Discover installed Steam games from `libraryfolders.vdf` and `appmanifest_*.acf` across libraries.
- Show probable Windows executable directories, detected upscaler inputs, existing OptiScaler files, and per-game status. Mark uncertain games for manual directory selection.
- Download the stable OptiScaler `.7z` release from GitHub or import the exact same release archive. Verify its GitHub-published SHA-256 digest before extraction to a private cache.
- Install to a selected game executable directory, preserving any original colliding files and a manifest for rollback. Use a supported proxy DLL name selected per game and never replace an existing non-hub DLL silently.
- When Save settings is used for a game without a managed install, obtain the verified official release automatically, install it in the selected executable folder, and apply the chosen settings. Keep the collision prompt and cancel the queued install if the selected game or folder changes while downloading.
- Restore keeps edited managed files and their original backups, plus a reduced manifest so restoration can be retried after reviewing those files.
- Manage per-game OptiScaler.ini and generate the Steam launch option string (`PROTON_FSR4_UPGRADE=1 WINEDLLOVERRIDES=dxgi=n,b %command%` for a dxgi install). Keep Steam's own local config untouched; copy/paste is explicit.
- Select OptiScaler's FSR 4 quality preset, frame generation mode, watermark, and spoofing settings per game. Existing hub-managed settings load when a game is selected.
- Add MangoHud metrics and GameMode to the copied Steam launch options, and show live Radeon temperature, power, and fan readings. The right pane scrolls on smaller displays; Ctrl+R refreshes games and Ctrl+L copies launch options.
- Offer experimental frame generation settings per game. Game compatibility must be checked in game; OptiScaler's overlay remains authoritative. Link to LACT for GPU-wide tuning and lsfg-vk-ui for broader Vulkan frame generation.
- Show whether the proposed AMD Ryzen AOD CPU tuning driver is present. Its kernel interface is still under review, so Game Hub does not write firmware power limits or imply they are active. AOD is separate from Radeon GPU tuning in LACT.
- Never claim FSR 4 is active from file presence alone; require in-game overlay confirmation.

## Sources

- https://github.com/optiscaler/OptiScaler
- https://github.com/optiscaler/OptiScaler/wiki/Automated-Installation
- https://github.com/optiscaler/OptiScaler/wiki/Manual-Installation
- https://github.com/optiscaler/OptiScaler/wiki/FSR4-Compatibility-List
- https://lsfg-vk.dev/docs/getting-started/

## Run and verify

Launch **FSR Game Hub** from the application menu or desktop, or run `./run-fsr-game-hub`. The local shortcuts run this working copy. The launcher uses the installed PySide6 environment; set `FSR_GAME_HUB_PYTHON` to use another Python with PySide6. It clears inherited Qt plugin paths to prevent conflicts after desktop updates. `package.nix` provides a packaged alternative with PySide6 and 7-Zip.

Run `QT_QPA_PLATFORM=offscreen /path/to/pyside-python -m unittest discover` for backend and GUI regression checks. Steam discovery covers native and Flatpak installations. Managed games load their installed proxy DLL; restore before changing it. Hub-saved INI changes remain fully restorable, while later external edits are preserved. Archive imports run in the background; close the hub after release operations finish.

## License

MIT. See [LICENSE](LICENSE).
