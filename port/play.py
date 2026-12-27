#!/usr/bin/env python3
"""Play the port: with sound, controllers and the whole screen, for as long as you like.

  port/play.py [--saves] [--mute] [--from FOLDER] [--seconds N] [--env NAME=VALUE] [-- game options]
  port/app.py    makes an app of it, for starting with a double click

The first start copies the original's settings and saves (from ~/Documents/The Witcher 3, or FOLDER) into the port's own
folder, work/play/data. The port never sees the original's folder and changes nothing there: what you play in one is not in
the other. --saves copies saves again that the port doesn't have yet. --mute: without sound. --seconds, --env: for tests.

It needs a compiled port (port/README.md). The log, with the frame rate every 10 seconds: work/play/home/Library/Logs.
Quit in the game's menu, or with Command-Q; Control-C in the terminal ends it at once."""
import os, re, shlex, shutil, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build                                    # noqa: E402
import shader_store                             # noqa: E402
from build import sandbox                       # noqa: E402

FOLDER = os.path.join(build.REPO, "work", "play")
DATA, HOME, LOG = (os.path.join(FOLDER, d) for d in ("data", "home", "log"))
ORIGINAL = os.path.expanduser("~/Documents/The Witcher 3")
DOCUMENTS = os.path.join("c", "users", "Player", "Documents", "The Witcher 3")
SHADERS = build.SHADERS                         # shared with the test runs
# macOS services for playing, besides those for graphics: sound, controllers, becoming the active app, the whole screen without
# the menu bar and the Dock, and being asked to quit, by the Dock or when the user logs out (the sandbox still forbids sending
# such events to other programs)
SERVICES = build.GPU_SERVICES + [
    "com.apple.audio.AudioComponentRegistrar", "com.apple.audio.audiohald",
    "com.apple.GameController.gamecontrollerd", "com.apple.GameController.gamecontrollerd.app",
    "com.apple.GameController.gamecontrollerd.fastpathproxy", "com.apple.GameController.gamecontrollerd.haptics",
    "com.apple.GameController.gamecontrolleragentd", "com.apple.GameController.system-button-service",
    "com.apple.gamecontroller.ConfigService", "com.apple.iohideventsystem",
    "com.apple.coreservices.launchservicesd", "com.apple.CoreServices.coreservicesd", "com.apple.windowmanager.server",
    "com.apple.MenuBarAgent.systemservices", "com.apple.dock.server", "com.apple.dock.fullscreen",
    "com.apple.coreservices.appleevents"]
XESS, FSR2 = b"7", b"5"   # AAMode. The port has no XeSS
FREE_DISK_GB = 5


def convert(settings):
    """The original's dx12user.settings for the port"""
    return re.sub(rb"(?m)^(AAMode=)(\d+)", lambda m: m[1] + (FSR2 if m[2] == XESS else m[2]), settings)


def prepare(data, original, saves=False):
    """The first time: copies of the original's settings and saves. Later: with `saves`, those the port doesn't have."""
    own = os.path.join(data, DOCUMENTS)
    if os.path.isdir(own):
        return copy_saves(original, own) if saves else 0
    new = own + " (not complete)"               # so that a first start that fails is a first start again
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    try:
        found = os.listdir(original)            # PermissionError if macOS refuses. os.path.exists would say that there is none
    except FileNotFoundError:
        found = []
    if "dx12user.settings" in found:
        with open(os.path.join(original, "dx12user.settings"), "rb") as f:
            settings = convert(f.read())
        with open(os.path.join(new, "dx12user.settings"), "wb") as f:
            f.write(settings)
        if "input.settings" in found:
            shutil.copyfile(os.path.join(original, "input.settings"), os.path.join(new, "input.settings"))
    copied = copy_saves(original, new)
    os.rename(new, own)
    return copied


def copy_saves(original, own):
    """Those that `own` doesn't have"""
    theirs, copied = os.path.join(original, "gamesaves"), 0
    if os.path.isdir(theirs):
        os.makedirs(os.path.join(own, "gamesaves"), exist_ok=True)
        for name in sorted(os.listdir(theirs)):
            target = os.path.join(own, "gamesaves", name)
            if os.path.isfile(os.path.join(theirs, name)) and not os.path.exists(target):
                shutil.copy2(os.path.join(theirs, name), target)
                copied += name.endswith(".sav")
    return copied


