"""Shared helpers for T0.4 content recon scripts (read-only access to the game install)."""
import os
import sys

DEFAULT_W3_ROOT = os.path.expanduser(
    "~/Library/Application Support/CrossOver/Bottles/GOG Galaxy/drive_c/Program Files/"
    "GOG Galaxy/Games/The Witcher 3 Wild Hunt GOTY")
BOTTLE_USER = os.path.expanduser(
    "~/Library/Application Support/CrossOver/Bottles/GOG Galaxy/drive_c/users/crossover")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORK = os.path.join(REPO, "work", "T0.4")
CHOSEN = os.path.join(REPO, "work", "game-folder.txt")   # written by port/create.py: the folder that the user chose there


def w3_root(argv=None):
    """Game root from argv[1], $W3_ROOT, the folder chosen in port/create.py, or the default bottle path."""
    if argv and len(argv) > 1 and not argv[1].startswith("-"):
        return argv[1]
    if os.environ.get("W3_ROOT"):
        return os.environ["W3_ROOT"]
    try:
        with open(CHOSEN, encoding="utf-8") as f:
            return f.read().rstrip("\n")
    except FileNotFoundError:
        return DEFAULT_W3_ROOT


def open_ro(path):
    """Open a game file strictly read-only (binary)."""
    return open(path, "rb", buffering=0)


def work_path(*parts):
    p = os.path.join(WORK, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def human(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)
