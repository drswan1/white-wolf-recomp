#!/usr/bin/python3
"""Make the port from your own copy of the Windows game. Opens a window, The White Wolf Launcher: choose the game, press "Create", and play.

  port/create.py                  the window (port/create_window.swift, port/launcher.icon)
  port/create.py check [GAME]     what is there and what is missing. Changes nothing
  port/create.py make [GAME]      the same work without the window. Control-C stops it, and the next time it goes on from there

GAME is the folder of the installed game, or anything in it. Without it: $W3_ROOT, the folder chosen last time, or where GOG has
installed the game in one of CrossOver's bottles. The port is made for one version of the game, GOG's in GAME_FILES.

It needs a Mac with Apple silicon, macOS 27 and Xcode 27. The tools and sources come from PyPI and GitHub; before anything of
them is used, it is compared with the checksum or commit written down here. Nothing is installed on the Mac: all of it stays in
this project's folder, in work/ and .venv. The game's folder is only read.

The steps are done by the project's own programs (port/README.md, "Build") in their sandbox. It waits for work/mac.lock by itself
(AGENTS.md), so don't start it through lockf. Logs: work/create/log."""
import collections, contextlib, fcntl, glob, hashlib, json, os, plistlib, re, shlex, shutil, signal, subprocess, sys, threading, time

os.environ.pop("MULLION_VARIANT", None)         # the port is made with the usual Mullion
SELF = os.path.realpath(__file__)               # the sandbox knows folders by their real paths, and the others take theirs from this one
sys.path.insert(0, os.path.dirname(SELF))
import app                                      # noqa: E402
import build                                    # noqa: E402
import common                                   # noqa: E402
from build import sandbox, t10_build            # noqa: E402

REPO, S3 = build.REPO, t10_build.S3
FOLDER = os.path.join(REPO, "work", "create")   # the logs, and what the compiler keeps for the window
LOGS = os.path.join(FOLDER, "log")
LOCK = os.path.join(REPO, "work", "mac.lock")   # one build or test at a time on this Mac
UNFINISHED = " (not complete)"                  # the end of a folder's name until everything is in it
LINES = 8                                       # of a log, to show what is going on

VERSION = "5.0.0.1145604"
GAME_FILES = {                                  # the two programs that are translated, in bin/x64_dx12
    "witcher3.exe": "6d0d60127b4fdd9b06d7f4027350bcb2386c1d4b3369424bb41b5510ed5fa534",
    "PhysX3Common_x64.dll": "89b0067b6e85fcf02c89cdeeb3de21a5fcbb8598e38e5b7e2655f316a6074091"}
EXE = os.path.join(build.BIN, "witcher3.exe")
BOTTLES = "~/Library/Application Support/CrossOver/Bottles/*/drive_c/"
PLACES = [BOTTLES + "Program Files*/GOG Galaxy/Games/*", BOTTLES + "GOG Games/*"]
FILE_LIST = "goggame-galaxyFileList.ini"        # GOG's list of everything that belongs to the game

MACOS = XCODE = 27                              # the oldest that will do
REQUIREMENTS = {build.VENV: os.path.join(REPO, "port", "requirements.txt"),
                os.path.dirname(os.path.dirname(t10_build.VENV_PYTHON)): os.path.join(REPO, "tools", "graphics", "requirements.txt")}
FRAMEWORK = ("https://github.com/NightSightProductions/Recomp-Framework", build.FRAMEWORK_COMMIT)
MULLION = ("https://github.com/dttdrv/mullion", "dcbc15ac0d75db7688209a80918cf4c11544849b")
MULLION_HEADERS = ("https://github.com/misyltoad/mingw-directx-headers", "9df86f2341616ef1888ae59919feaa6d4fad693d")   # its submodule
HEADERS = ("https://github.com/mingw-w64/mingw-w64", "9b3dd0125792fe94d16cacdc596dbd42fca1b369")   # v14.0.0
HEADER_FILES = ["%s.h" % name for name in ("d3d12", "d3d12sdklayers", "d3dcommon", "dxgi", "dxgi1_2", "dxgi1_3", "dxgi1_4", "dxgi1_5",
                                           "dxgi1_6", "dxgicommon", "dxgidebug", "dxgiformat", "dxgitype")]
HEADER_FOLDER = os.path.join(S3, "src", "directx-headers-mingw-w64-14.0.0")
LLVM_VERSION = "23.1.7"
LLVM = "https://github.com/llvm/llvm-project/releases/download/llvmorg-%s/llvm-project-%s.src.tar.xz" % (LLVM_VERSION, LLVM_VERSION)
LLVM_SIZE, LLVM_SHA256 = 179158188, "dad1251bcc0b96000c6dc68097b571b7de9794cb77c30c0adbd35d297de6923c"
LLVM_PARTS = ["clang", "cmake", "libc", "llvm", "third-party"]
CODE_FILES = 557                                # that the translator makes of this version of witcher3.exe, 300 functions in each

CORES, MEMORY_GB = os.cpu_count(), os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30
JOBS = str(max(2, min(CORES, int(MEMORY_GB / 2))))   # compilers at the same time: 8 with 16 GB


class Fault(Exception):
    """What has gone wrong, in words for the user"""


