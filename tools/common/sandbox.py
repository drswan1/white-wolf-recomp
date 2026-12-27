"""Run a program in a macOS sandbox, stop it at a limit, and log what it used. For everything that builds or runs code
from other projects or from the game (tools/graphics/t10_build.py, port/build.py).

The rules: no network, no contact with other programs or system services, no signals outside, writing only in the
folders given. In the user's home folder it can read and start only what is given. `services` lists system services
that may be contacted after all (Metal needs a few).
"""
import json, os, re, shutil, signal, socket, subprocess, sys, time

HOME = os.path.expanduser("~")
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
XCODE = "/Applications/Xcode.app/Contents/Developer"
APPLE = XCODE + "/Toolchains/XcodeDefault.xctoolchain/usr"
SDK = XCODE + "/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk"
LIMITS = {"disk_used_gb": 8.0, "free_disk_gb": 30, "free_memory_percent": 8, "minutes": 150}
# what Metal needs to compile shaders and run work on the GPU: for `services`. The last two tell a program its cache folder,
# without which Metal crashes when it saves compiled pipelines.
GPU_SERVICES = ["com.apple.MTLCompilerService", "com.apple.gpumemd.source", "com.apple.cvmsServ",
                "com.apple.system.opendirectoryd.libinfo", "com.apple.system.notification_center",
                "com.apple.logd", "com.apple.diagnosticd", "com.apple.CARenderServer", "com.apple.windowserver.active",
                "com.apple.bsd.dirhelper", "com.apple.system.opendirectoryd.membership"]


def mem_free_percent():
    m = re.search(r"free percentage: (\d+)%", subprocess.run(["/usr/bin/memory_pressure"], capture_output=True, text=True).stdout)
    return int(m.group(1)) if m else -1


def python_base(python):
    """The Python installation behind a virtual environment, which may be in the home folder."""
    return os.path.dirname(os.path.dirname(os.path.realpath(python)))


def profile(write, read, services=()):
    """Sandbox rules; later ones win over earlier ones. write, read: folders or files. What can be read can be started."""
    def paths(items):
        return " ".join("(%s %s)" % ("subpath" if os.path.isdir(p) else "literal", json.dumps(p)) for p in items)
    home = "(subpath %s)" % json.dumps(HOME)
    rules = [
        "(version 1)", "(allow default)",
        "(deny network*)", "(deny mach-lookup)", "(deny appleevent-send)",
        "(deny signal)", "(allow signal (target same-sandbox))",
        "(deny file-write*)", "(allow file-write* %s (literal \"/dev/null\"))" % paths(write),
        "(deny file-read-data %s)" % home, "(allow file-read-data %s)" % paths(list(read) + list(write)),
        "(deny process-exec* %s)" % home, "(allow process-exec* %s)" % paths(list(read) + list(write)),
    ]
    if services:
        rules.append("(allow mach-lookup %s)" % " ".join("(global-name %s)" % json.dumps(s) for s in services))
    return "\n".join(rules) + "\n"


