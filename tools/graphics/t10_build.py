#!/usr/bin/env python3
"""T0.10: build LLVM 23 and Mullion (Direct3D 12 on Metal) as native Mac libraries, in a sandbox and with limits.

  t10_build.py check                  prove that the sandbox blocks what it should
  t10_build.py setup [FOLDER]         work/S3/src/mullion, the DirectX headers and port/mullion/*.patch -> work/S3/mullion
  t10_build.py llvm [-j N]            work/S3/src/llvm    -> work/S3/toolchain  (clang 23 and the LLVM libraries)
  t10_build.py mullion [-j N]         work/S3/mullion     -> work/S3/build/mullion   (the source with our patches)
  t10_build.py test [NAME=VALUE ...]  build and run t10_d3d12.cpp: compute shaders and a triangle whose results are checked
  t10_build.py run NAME PROGRAM ...   run a program that was built here (its output goes to work/S3/log/NAME.log)

MULLION_VARIANT=NAME before any of these, and before port/build.py run, port/play.py or tools/bench/compare.py try: a second Mullion
in work/S3/mullion-NAME with libraries and stored shaders of its own. For trying something out: the usual one stays as it is.
Copy only the source for it, never work/S3/build/mullion: a copied build folder goes on building the source it came with.

Nothing is installed on the Mac: everything stays in work/S3. The sandbox: no network, no contact with other programs
or system services, no signals outside, writing only in work/S3's build folders. In the user's home folder it can read
only work/S3 and the Python installation. `run` allows the graphics services, which Metal needs, and nothing else more.
Sources: docs/research/T0.10-graphics-options.md. Logs and a summary of every step: work/S3/log/.
"""
import os, re, shutil, subprocess, sys

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(REPO, "tools", "common"))
import sandbox, t10_shaders                     # noqa: E402
from sandbox import APPLE, GPU_SERVICES, SDK, XCODE   # noqa: E402

S3 = os.path.join(REPO, "work", "S3")
VENV_PYTHON = os.path.join(S3, "venv", "bin", "python")
TOOLS = os.path.join(S3, "bin")              # xcrun stand-in, ninja
LLVM = os.path.join(S3, "toolchain")
VARIANT = "-" + os.environ["MULLION_VARIANT"] if os.environ.get("MULLION_VARIANT") else ""
MULLION, BUILD = os.path.join(S3, "mullion" + VARIANT), os.path.join(S3, "build", "mullion" + VARIANT)


def writable():
    return [os.path.join(S3, d) for d in ("build", "toolchain", "tmp", "log")]


def environment(extra=None):
    env = {"PATH": ":".join([TOOLS, LLVM + "/bin", APPLE + "/bin", "/usr/bin", "/bin"]), "LANG": "en_US.UTF-8",
           "HOME": "/var/empty", "TMPDIR": os.path.join(S3, "tmp"), "SDKROOT": SDK, "DEVELOPER_DIR": XCODE,
           "PYTHONDONTWRITEBYTECODE": "1"}
    env.update(extra or {})
    return env


def tool(name):
    """CMake or Ninja: from tools/graphics/requirements.txt, or Homebrew's"""
    for folder in (os.path.dirname(VENV_PYTHON), "/opt/homebrew/bin"):
        if os.path.exists(os.path.join(folder, name)):
            return os.path.realpath(os.path.join(folder, name))
    sys.exit("%s is missing. port/create.py gets it, or: work/S3/venv/bin/python -m pip install -r tools/graphics/requirements.txt" % name)


def prepare():
    for d in writable() + [TOOLS]:
        os.makedirs(d, exist_ok=True)
    # /usr/bin/xcrun asks system services where the Metal compiler is, which the sandbox forbids: ask now
    paths = {t: subprocess.run(["/usr/bin/xcrun", "-sdk", "macosx", "-f", t], capture_output=True, text=True,
                               check=True).stdout.strip() for t in ("metal", "metallib")}
    text = ("#!/bin/sh\n# stand-in for xcrun -sdk macosx TOOL ARGUMENTS (written by tools/graphics/t10_build.py)\n"
            "[ \"$1\" = -sdk ] && shift 2\ntool=$1; shift\ncase $tool in\n" +
            # the compiler would keep its module cache in the home folder, which the sandbox does not let it write
            "metal) exec '%s' -fmodules-cache-path=\"$TMPDIR/metal-modules\" \"$@\";;\n" % paths["metal"] +
            "metallib) exec '%s' \"$@\";;\n" % paths["metallib"] +
            "--version) echo 'xcrun stand-in';;\n*) echo \"xcrun stand-in: no $tool\" >&2; exit 1;;\nesac\n")
    # only if it changes: Ninja makes everything again that was made with an older one
    with open(os.path.join(TOOLS, "xcrun"), "a+") as f:
        f.seek(0)
        if f.read() != text:
            f.truncate(0)
            f.write(text)
    os.chmod(os.path.join(TOOLS, "xcrun"), 0o755)
    ninja = os.path.join(TOOLS, "ninja")
    if not os.path.exists(ninja):
        if os.path.islink(ninja):               # to a Ninja that is gone
            os.remove(ninja)
        os.symlink(tool("ninja"), ninja)