class Stopped(Exception):
    """The user has stopped the work"""


# ---- the game ----

def checksum(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def game_folder(chosen):
    """The game's folder for what the user has chosen: that folder, one above it, or one in it. None: there is no game"""
    chosen = above = os.path.realpath(os.path.expanduser(chosen))
    while above != os.path.dirname(above):
        if os.path.isfile(os.path.join(above, EXE)):
            return above
        above = os.path.dirname(above)
    inside = [found for depth in ("*", "*/*") for found in sorted(glob.glob(os.path.join(glob.escape(chosen), depth, EXE)))]
    return inside[0][:-len(EXE) - 1] if inside else None


def version_of(exe):
    """What a Windows program says about itself, such as 5.0.0.1145604. None if it says nothing"""
    with open(exe, "rb") as f:
        found = re.search("FileVersion".encode("utf-16-le") + rb"(?:\0\0)+((?:[^\0]\0)+)", f.read())
    return found and found[1].decode("utf-16-le").split("(")[0].strip()


def missing_files(folder):
    """The files of the game that GOG's list names and that aren't there"""
    try:
        with open(os.path.join(folder, FILE_LIST), encoding="utf-8", errors="replace") as f:
            listed = re.findall(r"^F\d+=((?:bin|content)\\.+?)\s*$", f.read(), re.M)
    except FileNotFoundError:
        return []
    return [name for name in listed if not os.path.exists(os.path.join(folder, *name.split("\\")))]


def game_fault(folder):
    """Why the port can't be made from this game, or None"""
    try:
        for name, expected in GAME_FILES.items():
            path = os.path.join(folder, build.BIN, name)
            if checksum(path) == expected:
                continue
            version = version_of(os.path.join(folder, EXE))
            if version and version != VERSION:
                return "This is version %s of the game. The port is made for GOG's version %s and works with no other." % (version, VERSION)
            return "This isn't the %s of GOG's version %s: it is another shop's, or it has been changed. The port is made for that one only." % (
                name, VERSION)
        missing = missing_files(folder)
    except FileNotFoundError as fault:
        return "%s is missing in this copy of the game." % os.path.basename(fault.filename)
    except OSError as fault:
        return "%s can't be read: %s." % (fault.filename, fault.strerror)
    if missing:
        return "This copy of the game isn't complete: %d of its files are missing, such as %s." % (len(missing), missing[0].replace("\\", "/"))
    return None


def find_game(chosen=None):
    """(the game's folder, why it can't be used or None). Without a choice: the first that will do of those on this Mac"""
    if chosen or os.environ.get("W3_ROOT"):
        folder = game_folder(chosen or os.environ["W3_ROOT"])
        if folder:
            return folder, game_fault(folder)
        if re.search(r"(?i)setup.*\.(exe|bin)$", chosen or ""):
            return None, "This is the game's installer. Install the game first, for example with CrossOver, and choose the folder it is in then."
        return None, "The Witcher 3 isn't in this folder. Its own has the folders “bin” and “content”."
    places = [common.w3_root()] + [path for place in PLACES for path in sorted(glob.glob(os.path.expanduser(place)))]
    games = [folder for folder in places if os.path.isfile(os.path.join(folder, EXE))]
    seen = [(folder, game_fault(folder)) for folder in dict.fromkeys(map(os.path.realpath, games))]
    return next((game for game in seen if not game[1]), seen[0] if seen else (None, None))


def remember(folder):
    """For the port itself and all other programs here: w3_root() in tools/content/common.py"""
    os.makedirs(os.path.dirname(common.CHOSEN), exist_ok=True)
    with open(common.CHOSEN, "w", encoding="utf-8") as f:
        f.write(folder + "\n")


# ---- this Mac ----

def output(*args, input="", env=None):
    """What a program prints. Empty if it isn't there or fails"""
    try:
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", input=input, env=env)
    except OSError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def number(version):
    """27.3 -> 27"""
    return int(re.match(r"\d*", version)[0] or 0)


def mac_needs(space_gb):
    """What has to be done on this Mac first: a list of (what is wrong, what helps, a link to it or None)"""
    needs = []
    if not re.fullmatch(r"[\w/.,+@-]+", REPO):
        needs.append(("This project can't be built where it is.", "make and the compilers need a path without spaces and special characters. "
                      "Move or rename its folder: %s" % shorten(REPO), None))
    system = output("/usr/sbin/sysctl", "-n", "kern.osproductversion")
    if output("/usr/sbin/sysctl", "-n", "hw.optional.arm64") != "1":
        needs.append(("This Mac has an Intel processor.", "The port only runs on Apple silicon (M1 or newer).", None))
    elif number(system) < MACOS:
        needs.append(("macOS %s is too old." % system, "The port needs macOS %d or newer: System Settings, General, Software Update." % MACOS,
                      "x-apple.systempreferences:com.apple.Software-Update-Settings.extension"))
    store = "macappstore://apps.apple.com/app/id497799835"
    if not os.path.isdir(sandbox.XCODE):
        needs.append(("Xcode isn't in the Applications folder.", "Get it from the App Store (it is free), open it once, and let it install what it "
                      "asks for.", store))
    elif number(output("/usr/bin/plutil", "-extract", "Version", "raw", os.path.join(sandbox.SDK, "SDKSettings.plist"))) < XCODE:
        needs.append(("Xcode is too old.", "The port needs Xcode %d or newer." % XCODE, store))
    elif not output("/usr/bin/xcrun", "-sdk", "macosx", "metal", "--version", env=environment()):
        needs.append(("Xcode's Metal compiler is missing.", "Open Xcode, agree to its licence if it asks, and get the Metal Toolchain in Settings, "
                      "Components.", None))
    needed, free = sandbox.LIMITS["free_disk_gb"] * 2**30 / 1e9 + space_gb, shutil.disk_usage(REPO).free / 1e9
    if free < needed:
        needs.append(("The disk is too full: %d GB are free, %d are needed." % (free, needed + 1),
                      "It takes up to %d GB, and it stops when less than %d GB are left, so that the Mac never runs out of space." % (
                          space_gb + 1, needed - space_gb), None))
    return needs


def environment(game=None):
    """For the steps: the same on every Mac, whatever is set in the terminal or in the user's settings for git and pip"""
    keep = {name: value for name, value in os.environ.items() if name in ("HOME", "USER", "TMPDIR") or name.lower().endswith("_proxy")}
    return dict(keep, PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="en_US.UTF-8", DEVELOPER_DIR=sandbox.XCODE, PYTHONUNBUFFERED="1",
                GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_HTTP_LOW_SPEED_LIMIT="1000",
                GIT_HTTP_LOW_SPEED_TIME="60", PIP_CONFIG_FILE="/dev/null", PIP_NO_CACHE_DIR="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
                PIP_NO_INPUT="1", **({"W3_ROOT": game} if game else {}))


# ---- folders made from others ----
# Beside such a folder lies a note that says what it was made from. If that changes, the folder is made again. One without a note was made
# before there was this program, by typed commands. It is taken as it is, and gets its note.

def note(folder):
    return folder + ".made-from.json"


def read_note(folder):
    try:
        with open(note(folder)) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def made_from(folder, source):
    """Is the folder there, and made from this?"""
    return os.path.isdir(folder) and (read_note(folder) or {"source": source})["source"] == source


def write_note(folder, source):
    commit = git(folder, "rev-parse", "HEAD") if os.path.isdir(os.path.join(folder, ".git")) else None
    with open(note(folder), "w") as f:
        json.dump({"source": source, "commit": commit}, f)


def take(folder, source):
    if not read_note(folder):
        write_note(folder, source)


def begin(folder):
    """An empty folder to fill, for put()"""
    return build.empty_folder(folder + UNFINISHED)


def put(folder, source):
    """Puts the finished folder in its place, and the note beside it"""
    shutil.rmtree(folder, ignore_errors=True)
    os.rename(folder + UNFINISHED, folder)
    write_note(folder, source)


def git(folder, *args):
    return output("/usr/bin/git", "-C", folder, *args, env=environment())


def patches_in(folder):
    return [os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.endswith(".patch")]


def patch_ids(text):
    """git's checksum of each change in a patch or log, in their order"""
    return re.findall(r"(?m)^\w+", output("/usr/bin/git", "patch-id", "--verbatim", input=text, env=environment()))


def is_patched(folder, patches):
    """Are the last commits in this folder our patches, all of them, and nothing changed since?"""
    texts = []
    for path in patches_in(patches):
        with open(path, errors="replace") as f:
            texts.append(f.read())
    commits = git(folder, "log", "-p", "--reverse", "--format=commit %H", "HEAD~%d..HEAD" % len(texts))
    return bool(texts) and patch_ids(commits + "\n") == patch_ids("".join(texts)) and not git(folder, "status", "--porcelain")


def source_ready(folder, source, patches):
    return made_from(folder, source[1]) and is_patched(folder, patches)


def prepare_source(work, folder, source, patches, script):
    """Has `script` make a patched source, if there is none or its patches aren't the newest. One in which somebody has changed something
    stays as it is"""
    if source_ready(folder, source, patches):
        return take(folder, source[1])
    if os.path.isdir(folder):
        made = read_note(folder)
        if not made or git(folder, "rev-parse", "HEAD") != made["commit"] or git(folder, "status", "--porcelain"):
            raise Fault("%s isn't what this project's patches make of it, and may hold somebody's changes. If nobody needs them, delete the folder, "
                        "and continue." % shorten(folder))
        shutil.rmtree(folder)
    python(work, script, "setup")
    write_note(folder, source[1])


# ---- the steps ----

def installed(venv, names):
    """The versions of Python packages in a virtual environment; nothing if one is missing or its Python doesn't start"""
    code = "import sys; from importlib.metadata import version; print(*map(version, sys.argv[1:]))"
    return output(os.path.join(venv, "bin", "python"), "-I", "-c", code, *names).split()


def wanted(requirements):
    """The packages that a requirements file names, and their versions"""
    with open(requirements) as f:
        return dict(re.findall(r"(?m)^([\w-]+)==(\S+)", f.read()))


def tools_ready():
    return all(installed(venv, wanted(file)) == list(wanted(file).values()) for venv, file in REQUIREMENTS.items())


def get_tools(work):
    for venv, file in REQUIREMENTS.items():
        if installed(venv, wanted(file)) == list(wanted(file).values()):
            continue
        if not installed(venv, ["pip"]):        # there is none, or its Python is gone, for example after an update of Xcode
            work.command("/usr/bin/python3", "-m", "venv", "--clear", venv)
        work.command(os.path.join(venv, "bin", "python"), "-m", "pip", "install", "--no-deps", "--only-binary", ":all:", "--require-hashes",
                     "-r", file, fault="The Python packages can't be downloaded from PyPI. Is the Mac online?")


def repository(name):
    return os.path.join(S3, "repos", name)


def has_commit(folder, commit):
    return git(folder, "cat-file", "-t", commit) == "commit"


def fetch(work, source, folder, files=()):
    """One commit of a repository, without its history. git compares what comes with the commit's checksum. files: only these"""
    url, commit = source
    if not has_commit(folder, commit):
        if not os.path.isdir(os.path.join(folder, ".git")):
            work.command("/usr/bin/git", "init", "--quiet", folder)
        if not git(folder, "remote"):
            work.command("/usr/bin/git", "-C", folder, "remote", "add", "origin", url)
        work.command("/usr/bin/git", "-C", folder, "fetch", "--depth", "1", *(["--filter=blob:none"] if files else []), "origin", commit,
                     fault="%s can't be downloaded. Is the Mac online?" % url)
        work.command("/usr/bin/git", "-C", folder, "update-ref", "refs/heads/used", commit)     # so that clones of it have it too
    if files:
        work.command("/usr/bin/git", "-C", folder, "checkout", commit, "--", *files, fault="%s can't be downloaded. Is the Mac online?" % url)


def unpack(work, folder, commit, target):
    """The files of a commit, without git's own"""
    archive = os.path.join(FOLDER, "source.tar")
    work.command("/usr/bin/git", "-C", folder, "archive", "-o", archive, commit)
    os.makedirs(target, exist_ok=True)
    work.command("/usr/bin/tar", "-xf", archive, "-C", target)
    os.remove(archive)


MULLION_SOURCE, LLVM_SOURCE = os.path.join(S3, "src", "mullion"), os.path.join(S3, "src", "llvm")
LLVM_FILE = os.path.join(S3, "llvm-%s.tar.xz" % LLVM_VERSION)


def mullion_ready():
    return made_from(MULLION_SOURCE, [MULLION[1], MULLION_HEADERS[1]])


def headers_ready():
    return made_from(HEADER_FOLDER, HEADERS[1]) and all(os.path.exists(os.path.join(HEADER_FOLDER, name)) for name in HEADER_FILES)


def sources_ready():
    return (has_commit(build.CLONE, FRAMEWORK[1]) and mullion_ready() and headers_ready()
            and (compiler_ready() or made_from(LLVM_SOURCE, LLVM_SHA256)))


def get_sources(work):
    fetch(work, FRAMEWORK, build.CLONE)
    if not mullion_ready():
        fetch(work, MULLION, repository("mullion"))
        fetch(work, MULLION_HEADERS, repository("mingw-directx-headers"))
        new = begin(MULLION_SOURCE)
        unpack(work, repository("mullion"), MULLION[1], new)
        unpack(work, repository("mingw-directx-headers"), MULLION_HEADERS[1], os.path.join(new, "include", "native", "directx"))
        put(MULLION_SOURCE, [MULLION[1], MULLION_HEADERS[1]])
    if not headers_ready():
        there = "mingw-w64-headers/include"
        fetch(work, HEADERS, repository("mingw-w64"), [there + "/" + name for name in HEADER_FILES])
        new = begin(HEADER_FOLDER)
        for name in HEADER_FILES:
            shutil.copyfile(os.path.join(repository("mingw-w64"), there, name), os.path.join(new, name))
        put(HEADER_FOLDER, HEADERS[1])
    if not compiler_ready() and not made_from(LLVM_SOURCE, LLVM_SHA256):
        download(work, LLVM, LLVM_FILE, LLVM_SIZE, LLVM_SHA256)
        top, new = os.path.basename(LLVM)[:-len(".tar.xz")], begin(LLVM_SOURCE)
        work.command("/usr/bin/tar", "-xf", LLVM_FILE, "-C", new, "--strip-components", "1", "--exclude", "*/test", "--exclude", "*/unittests",
                     "--exclude", "*/docs", *("%s/%s" % (top, part) for part in LLVM_PARTS))
        put(LLVM_SOURCE, LLVM_SHA256)
        os.remove(LLVM_FILE)
    take(MULLION_SOURCE, [MULLION[1], MULLION_HEADERS[1]])
    take(HEADER_FOLDER, HEADERS[1])


def download(work, url, target, size, expected):
    """A file, which gets its name only when its checksum is right. A download that was stopped goes on where it was"""
    if os.path.exists(target):
        return
    part = target + UNFINISHED
    have = lambda: os.path.getsize(part) if os.path.exists(part) else 0
    if have() < size:
        work.command("/usr/bin/curl", "-q", "--fail", "--location", "--silent", "--show-error", "--connect-timeout", "30", "--speed-limit", "1000",
                     "--speed-time", "60", "--retry", "3", "--continue-at", "-", "--output", part, url, progress=lambda: have() / size,
                     fault="%s can't be downloaded. Is the Mac online?" % url)
    if checksum(part) != expected:
        os.remove(part)
        raise Fault("What came from %s isn't the file that was expected. It has been deleted." % url)
    os.rename(part, target)


def ninja_progress(log):
    """How far Ninja is, from the last [DONE/ALL] in its log. The log of the time before doesn't count"""
    begun = time.time()

    def progress():
        found = os.path.exists(log) and os.path.getmtime(log) > begun and re.findall(r"^\[(\d+)/(\d+)\]", "\n".join(last_lines(log, 40)), re.M)
        return int(found[-1][0]) / int(found[-1][1]) if found else None
    return progress


def python(work, script, *args, **options):
    """One of this project's own programs"""
    work.command(build.PYTHON, os.path.join(REPO, *script.split("/")), *args, **options)


def graphics_log(name):
    return os.path.join(S3, "log", name + ".log")


def compiler_ready():
    """Apple's support library is the last thing that t10_build.py llvm puts into the folder"""
    with contextlib.suppress(FileNotFoundError):
        with open(os.path.join(t10_build.LLVM, "include", "llvm", "Config", "llvm-config.h")) as f:
            return '"%s"' % LLVM_VERSION in f.read() and bool(glob.glob(os.path.join(
                glob.escape(t10_build.LLVM), "lib", "clang", "*", "lib", "darwin", "libclang_rt.osx.a")))
    return False


def build_compiler(work):
    python(work, "tools/graphics/t10_build.py", "check", fault=UNSAFE)
    shutil.rmtree(t10_build.LLVM, ignore_errors=True)
    python(work, "tools/graphics/t10_build.py", "llvm", "-j", JOBS, logs=[graphics_log("llvm-configure"), graphics_log("llvm-build")],
           progress=ninja_progress(graphics_log("llvm-build")))
    if read_note(LLVM_SOURCE):                  # got for this, and not needed any more
        os.remove(note(LLVM_SOURCE))
        shutil.rmtree(LLVM_SOURCE)
    shutil.rmtree(os.path.join(S3, "build", "llvm"))


UNSAFE = "The sandbox doesn't hold on this Mac: programs in it could reach the network or your files. So nothing is built."
MULLION_PATCHES, FRAMEWORK_PATCHES = os.path.join(REPO, "port", "mullion"), build.PATCHES


def newer(made, sources):
    """make's question: is everything that was made there, and newer than all it was made from?"""
    try:
        return min(map(os.path.getmtime, made)) > max(map(os.path.getmtime, sources))
    except FileNotFoundError:
        return False


def libraries():
    return [os.path.join(build.MULLION_BUILD, name) for name in build.MULLION_LIBRARIES]


def graphics_ready():
    return (source_ready(t10_build.MULLION, MULLION, MULLION_PATCHES) and t10_build.source_of(t10_build.BUILD) == t10_build.MULLION
            and newer(libraries(), [os.path.join(t10_build.MULLION, ".git", "logs", "HEAD")]))


def build_graphics(work):
    prepare_source(work, t10_build.MULLION, MULLION, MULLION_PATCHES, "tools/graphics/t10_build.py")
    if t10_build.source_of(t10_build.BUILD) not in (None, t10_build.MULLION):   # this project was in another folder before
        shutil.rmtree(t10_build.BUILD)
    python(work, "tools/graphics/t10_build.py", "check", fault=UNSAFE)
    python(work, "tools/graphics/t10_build.py", "mullion", "-j", JOBS, logs=[graphics_log("mullion-configure"), graphics_log("mullion-build")],
           progress=ninja_progress(graphics_log("mullion-build")))


def port_log(name):
    return os.path.join(build.LOG, name + ".log")


def translation_ready():
    return source_ready(build.FRAMEWORK, FRAMEWORK, FRAMEWORK_PATCHES) and build.translated()


def translate(work):
    prepare_source(work, build.FRAMEWORK, FRAMEWORK, FRAMEWORK_PATCHES, "port/build.py")
    python(work, "port/build.py", "setup")
    python(work, "port/build.py", "check", fault=UNSAFE)
    code = os.path.join(glob.escape(build.PORT), "gen", "code_*.c")
    before = len(glob.glob(code))               # the translator leaves files alone that stay the same: then there is nothing to count
    python(work, "port/build.py", "translate", logs=[port_log("translate")],
           progress=None if before else lambda: min(1, len(glob.glob(code)) / CODE_FILES))


PROGRAM = os.path.join(build.PORT, "build", "boot")


def compilation_ready():
    sources = [os.path.join(REPO, "port", name) for name in build.SOURCES] + [os.path.join(build.FRAMEWORK, ".git", "logs", "HEAD")]
    return translation_ready() and newer([PROGRAM], [build.TRANSLATED] + sources)


def compile_progress():
    """How many of the translated files that aren't compiled yet have been compiled since"""
    pairs = [(path, os.path.join(build.PORT, "build", os.path.relpath(path, build.PORT)[:-2] + ".o"))
             for folder in ("gen", "gen_physx3common_x64") for path in glob.glob(os.path.join(glob.escape(build.PORT), folder, "*.c"))]
    waiting = [(path, compiled) for path, compiled in pairs if not newer([compiled], [path])]
    return (lambda: sum(newer([compiled], [path]) for path, compiled in waiting) / len(waiting)) if waiting else None


def compile_port(work):
    python(work, "port/build.py", "setup")      # the game may be in another folder than the last time
    python(work, "port/build.py", "compile", "-j", JOBS, logs=[port_log("compile")], progress=compile_progress())


def app_ready():
    """The app holds copies of the port's program and libraries, and the path of port/play.py"""
    contents = os.path.join(app.APP, "Contents")
    parts = [PROGRAM, *libraries()] + [os.path.join(REPO, "port", name) for name in ("app.py", "app_start.c")]
    if not newer([os.path.join(contents, "Info.plist")], parts):
        return False
    with open(os.path.join(contents, "MacOS", app.INFO["CFBundleExecutable"]), "rb") as f:
        return os.path.join(REPO, "port", "play.py").encode() in f.read()


def existing_app():
    """The app, if there is one to play, also an older one"""
    return app.APP if os.path.isdir(app.APP) else None


def make_app(work):
    python(work, "port/app.py")


# always: also if it looks done, because the program behind it knows better what has changed, and is done at once if nothing has.
# The sizes and times (seconds): from nothing on an M5 with 10 cores (docs/recon/T5.18-create.md)
Step = collections.namedtuple("Step", "name about ready do always space_gb seconds", defaults=(False, 0, 1))
STEPS = [
    Step("Get the tools", "Python packages, CMake, Ninja and Meson, from PyPI", tools_ready, get_tools, space_gb=.3, seconds=15),
    Step("Get the sources", "Mullion, Recomp-Framework and LLVM, from GitHub", sources_ready, get_sources, always=True, space_gb=.6, seconds=45),
    Step("Build the compiler", "LLVM, which Mullion needs. About 8 minutes", compiler_ready, build_compiler, space_gb=2.5, seconds=480),
    Step("Build the graphics", "Mullion, which does Direct3D 12 with Metal", graphics_ready, build_graphics, always=True, space_gb=.5, seconds=38),
    Step("Translate the game", "Its Windows program into C. About a minute", translation_ready, translate, space_gb=1.3, seconds=77),
    Step("Compile it", "The C into a program for this Mac. About 4 minutes", compilation_ready, compile_port, always=True, space_gb=1.8, seconds=205),
    Step("Make the app", app.NAME, app_ready, make_app, space_gb=.3)]


# ---- doing them ----

def shorten(path):
    """~/Games instead of /Users/NAME/Games"""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def last_lines(path, count):
    """The end of a text file"""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 400 * count))
            return f.read().decode(errors="replace").splitlines()[-count:]
    except FileNotFoundError:
        return []


