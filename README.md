# acmm-gui

A graphical front-end for [acmm](https://github.com/philippkosarev/acmm), the cross-platform Assetto Corsa mod manager, with a built-in 3D viewer for `.kn5` models.

> **This is the GUI version.** The original command-line (terminal) version of acmm, and the library this app is built on, were made by **Philipp Kosarev** ([@sihawido](https://github.com/sihawido) / [@philippkosarev](https://github.com/philippkosarev)). All credit for the mod manager itself goes to him — this project only adds a graphical interface on top of his work.

![Main window](docs/main-window.png)

![KN5 viewer](docs/kn5-viewer.png)

## Installation

Requires Python 3.14 or newer, because acmm does.

Windows:
```powershell
py -3.14 -m pip install -r requirements.txt
py -3.14 acmm_gui.py
```

Linux / macOS:
```sh
python3 -m pip install -r requirements.txt
python3 acmm_gui.py
```

Keep `acmm_gui.py` and `kn5_viewer.py` in the same folder.

On first launch the app finds the game through Steam. If that fails, it asks for the folder that contains `AssettoCorsa.exe`, and remembers your choice.

## Features

- **Content browser** with sections for cars, tracks, weather, Python apps, Lua apps and PP filters. Skins are listed under their car and layouts under their track.
- **Filters** for Mods, Kunos and DLC content, plus search by name. Only mods are shown by default, including mod skins on stock cars.
- **Details panel** with the preview image, data from `ui_car.json` / `ui_track.json` (brand, class, power, track length and more), the description, path and size.
- **Sizes** are calculated in the background, so the interface never freezes.
- **Install** from .zip, .7z or .rar archives or from unpacked folders, or drag and drop them onto the window. Before installing, you see everything that was found, can untick items, and mods that are already installed are marked.
- **Remove** with confirmation, plus an extra warning when Kunos or DLC content is selected.
- **Extensions**: status, version and removal of CSP, Pure and Sol. CSP can be downloaded and installed in any version directly from the app.
- Double-click an item, or use "Show in folder", to open its folder.

### KN5 3D viewer

- Open it with the "Open 3D model" button in the details panel, "3D view" in the toolbar or the context menu (Ctrl+3). It works for cars, skins, tracks and track layouts. Any `.kn5` file can be opened with "Open KN5…" or dropped onto the window.
- Cars come with a skin selector: textures from the skin folder replace the model's textures, as in the game. You can also switch between the main model and LOD files.
- Textures missing from LOD files are taken from the other `.kn5` files in the car's folder.
- Tracks load every model listed in `models_<layout>.ini`.
- Controls: left drag rotates, right or middle drag pans, the wheel zooms, a double-click centres the camera on the point under the cursor, and F frames the whole model.
- Wireframe mode, a textures toggle and screenshots are available.
- The "Meshes" panel shows or hides individual parts of the model. Blurred rims, the low-poly cockpit and steering wheel, and damage meshes are hidden by default.
- The viewer also runs on its own: `py -3.14 kn5_viewer.py path\to\model.kn5`, or pass a car or track folder instead of a file.
- Encrypted KN5 files (used by some paid mods) cannot be opened; the viewer shows an error instead.

## Workarounds for acmm bugs

At the time of writing (acmm commit 5aecb1f), the library has two bugs that the GUI works around:

1. Kunos and DLC are swapped in `origin`, because the `_origin_from_*` helpers receive their arguments in the wrong order. The GUI detects this at startup and corrects what it shows, and keeps working once the bug is fixed upstream.
2. `PPFilterAsset.fetch` calls the Lua app fetcher. The GUI uses `core.fetch_ppfilters` directly.

## Credits

- [acmm](https://github.com/philippkosarev/acmm) — the original terminal mod manager and library by Philipp Kosarev ([@sihawido](https://github.com/sihawido)). Everything this GUI does with mods goes through his code.
- The KN5 reader follows the format as implemented in [kn5-converter](https://github.com/RaduMC/kn5-converter) and [blender-assetto-corsa-tools](https://github.com/moppius/blender-assetto-corsa-tools).

## License

GPL-2.0, the same as [acmm](https://github.com/philippkosarev/acmm).
