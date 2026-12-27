#!/usr/bin/env python3
"""Build and run the recompiled Witcher 3, starting with milestone M1 (docs/PLAN.md). Needs the user's own installed game.

  port/build.py setup                 unpack the framework, apply port/patches/*.patch, link the game's two programs
  port/build.py check                 prove that the sandbox blocks what it should
  port/build.py test [-k NAME]        tests of our changes (port/tests), on programs written for them; -k: only those with NAME
  port/build.py runtime [-j N]        compile only the runtime (a quick check, no game code)
  port/build.py translate             witcher3.exe and PhysX3Common_x64.dll -> C, in work/M1/port/gen*
  port/build.py compile [-j N] [--trace]   C and the runtime -> work/M1/port/build/boot
  port/build.py run [--seconds N] [--env NAME=VALUE ...] [--trace ADDRESS[,DEPTH] | --backtrace ADDRESS]
                    [--pictures EVERY[:COUNT[:FIRST]]] [--profile] [--walk] [-- game options]

--pictures: saves every EVERY-th frame from frame FIRST (0) on, at most COUNT (30), as PNG files in work/M1/pictures.
With HDR, light.txt there says how bright each picture is.
--walk: loads the newest save ("Continue" in the menu), and then Geralt runs about until the end, the same way each time.
--profile: frames per second and the graphics chip's part in them, at the end (tools/graphics/frame_times.py).
A run makes no noise: what would be heard is in work/M1/sound afterwards, a WAV file for each output the game opened.
--trace, --backtrace: a second build (build-trace) that can show the game's calls as a tree, or who called a function
(port/w3_trace.c).

Every step runs in the sandbox of tools/common/sandbox.py: no network, writing only in work/M1. The game's folder is read
only, and the user's own saves and settings can't even be read: the port keeps its own in work/M1/data.
Everything that comes from the game (gen*, build, data) stays in work/ and is never committed.
"""
import contextlib, filecmp, glob, hashlib, os, random, re, shutil, subprocess, sys

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path[:0] = [os.path.join(REPO, "tools", d) for d in ("common", "content", "graphics")]
import frame_times                              # noqa: E402
import frames                                   # noqa: E402
import sandbox                                  # noqa: E402
import shader_store                             # noqa: E402
import t10_build                                # noqa: E402
from sandbox import APPLE, GPU_SERVICES, SDK, XCODE   # noqa: E402
from common import w3_root                      # noqa: E402

FRAMEWORK_COMMIT = "71aa9fae79a0b9bcdca6d847e604cc7819c933ec"   # github.com/NightSightProductions/Recomp-Framework, MIT
CLONE = os.path.join(REPO, "work", "T0.2", "repos", "NightSightProductions_Recomp-Framework")
M1 = os.path.join(REPO, "work", "M1")
FRAMEWORK, PORT = os.path.join(M1, "framework"), os.path.join(M1, "port")
HOME, DATA, LOG, TMP, CACHE = (os.path.join(M1, d) for d in ("home", "data", "log", "tmp", "cache"))
PICTURES = os.path.join(M1, "pictures")
SOUND = os.path.join(M1, "sound")
PROFILE = os.path.join(M1, "profile")
TRANSLATED = os.path.join(PORT, "translated.txt")   # the checksum of what the C in gen* was made from: translation()


def copy_name(repo):
    """The end of the names that macOS knows the port by: its cache folder and its app. A copy of this project in another folder than
    ~/witcher3-recomp has its own, so that they don't take each other's"""
    return "" if re.fullmatch("/Users/[^/]+/witcher3-recomp", repo) else "-" + hashlib.sha256(repo.encode()).hexdigest()[:8]


COPY = copy_name(REPO)
CACHE_NAME = "witcher3-recomp" + COPY   # what the port's cache folder is called in the user's
SHADERS = os.path.join(HOME, "Library", "Caches", "witcher3-recomp" + t10_build.VARIANT)   # what Mullion has converted
VENV = os.path.join(REPO, ".venv")
PYTHON = os.path.join(VENV, "bin", "python")
SOURCES = ("Makefile", "d3d12.mk", "game.c", "gen_d3d12.py", "w3_d3d12.c", "w3_dlss.cpp", "w3_imports.c", "w3_online.c",
           "w3_trace.c", "w3_vendor.c", "probes.txt")
