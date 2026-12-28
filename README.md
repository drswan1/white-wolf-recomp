# The White Wolf Launcher

**Bring your own copy of The Witcher 3 and get a native Mac app back.**

The White Wolf Launcher takes the Windows version of The Witcher 3: Wild Hunt that you own and builds a native Apple silicon app from it, on your own Mac. The finished game runs without CrossOver, Wine or Rosetta.

- **The game's code** is translated from x86-64 to C and compiled for Apple silicon, with [Recomp-Framework](https://github.com/NightSightProductions/Recomp-Framework).
- **The graphics** (Direct3D 12) run on Metal, with [Mullion](https://github.com/dttdrv/mullion) and the patches in this repository.
- **DLSS** is handled by Apple's MetalFX.

**There are no game files here, and no built game to download.** Everything that comes from the game is made on your Mac, from your copy, and stays there.

☕ **If you like this project, you can support it on [Ko-fi](https://ko-fi.com/drswan).**

## What the launcher does
- Finds the game in your CrossOver bottles, or lets you choose its folder.
- Downloads the tools it needs, checks them, and builds the app. One progress bar covers the whole job, and you can stop and continue at any time.
- Starts the game.
- Optionally keeps your saves in step with GOG's cloud, and imports saves from Steam or another computer.

## What you need
- A Mac with Apple silicon, macOS 27 and Xcode 27
- **GOG's version 5.02 of the game, installed** (the program file `witcher3.exe` calls itself 5.0.0.1145604). No other version works, and neither does another shop's: the launcher checks and tells you.
- **Automatic updates switched off** for the game in GOG Galaxy. The launcher has to be adapted to each new version, and the finished app goes on reading pictures and sounds from the installed game.
- 40 GB of free space to begin with. The result takes about 3 GB, and the game's own folder has to stay where it is.

## How to use it
```
git clone https://github.com/drswan1/white-wolf-recomp.git
cd white-wolf-recomp
open "The White Wolf Launcher.command"
```
Choose the game's folder if it wasn't found, press **Create**, then **Play**. Creating the app takes about 15 minutes on an M5 with 10 cores.

Put the project in a folder whose path has no spaces, and leave it there afterwards. Without the window: `port/create.py check` and `port/create.py make`.

## Performance
Frames per second on a MacBook Pro with an M5 (10 cores, 16 GB), standing in a village at night, DLSS "Quality", ray tracing off:

| Graphics level | 1920 × 1080: CrossOver | Native | | 3024 × 1964: CrossOver | Native | |
|---|---:|---:|---:|---:|---:|---:|
| Low | 59.8 | **70.4** | +18 % | 28.3 | **33.9** | +20 % |
| Medium | 54.0 | **66.5** | +23 % | 27.2 | **32.6** | +20 % |
| High | 37.0 | **43.1** | +16 % | 16.5 | **18.0** | +9 % |
| Ultra | 33.0 | **37.2** | +13 % | 15.0 | **16.1** | +7 % |
| Ultra+ | 30.7 | **32.4** | +6 % | 14.2 | **15.1** | +6 % |

The two versions were measured a day apart in this table, so differences of a few per cent mean little. These settings were also measured directly one after the other (one pair each, give or take 5 %):

| Setting | CrossOver | Native | |
|---|---:|---:|---:|
| 1920 × 1080, Low, DLSS, night | 58.6 | **67.7** | +16 % |
| 1920 × 1080, High, DLSS, night | 37.2 | **41.6** | +12 % |
| 1920 × 1080, Ultra, DLSS, day | 27.2 | **31.6** | +16 % |
| 1920 × 1080, Ultra, no upscaling, night | 21.8 | **23.4** | +7 % |
| 1800 × 1169, High, DLSS, day | 31.9 | **39.4** | +24 % |
| 1800 × 1169, High, DLSS, night | 37.8 | **41.8** | +11 % |
| 3024 × 1964, High, DLSS, night | 16.2 | **17.8** | +10 % |

## Known limits
- Built and played on one Mac so far.
- Leave ray tracing off: it works, but with 8 to 9 frames per second.
- No frame generation or ray reconstruction. XeSS becomes FSR 2.
- The game itself is always offline: no achievements, no cross-progression.
- Cloud saves: comparing with a real GOG account has worked. Uploading and deleting have only been tested against a stand-in server, so keep a copy of saves you care about.

## Good to know
- The game gets its own copy of your settings and saves. The original's are not changed.
- Signing in to GOG is optional and happens on GOG's own page. The sign-in is kept in your Mac's keychain.
- Comments in the code mention files under `docs/` and `tests/`. Those are working notes and tests that aren't part of this repository.

## Licences and credits
- The patches in `port/mullion` are under the LGPL 2.1 or later, like Mullion itself.
- `port/streamline` holds NVIDIA's header files, under the MIT licence (`port/streamline/license.txt`).
- Recomp-Framework (MIT), Mullion and LLVM are downloaded from their own projects during the build.

This is an unofficial fan project. It is not affiliated with or endorsed by CD PROJEKT RED, GOG, Valve, NVIDIA, Apple or CodeWeavers. The Witcher is a trademark of CD PROJEKT S.A. Please buy the game.