class Work:
    """What there is and what is being done, for the window or the terminal: `show` is called with `state` whenever that has changed"""
    def __init__(self, chosen=None, show=lambda state: None):
        folder, fault = find_game(chosen)
        if folder:
            os.environ["W3_ROOT"] = folder      # for build.py's part in what is ready
        self.game, self.show, self.stopping, self.begun = folder, show, False, None
        ready = [step.ready() for step in STEPS]
        needs = mac_needs(sum(step.space_gb for step, done in zip(STEPS, ready) if not done))
        self.times, self.finished = {step.name: step.seconds for step, done in zip(STEPS, ready) if not done}, 0    # for whole()
        self.state = {
            "game": {"folder": folder and shorten(folder), "path": folder, "version": "GOG, version " + VERSION if folder and not fault else None,
                     "fault": fault},
            "needs": [{"text": text, "help": help, "link": link} for text, help, link in needs],
            "steps": [{"name": step.name, "about": step.about, "state": "done" if done else "to do", "progress": None, "seconds": None}
                      for step, done in zip(STEPS, ready)],
            "running": False, "progress": None, "message": None, "result": None, "log": None, "lines": [],
            "app": existing_app()}

    def tell(self, **changes):
        self.state.update(changes)
        self.show(self.state)

    def make(self):
        """All steps that aren't done yet. Returns whether the port is ready"""
        game, needs = self.state["game"], self.state["needs"]
        if game["fault"] or not game["path"] or needs:
            text = game["fault"] or (needs[0]["text"] + " " + needs[0]["help"] if needs else "Choose the folder of the installed game.")
            self.tell(result="failed", message=text)
            return False
        self.tell(running=True, app=None)
        try:
            remember(self.game)
            os.makedirs(LOGS, exist_ok=True)
            with self.alone():
                for step, shown in zip(STEPS, self.state["steps"]):
                    self.do(step, shown)
                    self.finished += self.times.get(step.name, 0)
            end = {"result": "done", "message": "The port is ready.", "log": None, "lines": []}
        except Stopped:
            end = {"result": "stopped", "message": "Stopped. What is finished stays, and the next time it goes on from here."}
        except (Fault, OSError) as fault:
            end = {"result": "failed", "message": str(fault)}
        self.tell(running=False, progress=None, app=existing_app(), **end)
        return end["result"] == "done"

    def whole(self, within, since=0):
        """How much of everything is done, from 0 to 1, if `within` of the running step is. If nobody knows that (None), its time tells.
        Each step counts as much as the time it takes; those that were done before don't count. It never goes back"""
        takes = self.times.get(self.step["name"], 0)
        if within is None:
            within = min(since / max(takes, 1), .95)
        return max(self.state["progress"] or 0, (self.finished + takes * within) / max(sum(self.times.values()), 1))

    def do(self, step, shown):
        if step.ready() and not step.always:
            return shown.update(state="done")
        self.step, self.begun = shown, time.monotonic()
        self.log = os.path.join(LOGS, step.name.lower().replace(" ", "-") + ".log")
        open(self.log, "w").close()
        shown["state"] = "running"
        self.tell(log=self.log, message=None, progress=self.whole(0))
        try:
            step.do(self)
        except BaseException as fault:
            shown.update(state="to do" if isinstance(fault, Stopped) else "failed", progress=None, seconds=None)
            raise
        shown.update(state="done", progress=None, seconds=time.monotonic() - self.begun)

    @contextlib.contextmanager
    def alone(self):
        """Waits until nothing else of this project is being built or tested, and keeps it so"""
        with open(LOCK, "a") as f:
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if self.stopping:
                        raise Stopped
                    if not self.state["message"]:
                        self.tell(message="Waiting until another build or test of this project has ended.")
                    time.sleep(.25)
            yield

    def command(self, *args, logs=(), progress=None, fault=None):
        """Runs one program of a step. logs: files that it writes itself. progress: how much of it is done, from 0 to 1, or None"""
        if self.stopping:
            raise Stopped
        started, asked = time.time(), False
        with open(self.log, "ab") as out:
            out.write(("$ %s\n" % shlex.join(args)).encode())
            out.flush()
            # a session of its own, so that Control-C in the terminal reaches it only from here
            child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, cwd=REPO, start_new_session=True,
                                     env=environment(self.game))
            told = 0
            while child.poll() is None:
                if self.stopping and not asked:
                    asked = True
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGINT)
                if time.monotonic() - told > 1:
                    told = time.monotonic()
                    log = max([self.log] + [path for path in logs if os.path.exists(path) and os.path.getmtime(path) > started], key=os.path.getmtime)
                    self.step.update(seconds=told - self.begun, progress=progress() if progress else None)
                    self.tell(log=log, lines=last_lines(log, LINES), progress=self.whole(self.step["progress"], self.step["seconds"]))
                time.sleep(.1)
        if asked or self.stopping:
            raise Stopped
        if child.returncode:
            self.tell(log=self.log, lines=last_lines(self.log, LINES))
            raise Fault(self.why() or fault or "“%s” failed. The last lines of its log may say why." % self.step["name"])

    def why(self):
        """If the sandbox has stopped the program: why"""
        found = re.findall(r'"stopped_by_limit": "([\w ]+)"', "\n".join(last_lines(self.log, 60)))
        return found and {"free disk": "Stopped, because the disk is too full. Make some room on it, and continue.",
                          "disk used": "Stopped, because it wrote far more to the disk than it should.",
                          "memory": "Stopped, because the Mac is short of memory. Quit other programs, and continue.",
                          "time": "Stopped, because it took far longer than it should."}[found[-1]]