STREAMLINE = os.path.join(REPO, "port", "streamline")
BIN = os.path.join("bin", "x64_dx12")
PROGRAMS = {"orig.exe": "witcher3.exe", "orig_physx3common_x64.dll": "PhysX3Common_x64.dll"}   # what we call the game's, in PORT
PATCHES = os.path.join(REPO, "port", "patches")
# Direct3D 12 on Metal, made by tools/graphics/t10_build.py (setup, mullion): source and libraries
S3, MULLION, MULLION_BUILD = t10_build.S3, t10_build.MULLION, os.path.join(t10_build.BUILD, "src")
MULLION_LIBRARIES = ("nativemetal/winemetal.dylib", "dxgi/dxgi.dylib", "d3d12/d3d12core.dylib")
LLVM = os.path.join(S3, "toolchain")            # for tools/graphics/shader_text.py


def clone_framework(target):
    """The framework at FRAMEWORK_COMMIT with our patches on top, a commit each"""
    git = ["git", "-C", target, "-c", "user.name=witcher3-recomp", "-c", "user.email=port@localhost",
           "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", CLONE, target], check=True)
    subprocess.run(git + ["checkout", "--quiet", "-b", "port", FRAMEWORK_COMMIT], check=True)
    patches = [os.path.join(PATCHES, name) for name in sorted(os.listdir(PATCHES)) if name.endswith(".patch")]
    subprocess.run(git + ["am", "--quiet", *patches], check=True)


def setup():
    if not os.path.isdir(CLONE):
        sys.exit("First download the framework: git clone https://github.com/NightSightProductions/Recomp-Framework '%s'" % CLONE)
    if not os.path.isdir(FRAMEWORK):
        new = FRAMEWORK + " (not complete)"     # so that a setup that was stopped begins again
        shutil.rmtree(new, ignore_errors=True)
        clone_framework(new)
        os.rename(new, FRAMEWORK)
    for d in (PORT, HOME + "/Library/Logs", DATA, LOG, TMP):
        os.makedirs(d, exist_ok=True)
    copy_sources()
    for link, name in PROGRAMS.items():
        path, target = os.path.join(PORT, link), os.path.join(w3_root(), BIN, name)
        if not os.path.islink(path) or os.readlink(path) != target:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
            os.symlink(target, path)
    print("framework:", FRAMEWORK, "\nproject:  ", PORT)


def copy_if_changed(source, target):
    """make looks at the times, so an unchanged file keeps its own. A program that has the old file open keeps that"""
    if not os.path.exists(target) or not filecmp.cmp(source, target, shallow=False):
        shutil.copyfile(source, target + ".new")
        os.replace(target + ".new", target)


def copy_sources():
    for name in SOURCES:
        copy_if_changed(os.path.join(REPO, "port", name), os.path.join(PORT, name))


def libraries(build):
    """Mullion's folder in one of the port's build folders"""
    return os.path.join(build, "mullion" + t10_build.VARIANT)


def stage_mullion(folder):
    """Mullion's libraries, where the bridge looks for them: in mullion/ next to the program."""
    os.makedirs(folder, exist_ok=True)
    for name in MULLION_LIBRARIES:
        copy_if_changed(os.path.join(MULLION_BUILD, name), os.path.join(folder, os.path.basename(name)))


def temporary_folder():
    """The one macOS gives a program named CACHE_NAME, whatever TMPDIR says. MetalFX puts its networks there. macOS empties it."""
    folder = os.path.join(os.path.realpath(os.confstr(65537)), CACHE_NAME)   # 65537: _CS_DARWIN_USER_TEMP_DIR
    os.makedirs(folder, exist_ok=True)
    return folder


def link_cache():
    """macOS lets a program have a cache folder of its own, but only inside the user's (/var/folders/...): a link there leads
    to work/M1/cache."""
    link = os.path.join(os.confstr(65538), CACHE_NAME)   # 65538: _CS_DARWIN_USER_CACHE_DIR
    os.makedirs(CACHE, exist_ok=True)
    if os.path.realpath(link) != CACHE:
        if os.path.islink(link):
            os.remove(link)
        os.symlink(CACHE, link)


