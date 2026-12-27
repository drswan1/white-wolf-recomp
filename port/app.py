#!/usr/bin/env python3
"""Make an app of the compiled port, for starting with a double click: work/The Witcher 3 (native).app

  port/app.py

It is the same as port/play.py without the terminal, with the same folder for settings, saves and logs (work/play). It can be
moved, e.g. to the Applications folder, but this project has to stay where it is. After each port/build.py compile: make it
again. It holds the game's program and icon, made from your own copy of the game: keep it for yourself."""
import json, os, plistlib, shutil, struct, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build                                    # noqa: E402
from build import sandbox                       # noqa: E402

NAME = "The Witcher 3 (native)"
APP = os.path.join(build.REPO, "work", NAME + ".app")
ICON = "goggame-1495134320.ico"                 # in the game's folder, from GOG
INFO = {"CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleExecutable": "start", "CFBundleIconFile": "icon",
        "CFBundleIdentifier": "local.recomp.witcher3" + build.COPY, "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "0.1",
        "CFBundleVersion": "1", "LSMinimumSystemVersion": "26.0", "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.games", "GCSupportsGameMode": True,
        "NSDocumentsFolderUsageDescription": "To copy your saves and settings from the original's folder into the port's own, "
                                             "once. Nothing is changed there."}


def start_program(target, python, play):
    """The app's own program, which gets everything ready with `play` and then becomes the game's"""
    text = lambda name, value: "-D%s=%s" % (name, json.dumps(value, ensure_ascii=False))
    subprocess.run([sandbox.APPLE + "/bin/clang", "-isysroot", sandbox.SDK, "-mmacosx-version-min=26.0", "-O2", "-Wall", "-Wextra",
                    "-Werror", text("PYTHON", python), text("PLAY", play), os.path.join(build.REPO, "port", "app_start.c"),
                    "-framework", "CoreFoundation", "-o", target], check=True)


def largest_picture(ico):
    """The largest of the pictures in a Windows icon file, as it is there: a PNG if it is 256 pixels wide"""
    count = struct.unpack_from("<H", ico, 4)[0]
    entries = [struct.unpack_from("<BBBBHHII", ico, 6 + 16 * k) for k in range(count)]
    width, *_, size, at = max(entries, key=lambda entry: entry[0] or 256)           # 0: 256
    return ico[at:at + size]


def exe_icon(exe, target):
    """The icon in a Windows program, as an icon file with only its largest picture"""
    import lief                                 # only in .venv
    max(lief.parse(exe).resources_manager.icons, key=lambda picture: picture.width or 256).save(target)


def icon(target, folder):
    """The game's own icon in the sizes that macOS wants"""
    picture, icons = os.path.join(folder, "icon.png"), build.empty_folder(os.path.join(folder, "icon.iconset"))
    from_gog = os.path.join(build.w3_root(), ICON)
    if os.path.exists(from_gog):
        with open(from_gog, "rb") as f, open(picture, "wb") as png:
            png.write(largest_picture(f.read()))
    else:
        exe_icon(os.path.join(build.w3_root(), build.BIN, "witcher3.exe"), picture + ".ico")
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", picture + ".ico", "--out", picture], check=True, stdout=subprocess.DEVNULL)
    for size in (16, 32, 128, 256):
        for scale, name in ((1, "icon_%dx%d.png"), (2, "icon_%dx%d@2x.png")):
            if size * scale <= 256:
                subprocess.run(["/usr/bin/sips", "-z", str(size * scale), str(size * scale), picture, "--out",
                                os.path.join(icons, name % (size, size))], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["/usr/bin/iconutil", "-c", "icns", icons, "-o", target], check=True)


def make():
    compiled = os.path.join(build.PORT, "build", "boot")
    if not os.path.exists(compiled):
        sys.exit("The port isn't compiled yet: see port/README.md.")
    folder = build.empty_folder(os.path.join(build.TMP, "app"))
    app = os.path.join(folder, NAME + ".app")
    programs, resources, libraries = (os.path.join(app, "Contents", d) for d in ("MacOS", "Resources", "Frameworks/mullion"))
    for d in (programs, resources):
        os.makedirs(d)
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump(INFO, f)
    icon(os.path.join(resources, "icon.icns"), folder)
    start_program(os.path.join(programs, INFO["CFBundleExecutable"]), build.PYTHON, os.path.join(build.REPO, "port", "play.py"))
    build.stage_mullion(libraries)
    subprocess.run(["/bin/cp", "-c", compiled, programs], check=True)       # -c: shares the disk space with the original
    for code in [os.path.join(libraries, name) for name in sorted(os.listdir(libraries))] + [os.path.join(programs, "boot"), app]:
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", code], check=True, stderr=subprocess.DEVNULL)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    shutil.rmtree(APP, ignore_errors=True)
    os.rename(app, APP)
    shutil.rmtree(folder)
    print("%s\nOpen it with a double click. Quit with Command-Q or in the game's menu." % APP)


if __name__ == "__main__":
    if sys.argv[1:]:
        sys.exit(__doc__)
    make()