# ---- the terminal and the window ----

def duration(seconds):
    return "%d:%02d" % divmod(round(seconds), 60)


class Terminal:
    """Prints what is new in the state"""
    def __init__(self):
        self.seen, self.shown = {}, None

    def begin(self, state):
        game = state["game"]
        print("Game: %s" % (game["folder"] or "not found"))
        print("      %s" % (game["fault"] or game["version"] or "Say where it is: port/create.py check FOLDER"))
        for need in state["needs"]:
            print("Mac:  %s\n      %s" % (need["text"], need["help"]))
        for step in state["steps"]:
            self.seen[step["name"]] = step["state"]
            print("%-6s %-19s %s" % (step["state"], step["name"], step["about"]))

    def show(self, state):
        line = lambda text: print(text.ljust(60), flush=True)
        for step in state["steps"]:
            progress = " %3d %%" % (100 * step["progress"]) if step["progress"] is not None else ""
            time_taken = " %s" % duration(step["seconds"]) if step["seconds"] is not None else ""
            if step["state"] == "running" and sys.stdout.isatty():
                print("       %s ...%s%s     " % (step["name"], progress, time_taken), end="\r", flush=True)
            if step["state"] != self.seen[step["name"]]:
                self.seen[step["name"]] = step["state"]
                if step["state"] != "running" or not sys.stdout.isatty():
                    line("%-6s %s%s" % ("..." if step["state"] == "running" else step["state"], step["name"], time_taken))
        if state["message"] != self.shown:
            self.shown = state["message"]
            if self.shown:
                line(self.shown)
        if state["result"] == "failed" and state["lines"]:
            print("\n".join(["The end of %s:" % shorten(state["log"])] + state["lines"]))