def rules():
    """(write, read) for the sandbox"""
    write = [PORT, HOME, DATA, LOG, TMP, CACHE, temporary_folder()]
    programs = [os.path.join(w3_root(), BIN, name) for name in PROGRAMS.values()]
    return write, [FRAMEWORK, VENV, sandbox.python_base(PYTHON), MULLION, MULLION_BUILD, STREAMLINE, LLVM] + programs


def environment(extra=None):
    env = {"PATH": ":".join([APPLE + "/bin", XCODE + "/usr/bin", "/usr/bin", "/bin"]), "LANG": "en_US.UTF-8", "HOME": HOME,
           "TMPDIR": TMP, "SDKROOT": SDK, "DEVELOPER_DIR": XCODE, "PYTHONDONTWRITEBYTECODE": "1",
           "DIRHELPER_USER_DIR_SUFFIX": CACHE_NAME, "W3_ROOT": w3_root()}   # w3_root() can't read its file in the sandbox
    env.update(extra or {})
    return env


def make(name, *args, minutes):
    copy_sources()
    write, read = rules()
    return sandbox.run(name, [XCODE + "/usr/bin/make", "-C", PORT, "FW=" + FRAMEWORK, "GAME_EXE=orig.exe",
                              "MULLION=" + MULLION, "STREAMLINE=" + STREAMLINE, "PYTHON=%s -I" % PYTHON,
                              "CC=" + APPLE + "/bin/clang", *args],
                       LOG, write, read, environment(), limits={"minutes": minutes})


def translation():
    """A checksum of everything that the translated code is made from: the game's two programs, the translator, its options"""
    tools = [path for folder in ("win64/tools", "tools/ir")
             for path in glob.glob(os.path.join(glob.escape(FRAMEWORK), folder, "**", "*.py"), recursive=True)]
    sources = [os.path.join(w3_root(), BIN, name) for name in PROGRAMS.values()]
    sources += [os.path.join(REPO, "port", name) for name in ("Makefile", "probes.txt")] + [os.path.join(FRAMEWORK, "win64", "win64.mk")]
    total = hashlib.sha256()
    for path in sources + sorted(tools):
        with open(path, "rb") as f:
            total.update(hashlib.sha256(f.read()).digest())
    return total.hexdigest()


def translated():
    """Is the C in gen* complete, and made from what is there now?"""
    try:
        with open(TRANSLATED) as f:
            return f.read() == translation()
    except FileNotFoundError:
        return False


def translate():
    with contextlib.suppress(FileNotFoundError):
        os.remove(TRANSLATED)
    sources = translation()
    code = make("translate", "gen", minutes=60)
    if code == 0:
        with open(TRANSLATED, "w") as f:
            f.write(sources)
    return code


def empty_folder(path):
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path)
    return path


# Keys for RT_INPUT_SCRIPT: past the start films, then the first item of the menu, "Continue". Loading takes 45 s at most
CONTINUE = "6000:space,2500:space,2500:space,2500:space,3000:space,4000:space,7000:enter"


def walk(seconds):
    """CONTINUE, and then running about. 13, 0, 1, 2 are the Mac's codes for W, A, S, D."""
    choose, left = random.Random(3), seconds - 75
    keys = [CONTINUE, "45000:13"]
    while left > 0:
        key, hold = choose.choices([("13", 6), ("0", 1.2), ("2", 1.2), ("1", 1.5), ("space", .1)], [10, 3, 3, 1, 2])[0]
        hold *= choose.uniform(.5, 1.5)
        keys.append("200:%s+%d" % (key, 1000 * hold))
        left -= hold + .2
    return ",".join(keys)


def picture_frames(option):
    """--pictures' EVERY[:COUNT[:FIRST]] as Mullion's MULLION_D3D12_DUMP_FRAMES"""
    every, count, first = (option.split(":") + ["30", "0"][option.count(":"):])[:3]
    return "%s:%s:%s" % (first, count, every)