def start_script(command, environment, log):
    """For /bin/sh: starts a command in place of the shell, with this environment and nothing else, and keeps the screen on
    until it ends, also with a controller."""
    quoted = lambda items: " ".join(map(shlex.quote, items))
    return "/usr/bin/caffeinate -di -w $$ >/dev/null 2>&1 &\nexec /usr/bin/env -i %s %s >%s 2>&1 </dev/null\n" % (
        quoted("%s=%s" % setting for setting in environment.items()), quoted(command), shlex.quote(log))


def main(args):
    """--app APP is for the app of port/app.py: the game isn't started, but a script written that does it, in place of the
    app's own program. The last line that this prints is where the script is."""
    options = args[:args.index("--")] if "--" in args else args
    if "-h" in options or "--help" in options:
        return print(__doc__)
    value = lambda name, default: options[options.index(name) + 1] if name in options else default
    app = value("--app", None)
    built = os.path.join(build.PORT, "build")
    program = os.path.join(app, "Contents", "MacOS", "boot") if app else os.path.join(built, "boot")
    if not os.path.exists(program):
        sys.exit("The port isn't compiled yet: see port/README.md.")
    game = os.path.join(build.w3_root(), build.BIN, "witcher3.exe")
    if not os.path.exists(game):
        sys.exit("The Windows game isn't in %s any more. If it is somewhere else now, choose its folder in port/create.py." % build.w3_root())
    if shutil.disk_usage(build.REPO).free < FREE_DISK_GB * 2**30:
        sys.exit("The Witcher 3 needs %d GB of free space on the disk." % FREE_DISK_GB)
    original = os.path.abspath(value("--from", ORIGINAL))
    try:
        copied = prepare(DATA, original, "--saves" in options)
    except PermissionError as fault:
        sys.exit("macOS doesn't allow reading %s, where the original's saves are. Allow it in System Settings, Privacy & Security, "
                 "Files and Folders, and start again." % fault.filename)
    if copied:
        print("%d saves copied from %s" % (copied, original))
    for folder in (os.path.join(HOME, "Library", "Logs"), LOG, SHADERS):
        os.makedirs(folder, exist_ok=True)
    build.link_cache()
    shader_store.take_over(SHADERS, shader_store.version())
    environment = build.environment({"HOME": HOME, "W3R_DATA_DIR": DATA, "MULLION_SHADER_CACHE_PATH": SHADERS,
                                     "RT_LOGTIME": "1", "RT_FPS": "10"})
    if "--mute" in options:
        environment["RT_AUDIO_MUTE"] = "1"
    environment.update(options[i + 1].split("=", 1) for i, o in enumerate(options) if o == "--env")
    command = [program, game, build.w3_root(), *(args[args.index("--") + 1:] if "--" in args else [])]
    write = [HOME, DATA, LOG, SHADERS, build.CACHE, build.temporary_folder()]
    if app:
        rules, script = os.path.join(LOG, "play.sb"), os.path.join(LOG, "start.sh")
        with open(rules, "w") as f:
            f.write(sandbox.profile(write, [app, build.w3_root()], SERVICES))
        with open(script, "w") as f:
            f.write(start_script(["/usr/bin/sandbox-exec", "-f", rules, *command], environment, os.path.join(LOG, "play.log")))
        return print(script)
    mullion = environment["RT_MULLION_DIR"] = build.libraries(built)
    build.stage_mullion(mullion)
    awake = subprocess.Popen(["/usr/bin/caffeinate", "-di", "-w", str(os.getpid())])   # the screen, also with a controller
    print("The Witcher 3 is starting. Its first pictures come after about ten seconds.")
    code = sandbox.run("play", command, LOG, write, [program, mullion, build.w3_root()], environment, SERVICES,
                       limits={"minutes": float(value("--seconds", 1e9)) / 60, "disk_used_gb": 1e9, "free_disk_gb": FREE_DISK_GB,
                               "free_memory_percent": 0}, nice=0, quiet=True)
    awake.terminate()
    log = os.path.join(HOME, "Library", "Logs", "witcher3-recomp.log")
    print("The game has ended%s. Log: %s" % ("" if code == 0 else " with an error (%s)" % code, log))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
