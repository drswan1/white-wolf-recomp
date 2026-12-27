# Our patches for Recomp-Framework

[Recomp-Framework](https://github.com/NightSightProductions/Recomp-Framework) (MIT) translates Windows programs to C and brings the
Windows functions they call. The patches apply, in order, to commit `71aa9fa`; `port/build.py setup` does that. Each one has a test in `port/tests`
that failed before it. All are switched by an option, so other games keep the framework's behaviour, except where the table says "fault".

| Patch | What it does |
|---|---|
| 0001-volatile-metadata | `--volatile-metadata`: x86's strict memory order only where the exe asks for it. A third less code (T0.9, part 5) |
| 0002-shared-blocks | Fault: follows a jump from one function into the middle of another (`strcat` into `strcpy`) |
| 0003-exit-code | Fault: `exit(n)` keeps its number while the exit functions run |
| 0004-start-in-exe-dir | `rt_game.start_in_exe_dir`: the current folder at the start is the exe's. The game looks for `..\gameconf.cfg` |
| 0005-sorted-folders | Fault: folder searches return sorted names, as Windows does. Without it the game built its index of files again at each start (7 seconds) |
| 0006-hold-a-key | `RT_INPUT_SCRIPT`: `space+1500` holds a key for 1500 ms |
| 0007-sound-into-files | `RT_AUDIO_FILE=PREFIX`: sound goes to WAV files instead of the loudspeaker |
| 0008-exact-display-sizes | `rt_game.exact_display_sizes`: the screen has the size macOS gives (1800×1169, not rounded to 1800×1170) |
| 0009-mute | `RT_AUDIO_MUTE=1`: silence on the real sound device, for tests |
| 0010-mouse-by-script | `RT_INPUT_SCRIPT`: `mouse=300/-20+400` moves the mouse within 400 ms, `click` and `rightclick` press its buttons |
| 0011-desktop-in-points | `rt_game.desktop_in_points`: the desktop has the size macOS counts (1800×1169, not the 3600×2338 pixels), as under CrossOver. Without it the pointer in the game's menu runs twice as far as the mouse. `RT_DESKTOP=WxH` sets another size. The scripted mouse counts in points |
| 0012-whole-log-lines | Fault: with `RT_LOGTIME=1` the time and the text of a line were written separately, so lines of several threads ran into each other |
| 0013-quit-in-full-screen | Fault: Command-Q, the Dock's "Quit" and logging out did nothing in a game that covers the screen, because its window has no close button. The game gets `WM_CLOSE` now. `RT_INPUT_SCRIPT`: `quit` does the same |
| 0014-dates-and-times | Fault: `GetDateFormatEx` and `GetTimeFormatEx` always failed. The game doesn't check that, so the dates in its list of saves were empty or garbage. macOS writes them now, in the language that is asked for. `GetDateFormatW` and `GetTimeFormatW`, which were missing, do the same |
| 0015-before-messages | `rt_before_messages`: a function of the game's that is called before it looks for new messages, which is where a frame begins. `port/w3_dlss.cpp` puts Reflex's pause there |
| 0016-more-input-by-script | `RT_INPUT_SCRIPT`: `pad=a+500` presses a controller's button, `pad=lstick/-50/100+2000` moves a stick. It is one of macOS's controllers for programs to move, read like a real one. `away+3000`: the player is in another program for 3 seconds |

To change the framework: edit `work/M1/framework` (branch `port`) and commit there, then
`git -C work/M1/framework format-patch -1 --stdout --no-signature --start-number N > port/patches/000N-name.patch`.