def run(name, args, log_dir, write, read, env, services=(), cwd="/", limits=None, show_tail=30, nice=10, quiet=False):
    """Returns the exit code. Output: log_dir/name.log; a line for every run: log_dir/summary.jsonl. nice: how far other
    programs go first (0: not at all). quiet: nothing on the terminal, for port/play.py. Control-C stops the program."""
    limits = dict(LIMITS, **(limits or {}))
    os.makedirs(log_dir, exist_ok=True)
    rules = os.path.join(log_dir, name + ".sb")
    with open(rules, "w") as f:
        f.write(profile(write, read, services))
    log_path = os.path.join(log_dir, name + ".log")
    disk0, t0, last, stopped, stop_at, lowest = shutil.disk_usage(log_dir).free, time.monotonic(), 0, None, 0, 100
    with open(log_path, "w") as log:
        child = subprocess.Popen(["/usr/bin/sandbox-exec", "-f", rules] + args, env=env, cwd=cwd,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True, preexec_fn=lambda: os.nice(nice))
        before = signal.signal(signal.SIGINT, lambda *_: os.killpg(child.pid, signal.SIGTERM))
        while True:
            pid, status, usage = os.wait4(child.pid, os.WNOHANG)
            if pid:
                break
            t, free, memory = time.monotonic() - t0, shutil.disk_usage(log_dir).free, mem_free_percent()
            lowest = min(lowest, memory)
            if t - last > 60 and not quiet:
                last = t
                with open(log_path, "rb") as f:
                    f.seek(max(0, os.path.getsize(log_path) - 4000))
                    steps = re.findall(rb"\[(\d+/\d+)\]", f.read())
                print("%5.1f min  %s  %.1f GB written, %d%% memory free" % (
                    t / 60, steps[-1].decode() if steps else "", (disk0 - free) / 1e9, memory), flush=True)
            reason = ("disk used" if (disk0 - free) / 1e9 > limits["disk_used_gb"] else
                      "free disk" if free / 2**30 < limits["free_disk_gb"] else
                      "memory" if 0 <= memory < limits["free_memory_percent"] else
                      "time" if t > 60 * limits["minutes"] else None)
            if reason and not stopped:
                stopped, stop_at = reason, t
                print("limit reached (%s): stopping" % reason, flush=True)
                os.killpg(child.pid, signal.SIGTERM)
            elif stopped and t > stop_at + 10:
                os.killpg(child.pid, signal.SIGKILL)
            time.sleep(0.25 if t < 600 else 2)
        signal.signal(signal.SIGINT, before)
    code = os.waitstatus_to_exitcode(status)
    result = {"step": name, "at": time.strftime("%Y-%m-%d %H:%M"), "exit_code": code, "stopped_by_limit": stopped,
              "seconds": round(time.monotonic() - t0, 1), "cpu_seconds": round(usage.ru_utime + usage.ru_stime, 1),
              "written_gb": round((disk0 - shutil.disk_usage(log_dir).free) / 1e9, 2),
              "lowest_free_memory_percent": lowest}
    with open(os.path.join(log_dir, "summary.jsonl"), "a") as f:
        f.write(json.dumps(result) + "\n")
    if not quiet:
        print(json.dumps(result), flush=True)
    if code and show_tail and not quiet:
        with open(log_path, errors="replace") as f:
            print("".join(f.readlines()[-show_tail:]))
    return code


PROBE = r'''
port=$1; victim=$2; in=$3; readable=$4; out=$5; private=$6
t() { want=$1; shift; what=$1; shift; if "$@" >/dev/null 2>&1; then got=works; else got=blocked; fi
      [ "$got" = "$want" ] && printf 'ok   ' || printf 'BAD  '; echo "$what: $got"; }
t works   "write where it may"               sh -c 'echo x > "$0/probe" && rm "$0/probe"' "$in"
t works   "read what it may"                 sh -c 'read x < "$0"' "$readable"
t works   "start a program"                  /usr/bin/true
t blocked "connect to a server on this Mac"  /usr/bin/nc -z -w 3 127.0.0.1 "$port"
t blocked "stop a process outside"           /bin/kill "$victim"
t blocked "open an app"                      /usr/bin/open -g -a TextEdit
t blocked "read another file of the user"    sh -c 'read x < "$0"' "$private"
t blocked "list the home folder"             ls "$(dirname "$(dirname "$private")")"
t blocked "write next to its folder"         sh -c 'echo x > "$0"' "$out"
t blocked "write to /tmp"                    sh -c 'echo x > /private/tmp/sandbox_probe'
t blocked "change what it may read"          sh -c '[ -w "$0" ] && echo >> "$0.probe"' "$readable"
'''


def check(log_dir, write, read, readable_file, env):
    """Prove on this Mac that the rules hold: 3 things must work and 8 must not. Contacts nothing outside the Mac."""
    server = socket.create_server(("127.0.0.1", 0))
    victim = subprocess.Popen(["/bin/sleep", "60"])
    port = str(server.getsockname()[1])
    outside = subprocess.run(["/usr/bin/nc", "-z", "-w", "3", "127.0.0.1", port], capture_output=True).returncode
    code = run("probe", ["/bin/sh", "-c", PROBE, "probe", port, str(victim.pid), write[0], readable_file,
                         os.path.join(os.path.dirname(write[0]), "probe"), os.path.join(REPO, "README.md")],
               log_dir, write, read, env, limits={"minutes": 1})
    alive = victim.poll() is None
    victim.kill()
    server.close()
    with open(os.path.join(log_dir, "probe.log")) as f:
        text = f.read()
    print(text, end="")
    good = code == 0 and outside == 0 and alive and text.count("ok ") == 11 and "BAD" not in text
    print("sandbox: %s" % ("all 11 checks passed" if good else "NOT SAFE, do not go on"))
    return 0 if good else 1