def run(name, args, env=None, gpu=False, minutes=150, cwd="/"):
    return sandbox.run(name, args, os.path.join(S3, "log"), writable(), [S3, sandbox.python_base(VENV_PYTHON)],
                       environment(env), GPU_SERVICES if gpu else (), cwd, {"minutes": minutes})


def check():
    return sandbox.check(os.path.join(S3, "log"), writable(), [S3, sandbox.python_base(VENV_PYTHON)],
                         os.path.join(S3, "src", "mullion", "README.md"), environment())


def build_llvm(jobs):
    source, build = os.path.join(S3, "src", "llvm", "llvm"), os.path.join(S3, "build", "llvm")
    options = {
        "CMAKE_BUILD_TYPE": "Release", "CMAKE_INSTALL_PREFIX": LLVM, "CMAKE_MAKE_PROGRAM": os.path.join(TOOLS, "ninja"),
        "CMAKE_C_COMPILER": APPLE + "/bin/clang", "CMAKE_CXX_COMPILER": APPLE + "/bin/clang++",
        "CMAKE_OSX_SYSROOT": SDK, "CMAKE_OSX_ARCHITECTURES": "arm64", "CMAKE_OSX_DEPLOYMENT_TARGET": "26.0",
        "CMAKE_IGNORE_PREFIX_PATH": "/opt/homebrew", "Python3_EXECUTABLE": VENV_PYTHON,
        "LLVM_HOST_TRIPLE": "arm64-apple-darwin", "LLVM_ENABLE_PROJECTS": "clang", "LLVM_TARGETS_TO_BUILD": "AArch64",
        "LLVM_ENABLE_ASSERTIONS": "On",   # as Mullion's own CI builds the libraries
        "LLVM_PARALLEL_LINK_JOBS": "2", "LLVM_VERSION_PRINTER_SHOW_HOST_TARGET_INFO": "Off",
    }
    options.update({k: "Off" for k in (
        "LLVM_ENABLE_ZSTD", "LLVM_ENABLE_LIBXML2", "LLVM_ENABLE_LIBEDIT", "LLVM_ENABLE_Z3_SOLVER", "LLVM_ENABLE_LIBPFM",
        "LLVM_INCLUDE_TESTS", "LLVM_INCLUDE_BENCHMARKS", "LLVM_INCLUDE_EXAMPLES", "LLVM_INCLUDE_DOCS",
        "CLANG_INCLUDE_TESTS", "CLANG_INCLUDE_DOCS", "CLANG_ENABLE_STATIC_ANALYZER")})
    code = run("llvm-configure", [tool("cmake"), "-G", "Ninja", "-S", source, "-B", build] +
               ["-D%s=%s" % kv for kv in options.items()], minutes=15)
    if code:
        return code
    # the library targets are the ones Mullion's CI names (.github/actions/setup/action.yml)
    code = run("llvm-build", [os.path.join(TOOLS, "ninja"), "-C", build, "-j", str(jobs), "llvm-config", "LLVMBitWriter",
                              "LLVMPasses", "LLVMIRReader", "LLVMBitReader", "install-llvm-headers", "install-clang",
                              "install-clang-resource-headers"])
    if code:
        return code
    os.makedirs(os.path.join(LLVM, "lib"), exist_ok=True)
    shutil.copy2(os.path.join(build, "bin", "llvm-config"), os.path.join(LLVM, "bin"))
    for f in sorted(os.listdir(os.path.join(build, "lib"))):
        if re.fullmatch(r"libLLVM\w*\.a", f):
            shutil.copy2(os.path.join(build, "lib", f), os.path.join(LLVM, "lib"))
    # clang looks for Apple's support library (checks of the macOS version at run time) in its own folder
    version = os.listdir(os.path.join(LLVM, "lib", "clang"))[0]
    darwin = os.path.join(LLVM, "lib", "clang", version, "lib", "darwin")
    os.makedirs(darwin, exist_ok=True)
    apple_clang = os.path.join(APPLE, "lib", "clang")
    for v in os.listdir(apple_clang):
        library = os.path.join(apple_clang, v, "lib", "darwin", "libclang_rt.osx.a")
        if os.path.isfile(library):
            shutil.copy2(library, darwin)
            break
    return run("llvm-config", [os.path.join(LLVM, "bin", "llvm-config"), "--link-static", "--libfiles", "bitwriter",
                               "passes", "irreader", "bitreader"], minutes=1)