LAUNCHER = "The White Wolf Launcher"
WINDOW = os.path.join(REPO, "work", LAUNCHER + ".app")
WINDOW_BEFORE = os.path.join(FOLDER, "Create The Witcher 3.app")    # as it was called at first, on 2026-12-27
WINDOW_SOURCES = [os.path.join(REPO, "port", name) for name in ("create_window.swift", "create_saves.swift")]
ICON_NAME = "launcher"
ICON = os.path.join(REPO, "port", ICON_NAME + ".icon")  # our own drawing of a wolf's head, for Xcode's Icon Composer


def compile_window(target, *more):
    """The window's program. For macOS 14 or newer, so that it can also tell that macOS is too old"""
    subprocess.run(["/usr/bin/xcrun", "--sdk", "macosx", "swiftc", "-O", "-target", "arm64-apple-macos14.0", "-module-cache-path",
                    os.path.join(FOLDER, "modules"), "-o", target, *WINDOW_SOURCES, *(more or ["-parse-as-library"])], check=True)


def compile_icon(target):
    """The icon, of glass and a plain one for older systems. Returns whether that worked: without an icon the window is still of use"""
    os.makedirs(target)
    output("/usr/bin/xcrun", "actool", ICON, "--compile", target, "--app-icon", ICON_NAME, "--platform", "macosx", "--minimum-deployment-target", "14.0",
           "--output-partial-info-plist", "/dev/null", env=environment())
    return os.path.exists(os.path.join(target, "Assets.car"))