def run(args):
    options = args[:args.index("--")] if "--" in args else args
    game_options = args[args.index("--") + 1:] if "--" in args else []
    seconds = float(options[options.index("--seconds") + 1]) if "--seconds" in options else 60
    env = {"W3R_DATA_DIR": DATA, "RT_LOGTIME": "1", "MULLION_SHADER_CACHE_PATH": SHADERS}
    env.update(options[i + 1].split("=", 1) for i, o in enumerate(options) if o == "--env")
    env["RT_AUDIO_FILE"] = os.path.join(empty_folder(SOUND), "sound")
    write = [HOME, DATA, LOG, TMP, CACHE, temporary_folder(), SOUND]
    build = os.path.join(PORT, "build")
    for option in ("--trace", "--backtrace"):
        if option in options:
            build = os.path.join(PORT, "build-trace")
            env["W3R_" + option[2:].upper()] = options[options.index(option) + 1]
    if "--pictures" in options:
        write.append(empty_folder(PICTURES))
        env.update(MULLION_LOG_PATH=PICTURES, MULLION_D3D12_DUMP_FRAMES=picture_frames(options[options.index("--pictures") + 1]))
    if "--walk" in options:
        env["RT_INPUT_SCRIPT"] = walk(seconds)
    if "--profile" in options:
        write.append(empty_folder(PROFILE))
        env.update(MULLION_DIAG="profile", MULLION_DIAG_PATH=PROFILE)
    program, mullion = os.path.join(build, "boot"), libraries(build)
    env["RT_MULLION_DIR"] = mullion
    os.makedirs(SHADERS, exist_ok=True)
    stage_mullion(mullion)
    link_cache()
    shader_store.take_over(SHADERS, shader_store.version())
    code = sandbox.run("run", [program, os.path.join(w3_root(), BIN, "witcher3.exe"), w3_root(), *game_options],
                       LOG, write, [program, mullion, w3_root()], environment(env), GPU_SERVICES,
                       limits={"minutes": seconds / 60, "disk_used_gb": 2})
    if "--pictures" in options:
        with open(os.path.join(DATA, "c", "users", "Player", "Documents", "The Witcher 3", "dx12user.settings")) as f:
            hdr = "HdrEnabled=true" in f.read()
        print("%d pictures in %s%s" % (len(frames.convert(PICTURES, hdr=hdr)), PICTURES, " (from HDR)" if hdr else ""))
    if "--profile" in options:
        frame_times.show(PROFILE)
    log = os.path.join(HOME, "Library", "Logs", "witcher3-recomp.log")
    print("log:", log)
    with open(log, errors="replace") as f:
        lines = f.readlines()
    print("".join(lines[:60] + (["... %d lines ...\n" % (len(lines) - 120)] if len(lines) > 120 else []) + lines[max(60, len(lines) - 60):]))
    return code


if __name__ == "__main__":
    a = sys.argv[1:]
    jobs = a[a.index("-j") + 1] if "-j" in a else "8"
    if a[:1] == ["setup"]:
        setup()
    elif a[:1] == ["check"]:
        write, read = rules()
        sys.exit(sandbox.check(LOG, write, read, os.path.join(FRAMEWORK, "README.md"), environment()))
    elif a[:1] == ["translate"]:
        sys.exit(translate())
    elif a[:1] == ["test"]:
        write, read = rules()
        link_cache()
        code = sandbox.run("test", [PYTHON, "-I", "-B", "-m", "unittest", "discover", "-s", os.path.join(REPO, "port", "tests"), *a[1:]],
                           LOG, write, read + [os.path.join(REPO, "port"), os.path.join(REPO, "tools"), CLONE, os.path.join(S3, "src")],
                           environment({"TMPDIR": empty_folder(os.path.join(TMP, "one-test-run"))}),
                           GPU_SERVICES, limits={"minutes": 10}, show_tail=60)
        sys.exit(code)
    elif a[:1] == ["runtime"]:
        sys.exit(make("runtime", "-j" + jobs, "runtime", minutes=20))
    elif a[:1] == ["compile"]:
        # -no_deduplicate: functions with the same code keep their own names
        trace = ["BUILD=build-trace", "GEN_OPT=-O1 -finstrument-functions", "PGO_LDFLAGS=-Wl,-no_deduplicate"] if "--trace" in a else []
        sys.exit(make("compile", "-j" + jobs, *trace, "boot", minutes=150))
    elif a[:1] == ["run"]:
        sys.exit(run(a[1:]))
    else:
        sys.exit(__doc__)
