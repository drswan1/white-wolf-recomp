"""Mullion's store of converted shaders, and what a new version of its translator takes over from the old one's.

Mullion converts a shader when the game first asks for it, and keeps the result in shaders_400.vVERSION.db. VERSION is the
translator's: a newer one can't use what an older one made, and deletes the older store at its first start. The store also has a
list of the pipelines that the game has ever asked for: which shaders belong together, and what they draw to. With the list
Mullion makes them at the next start, beside the game; without it the game waits for each when it first needs it (up to 4 s while
loading, and pauses in the first minutes: docs/recon/T5.14-optimizations.md). Only the list is as good for the new version as for
the old one."""
import contextlib, hashlib, os, re, sqlite3, struct, sys, urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "graphics"))
import t10_build                                # noqa: E402


def version():
    """The translator's, of the Mullion that the port is built with"""
    with open(os.path.join(t10_build.MULLION, "src", "airconv", "airconv_public.h")) as f:
        return int(re.search(r"^#define AIRCONV_VERSION (\d+)$", f.read(), re.M)[1])


def key(magic, rest=b""):
    """How a row is called: the length of the digest, and Mullion's sha1(magic, rest) (src/d3d12/d3d12_pipeline_replay.cpp)"""
    return struct.pack("<Q", 20) + hashlib.sha1(magic + b"\0" + rest).digest()


def pipeline_list(rows):
    """(the list's rows, how many pipelines it names): the list itself, in parts, each pipeline's record, and the shaders as the
    game has them"""
    keep, pipelines, part = {key(b"SAMPLERS")}, [], 0
    while (name := key(b"REPLAYLS", struct.pack("<I", part))) in rows:
        keep.add(name)
        pipelines += [rows[name][i:i + 20] for i in range(0, len(rows[name]), 20)]
        part += 1
    keep.update(key(b"REPLAYPS", pipeline) for pipeline in pipelines)
    keep.update(k for k, value in rows.items() if k == key(b"REPLAYBL", hashlib.sha1(value).digest()))
    return {k: value for k, value in rows.items() if k in keep}, len(pipelines)


def copy_list(source, old, target, new):
    """Makes the store `target`, for version `new`, with nothing but the list of the store `source`, of version `old`, which is only
    read. Returns how many pipelines the list names"""
    with contextlib.closing(sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(source), uri=True)) as store:
        rows, pipelines = pipeline_list(dict(store.execute("SELECT key, value FROM cache_%d" % old)))
    with contextlib.closing(sqlite3.connect(target)) as store, store:
        store.execute("CREATE TABLE cache_%d (key BLOB PRIMARY KEY, value BLOB NOT NULL)" % new)
        store.executemany("INSERT INTO cache_%d VALUES (?, ?)" % new, rows.items())
    return pipelines


def take_over(folder, new):
    """Makes the store of version `new` with the list of the last older one's. Does nothing if version `new` has a store. Returns
    how many pipelines the list names. The game must not be waiting for this to work: without a list it starts all the same"""
    with contextlib.suppress(FileNotFoundError):
        stores = {int(m[2]): m for m in (re.fullmatch(r"(shaders_\d+)\.v(\d+)\.db", n) for n in os.listdir(folder)) if m}
        old = max((v for v in stores if v < new), default=None)
        if new in stores or old is None:
            return 0
        source, target = os.path.join(folder, stores[old][0]), os.path.join(folder, "%s.v%d.db" % (stores[old][1], new))
        making = os.path.join(folder, "making " + os.path.basename(target))
        try:
            pipelines = copy_list(source, old, making, new)
            os.replace(making, target)
            return pipelines
        except sqlite3.Error:
            pass
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(making)
    return 0