def make_window():
    """The window's program, if there is none or its source has changed"""
    sources = WINDOW_SOURCES + sorted(path for path in glob.glob(os.path.join(glob.escape(ICON), "**"), recursive=True) if os.path.isfile(path))
    info = {"CFBundleName": LAUNCHER, "CFBundleExecutable": "launcher", "CFBundleIdentifier": "local.recomp.witcher3.launcher" + build.COPY,
            "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1", "LSMinimumSystemVersion": "14.0",
            "NSHighResolutionCapable": True, "CreateProgram": ["/usr/bin/python3", SELF], "CreateSources": [checksum(path) for path in sources],
            # what macOS adds when it asks the user whether the launcher may read there
            "NSDocumentsFolderUsageDescription": "Your saves of The Witcher 3 are copied from there. Nothing is changed there.",
            **{"NS%sFolderUsageDescription" % name: "Some saves have a picture and a note beside them. They are copied, too." for name in ("Desktop", "Downloads")}}
    if os.path.isdir(sandbox.XCODE):            # the command line tools alone can't make the icon
        info.update(CFBundleIconFile=ICON_NAME, CFBundleIconName=ICON_NAME)
    with contextlib.suppress(OSError, plistlib.InvalidFileException):
        with open(os.path.join(WINDOW, "Contents", "Info.plist"), "rb") as f:
            if plistlib.load(f) == info:
                return
    contents = os.path.join(begin(WINDOW), "Contents")
    os.makedirs(os.path.join(contents, "MacOS"))
    try:
        compile_window(os.path.join(contents, "MacOS", info["CFBundleExecutable"]))
    except subprocess.CalledProcessError:       # for example because nobody has agreed to Xcode's licence yet
        sys.exit("The window can't be made. What it says above may help. Without a window: port/create.py make")
    if "CFBundleIconName" in info and not compile_icon(os.path.join(contents, "Resources")):
        del info["CFBundleIconFile"], info["CFBundleIconName"]              # so it is tried again the next time
    with open(os.path.join(contents, "Info.plist"), "wb") as f:
        plistlib.dump(info, f)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", WINDOW + UNFINISHED], check=True, stderr=subprocess.DEVNULL)
    for old in WINDOW, WINDOW_BEFORE:
        shutil.rmtree(old, ignore_errors=True)
    os.rename(WINDOW + UNFINISHED, WINDOW)