def setup(target=MULLION):
    """Mullion's source with our patches: a git repository with a commit for each step, so that changes become patches."""
    if os.path.exists(target):
        print("%s is already there" % target)
        return 1
    new = target + " (not complete)"            # so that a setup that was stopped begins again
    shutil.rmtree(new, ignore_errors=True)
    git = ["git", "-C", new, "-c", "user.name=witcher3-recomp", "-c", "user.email=port@localhost"]

    def commit(message):
        subprocess.run(git + ["add", "-A", "."], check=True)
        subprocess.run(git + ["commit", "-qm", message], check=True)

    shutil.copytree(os.path.join(S3, "src", "mullion"), new, symlinks=True)
    subprocess.run(["git", "init", "-q", "-b", "port", new], check=True)
    commit("Mullion dcbc15ac (24 December 2026), as downloaded")
    # the Direct3D 12 part needs newer headers than the 2022 ones a native build names
    headers = os.path.join(S3, "src", "directx-headers-mingw-w64-14.0.0")
    for f in os.listdir(headers):
        if f.endswith(".h"):
            shutil.copy2(os.path.join(headers, f), os.path.join(new, "include", "native", "directx"))
    commit("DirectX headers of mingw-w64 14.0.0 (up to ID3D12Device10 and ID3D12GraphicsCommandList7)")
    folder = os.path.join(REPO, "port", "mullion")
    patches = [os.path.join(folder, f) for f in sorted(os.listdir(folder)) if f.endswith(".patch")]
    code = subprocess.run(git + ["am", "-q"] + patches).returncode
    if code == 0:
        os.rename(new, target)
    return code


def source_of(build):
    """The source that a build folder belongs to, or None if there is no build yet"""
    try:
        with open(os.path.join(build, "build.ninja")) as f:
            return re.search(r"--internal regenerate (\S+) \.", f.read())[1]
    except FileNotFoundError:
        return None


def build_mullion(jobs):
    if source_of(BUILD) not in (None, MULLION):
        print("%s is a copy: it would build %s and not %s. Delete it and call this again" % (BUILD, source_of(BUILD), MULLION))
        return 1
    env = {"CC": LLVM + "/bin/clang", "CXX": LLVM + "/bin/clang++", "NINJA": os.path.join(TOOLS, "ninja")}
    if not os.path.exists(os.path.join(BUILD, "build.ninja")):
        code = run("mullion-configure", [VENV_PYTHON, "-I", "-m", "mesonbuild.mesonmain", "setup", BUILD, MULLION,
                                         "--buildtype", "release", "-Dnative_llvm_path=" + LLVM,
                                         "-Dwine_builtin_dll=false"], env, minutes=10)
        if code:
            return code
    return run("mullion-build", [os.path.join(TOOLS, "ninja"), "-C", BUILD, "-j", str(jobs), "-k", "0"], env, minutes=60)


def test(*settings):
    """A native program that uses Direct3D 12 through the libraries built here."""
    out, shaders = os.path.join(S3, "build", "test"), os.path.join(S3, "build", "shaders")
    os.makedirs(out, exist_ok=True)
    t10_shaders.write(shaders)
    program = shutil.copy2(os.path.join(REPO, "tools", "graphics", "t10_d3d12.cpp"), out)   # the sandbox sees only S3
    folders = [os.path.join(BUILD, "src", d) for d in ("d3d12", "dxgi", "nativemetal")]
    libraries = [os.path.join(folders[0], "d3d12core.dylib"), os.path.join(folders[1], "dxgi.dylib")]
    code = run("test-compile", [LLVM + "/bin/clang++", "-std=c++20", "-O1", "-g", "-fdeclspec", "-DNOMINMAX",
                                "-DWIDL_EXPLICIT_AGGREGATE_RETURNS", "-I" + MULLION + "/include/native/windows",
                                "-I" + MULLION + "/include/native/directx", "-o", os.path.join(out, "t10_d3d12"), program] +
               libraries + ["-Wl,-rpath," + d for d in folders], minutes=2)
    return code or run("test-run", [os.path.join(out, "t10_d3d12"), shaders],
                       {"MULLION_LOG_PATH": os.path.join(S3, "log"), "MULLION_SHADER_CACHE": "0", **dict(s.split("=", 1) for s in settings)},
                       gpu=True, minutes=5)


if __name__ == "__main__":
    a = sys.argv[1:]
    n = int(a[a.index("-j") + 1]) if "-j" in a else 9
    if not a or a[0] not in ("check", "setup", "llvm", "mullion", "test", "run"):
        sys.exit(__doc__)
    prepare()
    if a[0] == "run":
        assert re.fullmatch(r"[\w-]+", a[1])
        sys.exit(run(a[1], a[2:], gpu=True, minutes=10))
    sys.exit({"check": check, "setup": lambda: setup(*a[1:]), "llvm": lambda: build_llvm(n), "mullion": lambda: build_mullion(n),
              "test": lambda: test(*a[1:])}[a[0]]())
