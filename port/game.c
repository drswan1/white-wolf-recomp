// The Witcher 3's settings for Recomp-Framework (win64/runtime/game.h lists every field).
#include "game.h"

const RtGame rt_game = {
    .name = "The Witcher 3",
    .exe = "bin/x64_dx12/witcher3.exe",   // below the game folder: the exe looks for its content two folders up
    .win_dir = "C:\\Program Files\\GOG Galaxy\\Games\\The Witcher 3 Wild Hunt GOTY",
    .data_name = "witcher3-recomp",       // our own folder for saves and settings, not the user's (port/build.py sets it)
    .log_name = "witcher3-recomp",
    .env_prefix = "W3R",
    .steam_folder = NULL,
    .steam_app_id = 0,
    .relaunch_prefix = "witcher3",
    .extra_args = NULL,
    .computer_name = "MAC",
    .windows_env = 1,                     // the exe asks for LOCALAPPDATA and others
    .win32_cursors = 1,
    .guest_cwd = 1,
    .start_in_exe_dir = 1,                // the exe finds its files from its own folder ("..\\gameconf.cfg")
    .check_game_files = 1,                // refuse any exe other than the one that was translated
    .virtual_cursor = 1,                  // while the game hides Windows' pointer, the Mac's stays where it is (in menus with "Hardware Cursor" on it is used)
    .desktop_in_points = 1,               // as under CrossOver: the pointer and the resolution in the game's menu fit
    .exit_thread_signals_handle = 1,
    .decommit_within_host_pages = 1,      // Windows pages are 4 KB, the Mac's are 16 KB
    .offline_no_http = 1,                 // no telemetry or online configuration
    .cpu_avx2 = 1,                        // the exe uses AVX in all its code (T0.1); translated with --avx
    .exact_display_sizes = 1,             // so that the resolution saved under CrossOver is in the list
};