def window():
    """Opens it. $W3_ROOT counts there, too"""
    make_window()
    chosen = ["--env", "W3_ROOT=" + os.environ["W3_ROOT"]] if os.environ.get("W3_ROOT") else []
    subprocess.run(["/usr/bin/open", *chosen, WINDOW], check=True)


def main(args):
    for_window = args[:1] == ["--json"]         # a state on each line. When standard input ends, the work stops
    command, *chosen = args[for_window:] or ["window"]
    if args == ["--json", "saves"]:             # only for the window, which has the sign-in
        import saves
        return saves.talk()
    if command not in ("window", "check", "make") or len(chosen) > (command != "window"):
        sys.exit(__doc__)
    if command == "window":
        print("Opening %s ..." % LAUNCHER, flush=True)
        window()
        return print("It is open. This one here isn't needed any more.")
    terminal = Terminal()

    def write(state):
        try:
            print(json.dumps(state), flush=True)
        except BrokenPipeError:                 # the window is gone
            work.stopping, sys.stdout = True, open(os.devnull, "w")

    work = Work(*chosen, show=write if for_window else terminal.show)
    if not for_window:
        terminal.begin(work.state)
    elif command == "check":
        write(work.state)
    if command == "check":
        return 0 if work.state["game"]["version"] and not work.state["needs"] else 1

    def stop(*_):
        work.stopping = True

    for kind in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(kind, stop)
    if for_window:                              # os.read: Python can't end while a thread is waiting in sys.stdin
        threading.Thread(target=lambda: stop(os.read(0, 1)), daemon=True).start()
    # the Mac stays awake until this has ended. No output, because the window waits for the end of ours
    subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    return 0 if work.make() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
