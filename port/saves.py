#!/usr/bin/python3
"""The port's saves: GOG's cloud, and saves from elsewhere. For The White Wolf Launcher, which starts it as `create.py --json saves`.

What to do comes as one line of JSON on standard input, for example {"do": "sync", "token": {...}}. For each change one line of JSON goes out
(`Work.state`). When standard input ends, the work stops. What it can do:
  sign in   makes a token of the code that GOG's page gives after signing in. The launcher keeps it in the Mac's keychain
  look      what is new here and in the cloud. Changes nothing
  sync      gives each side the saves that it lacks. keep: "here" or "there", for those that have changed on both sides. trash: the names of old
            automatic saves that go from the cloud to the Mac's Trash first
  sign out  forgets what was the same the last time
  import    copies saves from files or folders, for example from Steam

GOG has no published way into its cloud. This one is known from two open programs, Heroic (gogdl) and Lutris, and from GOG's own answers
(docs/research/T5.20-cloud-saves.md). The rules here are stricter than theirs, because nothing is worth more than a save:
- Only saves, with their pictures and notes. GOG also keeps the game's settings there; they aren't touched.
- Nothing is deleted by itself. What was deleted on one side stays on the other, and doesn't come back. The game replaces its automatic saves
  all the time, so the 200 MB are full some day. The launcher has a button for that: then the old ones go to the Trash (`Work.clear`).
- Nothing is replaced without a copy in work/play/cloud/kept.
- Only whole saves count: each one says how long it is.
No token, name or number of the account comes into a message or a file."""
import contextlib, datetime, fcntl, glob, gzip, hashlib, http.client, json, os, re, shutil, struct, subprocess, sys, threading, time, traceback
import unicodedata, urllib.error, urllib.parse, urllib.request, zlib

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import app                                      # noqa: E402
import build                                    # noqa: E402
import play                                     # noqa: E402

FOLDER = os.path.join(play.FOLDER, "cloud")     # what was the same the last time, the copies, and a log
LOG = "log.txt"
AUTH, CONTENT, CONFIG, CLOUD = ("https://%s.gog.com" % name for name in ("auth", "content-system", "remote-config", "cloudstorage"))
# what GOG's own program for Windows signs in with. GOG has nothing else for other programs, and the open ones use it, too
CLIENT, SECRET = "46899977096215655", "9d85c43b1482497dbbce61f6e4aa173a433796eeae2ca8c5f6129f2dc4de46d9"
SIGNED_IN = "https://embed.gog.com/on_login_success?origin=client"          # GOG's page leads there, with the code behind it
AGENT = "GOGGalaxyCommunicationService/2.0.13.27 (Windows_32bit) dont_sync_marker/true installation_source/gog"     # the cloud wants this one
DELETED = "aadd86936a80ee8a369579c3926f1b3c"    # the checksum of what GOG's own program leaves in place of a file that it has deleted
GAME = "1495134320"                             # GOG's number of the Game of the Year Edition
DAY, TIMEOUT, PAUSE = 86400, 20, .5             # seconds

ENDINGS = ("png", "json", "sav")                # of the files that belong to a save. In this order: the save itself comes last
FILE = re.compile(r'([^\x00-\x1f/\\:*?"<>|.][^\x00-\x1f/\\:*?"<>|]*)\.(sav|png|json)', re.I)
NAME = re.compile(r"(AutoSave|CheckPoint|ManualSave|QuickSave)_[0-9a-f]+_([0-9a-f]+)_([0-9a-f]+)", re.I)      # with its date and time
KINDS = {"autosave": "Automatic save", "checkpoint": "Checkpoint", "manualsave": "Manual save", "quicksave": "Quick save"}
AUTOMATIC = "autosave", "checkpoint"            # the game makes these by itself, and deletes the oldest of a kind for each new one
OLD = "Old saves of The Witcher 3 from GOG’s cloud, %Y-%m-%d %H.%M.%S"      # what they are called in the Trash


class Fault(Exception):
    """What the user can read"""


class SignedOut(Fault):
    pass


class Unreachable(Exception):
    """With the kind of fault, for the log"""


class Stopped(Exception):
    pass


STRANGE = "GOG’s answer has changed, and this launcher doesn’t understand it."


# ---- a save ----

def is_whole(data):
    """Whether this is a save of The Witcher 3 with everything in it: its table has the size of each piece"""
    if data[:8] != b"SNFHFZLC" or len(data) < 28:
        return False
    count, start = struct.unpack_from("<II", data, 8)
    return 16 + 12 * count <= start <= len(data) and start + sum(struct.unpack_from("<I", data, 16 + 12 * i)[0] for i in range(count)) == len(data)


def is_json(data):
    try:
        return bool(json.loads(data.decode("utf-8-sig")))
    except ValueError:
        return False


GOOD = {"sav": is_whole, "png": lambda data: data[:8] == b"\x89PNG\r\n\x1a\n", "json": is_json}


def kind(name):
    found = NAME.search(name)
    return found and found[1].lower()


def saved_at(name):
    """The time that the game has put into a save's name, or None"""
    found = NAME.search(name)
    if not found:
        return None
    date, clock = int(found[2], 16), int(found[3], 16)
    try:
        return datetime.datetime(date >> 20, (date >> 15 & 31) + 1, (date >> 10 & 31) + 1, clock >> 22, clock >> 16 & 63, clock >> 10 & 63)
    except ValueError:
        return None


def day(at):
    return "%d %s" % (at.day, at.strftime("%B %Y"))


def label(name):
    """For the user: "Automatic save of 28 October 2026, 20:34"""
    at = saved_at(name)
    return "%s of %s, %s" % (KINDS[kind(name)], day(at), at.strftime("%H:%M")) if at else name


def usual(name):
    """With each letter in one piece, as Windows writes them. A Mac may store ä as a and two dots"""
    return unicodedata.normalize("NFC", name)


def group(names):
    """{save: {ending: name}} of the saves among these files. A save is called as its files, without the ending and in small letters"""
    found = {}
    for name in names:
        match = FILE.fullmatch(name)
        if match:
            found.setdefault(usual(match[1]).lower(), {})[match[2].lower()] = name
    return {save: files for save, files in found.items() if "sav" in files}


def read(path):
    with open(path, "rb") as f:
        return f.read()


def write(path, data, modified=None):
    """All of it or nothing"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    unfinished = os.path.join(os.path.dirname(path), ".%s.part" % os.path.basename(path))
    try:
        with open(unfinished, "wb") as f:
            f.write(data)
            os.fsync(f.fileno())
        if modified:
            os.utime(unfinished, (modified, modified))
        os.replace(unfinished, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(unfinished)
        raise


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def count(number, what="save"):
    return "%d %s%s" % (number, what, "" if number == 1 else "s")


def megabytes(size):
    """As GOG counts them: it gives this game 200"""
    return max(round(size / 2**20), int(size > 0))


# ---- GOG's servers ----

class Straight(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None                             # request() does it


OPENER = urllib.request.build_opener(Straight)


def request(method, url, headers={}, body=None):
    """(status, headers, body) of the answer"""
    headers = dict({"User-Agent": "WhiteWolfLauncher/1.0"}, **headers)
    for _ in range(5):
        if not url.startswith("https://"):
            raise Fault(STRANGE)
        try:
            try:
                answer = OPENER.open(urllib.request.Request(url, body, headers, method=method), timeout=TIMEOUT)
            except urllib.error.HTTPError as refused:       # an answer all the same
                answer = refused
            with answer:
                status, answered, data = answer.code, answer.headers, answer.read()
        except (OSError, http.client.HTTPException) as fault:
            reason = getattr(fault, "reason", None)         # without its text, which may have the address in it, and there the token
            raise Unreachable(type(reason if isinstance(reason, Exception) else fault).__name__) from None
        new = urllib.parse.urljoin(url, answered.get("Location") or "")
        if method != "GET" or status not in (301, 302, 303, 307, 308) or not new.startswith("https://"):
            return status, answered, data
        if urllib.parse.urlsplit(new).netloc != urllib.parse.urlsplit(url).netloc:
            headers.pop("Authorization", None)              # it is only for the server that was asked
        url = new
    raise Unreachable("Redirects")


def understand(body):
    try:
        return json.loads(body)
    except ValueError:
        raise Fault(STRANGE) from None


def get_json(url):
    status, _, body = request("GET", url)
    if status != 200:
        raise Fault("GOG answers with fault %d. Try it again later." % status)
    return understand(body)


def get_token(client=CLIENT, secret=SECRET, **more):
    status, _, body = request("GET", AUTH + "/token?" + urllib.parse.urlencode(dict(client_id=client, client_secret=secret, **more)))
    if status in (400, 401):
        raise SignedOut("GOG has ended the sign-in. Please sign in again.")
    if status != 200:
        raise Fault("GOG answers with fault %d. Try it again later." % status)
    answer = understand(body)
    if not all(isinstance(answer.get(name), str) for name in ("access_token", "refresh_token", "user_id")):
        raise Fault(STRANGE)
    return answer


def moment(told):
    """Seconds since 1970 of a time as GOG writes it, or None. Python 3.9 doesn't read a Z, nor every number of digits after the point"""
    found = re.fullmatch(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:\.\d+)?(?:Z|([+-]\d\d:\d\d))?", told or "")
    try:
        return datetime.datetime.fromisoformat("%sT%s%s" % (found[1], found[2], found[3] or "+00:00")).timestamp() if found else None
    except ValueError:
        return None


def game_number():
    """GOG's number of the game that is installed. Each edition has a cloud of its own"""
    for path in sorted(glob.glob(os.path.join(glob.escape(build.w3_root()), "goggame-*.info"))):
        with contextlib.suppress(OSError, ValueError), open(path, encoding="utf-8-sig") as f:
            number = str(json.load(f).get("rootGameId"))
            if number.isdigit():
                return number
    return GAME


class Cloud:
    """The saves of this game in GOG's cloud, for one account"""
    def __init__(self, token, work):
        self.work, builds = work, get_json("%s/products/%s/os/windows/builds?generation=2" % (CONTENT, game_number()))
        try:
            status, _, body = request("GET", builds["items"][0]["link"])
            game = json.loads(zlib.decompress(body, 47) if status == 200 else b"")
            config = get_json("%s/components/galaxy_client/clients/%s?component_version=2.0.45" % (CONFIG, game["clientId"]))["content"]
            storage, self.quota = config["Windows"]["cloudStorage"], config["cloudStorage"]["quota"]
            places = {place["name"]: place["location"].replace("\\", "/").rstrip("/") for place in storage["locations"]}
            secret = game["clientSecret"]
        except (LookupError, TypeError, ValueError, AttributeError, zlib.error):
            raise Fault(STRANGE) from None
        if not storage["enabled"]:
            raise Fault("GOG has switched off cloud saves for this game.")
        place = [name for name, location in places.items() if location.endswith("/The Witcher 3")]
        if not place:
            raise Fault("GOG keeps this game’s saves in another place now. This launcher doesn’t know it.")
        session = get_token(game["clientId"], secret, grant_type="refresh_token", refresh_token=token["refresh_token"], without_new_session="1")
        self.address = "%s/v1/%s/%s" % (CLOUD, session["user_id"], game["clientId"])
        self.place, self.access = place[0] + "/gamesaves/", session["access_token"]
        self.list()

    def call(self, method, name="", body=None, **headers):
        """The answer's headers and body. One fault of the network or the server is forgiven"""
        self.work.go_on()
        url = self.address + (urllib.parse.quote("/" + self.place + name) if name else "")
        headers = dict({"Authorization": "Bearer " + self.access, "User-Agent": AGENT, "X-Object-Meta-User-Agent": AGENT},
                       **{name.replace("_", "-"): value for name, value in headers.items()})
        for left in 1, 0:
            try:
                status, answered, data = request(method, url, headers, body)
            except Unreachable:
                if not left:
                    raise
                status = 0
            if status in (200, 201, 202, 204):
                return answered, data
            if status == 404 and (not name or method == "DELETE"):      # nothing has ever been stored, or somebody else has deleted it
                return {}, b"[]"
            if status == 401:
                raise SignedOut("GOG has ended the sign-in. Please sign in again.")
            if left and (not status or status >= 500):
                time.sleep(PAUSE)
            else:
                raise Fault("GOG’s cloud answers with fault %d. Try it again later." % status)

    def list(self):
        """What is there now"""
        listed = understand(self.call("GET", Accept="application/json")[1] or b"[]")
        if not isinstance(listed, list) or not all(isinstance(file, dict) and isinstance(file.get("name"), str) for file in listed):
            raise Fault(STRANGE)
        self.used = sum(file.get("bytes") or 0 for file in listed)
        self.files = {file["name"][len(self.place):]: file for file in listed if file["name"].startswith(self.place)}
        if not all(isinstance(self.files[name].get("hash"), str) for names in group(self.files).values() for name in names.values()):
            raise Fault(STRANGE)                # without it nobody can tell what has changed
        self.names = group(name for name, file in self.files.items() if file.get("hash") != DELETED)
        self.saves = {save: self.files[names["sav"]]["hash"] for save, names in self.names.items()}
        self.deleted = set(group(self.files)) - set(self.saves)
        folders = sorted({os.path.dirname(file["name"]) for file in listed})
        self.work.log("at GOG: %s in %s; %s; %d of %d bytes" % (count(len(listed), "file"), ", ".join(folders) or "no folder", count(len(self.saves)),
                                                                self.used, self.quota))

    def get(self, name):
        """The file and when it was changed, or if GOG doesn't say that, when the game has saved it"""
        headers, data = self.call("GET", name)
        if data[:2] == b"\x1f\x8b":
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError, zlib.error):
                data = b""                      # no good file is like this
        at = saved_at(name)
        return data, moment(headers.get("X-Object-Meta-LocalLastModified")) or (time.mktime(at.timetuple()) if at else None)

    def size(self, name):
        return self.files.get(name, {}).get("bytes") or 0

    def put(self, name, packed, modified):
        when = datetime.datetime.fromtimestamp(modified, datetime.timezone.utc).isoformat(timespec="seconds")
        self.call("PUT", name, packed, Etag=hashlib.md5(packed).hexdigest(), Content_Encoding="gzip", Content_Type="application/octet-stream",
                  X_Object_Meta_LocalLastModified=when)
        self.used += len(packed) - self.size(name)

    def delete(self, name):
        self.call("DELETE", name)


# ---- here ----

def own_folder():
    return os.path.join(play.DATA, play.DOCUMENTS, "gamesaves")


def prepare():
    """Before the port has run for the first time: it begins with copies of the original's settings and saves (port/play.py)"""
    try:
        play.prepare(play.DATA, play.ORIGINAL)
    except PermissionError as fault:
        raise Fault("macOS doesn’t allow reading %s, where the original’s saves are. Allow it in System Settings, Privacy & Security, "
                    "Files and Folders." % fault.filename) from None
    os.makedirs(own_folder(), exist_ok=True)


def is_playing():
    """Whether the game is running: it may be writing a save at this moment"""
    listed = subprocess.run(["/bin/ps", "-axo", "comm="], capture_output=True, text=True, errors="replace").stdout.splitlines()
    ours = os.path.join(build.PORT, "build", "boot"), "/%s.app/Contents/MacOS/boot" % app.NAME      # the app may have been moved
    return any(program.endswith(ours) for program in listed)


@contextlib.contextmanager
def alone():
    os.makedirs(FOLDER, exist_ok=True)
    with open(os.path.join(FOLDER, "lock"), "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Fault("The saves are being compared already.") from None
        yield


def trash(path):
    """Into the Mac's Trash, from where the user can take it back"""
    done = subprocess.run(["/usr/bin/trash", "--stopOnError", path], capture_output=True, text=True, errors="replace")
    if done.returncode or os.path.exists(path):
        raise Fault("The Mac’s Trash hasn’t taken the old saves, so they are still at GOG. %s" % done.stderr.strip())


class Memory:
    """What was the same here and there the last time, for one account: {save: {"here": checksum, "there": GOG's checksum}}. From this it is
    clear on which side something has changed since, or was deleted"""
    def __init__(self, token):
        self.path = os.path.join(FOLDER, checksum(("GOG " + token["user_id"]).encode())[:16] + ".json")
        self.known, self.synced = {}, None
        with contextlib.suppress(FileNotFoundError, ValueError, LookupError, TypeError):      # damaged: as the first time
            told = json.loads(read(self.path))
            self.known, self.synced = {save: {"here": files["here"], "there": files["there"]} for save, files in told["saves"].items()}, told["synced"]

    def write(self):
        write(self.path, json.dumps({"saves": self.known, "synced": self.synced}, indent=1).encode())


class Work:
    """One thing to do for the window: `show` is called with `state` whenever that has changed"""
    def __init__(self, show):
        self.show, self.stopping = show, False
        self.kept = os.path.join(FOLDER, "kept", time.strftime("%Y-%m-%d %H.%M.%S"))
        self.state = {"running": True, "progress": None, "message": None, "result": None, "token": None, "new": None, "ask": [],
                      "full": False, "attention": False, "synced": None, "old": None, "room": None}

    def tell(self, **changes):
        self.state.update(changes)
        self.show(self.state)

    def go_on(self):
        if self.stopping:
            raise Stopped

    def run(self, asked):
        do = {"sign in": self.sign_in, "look": self.look, "sync": self.sync, "sign out": self.sign_out, "import": self.bring}[asked["do"]]
        self.tell(message={"sign in": "Signing in…", "sign out": "Signing out…", "import": "Copying…"}.get(asked["do"], "Asking GOG…"))
        try:
            end = do(asked)
            self.log("%s: %s" % (asked["do"], end["message"]))
        except Exception as fault:              # whatever it is, the window has to hear of it
            end = self.fail(fault)
            line = [frame.lineno for frame in traceback.extract_tb(fault.__traceback__) if os.path.basename(frame.filename) == "saves.py"][-1]
            self.log("%s: %s (%ssaves.py, line %d)" % (asked["do"], end["message"], "%s, " % fault if isinstance(fault, Unreachable) else "", line))
        self.tell(running=False, progress=None, **end)

    def fail(self, fault):
        if isinstance(fault, Stopped):
            return {"result": "stopped", "message": "Stopped. What is done stays, and the next time it goes on from here."}
        if isinstance(fault, Unreachable):
            return {"result": "failed", "message": "GOG can’t be reached. Is the Mac online?"}
        if isinstance(fault, Fault):
            return {"result": "signed out" if isinstance(fault, SignedOut) else "failed", "message": str(fault)}
        if isinstance(fault, PermissionError) and ".Trash" in str(fault.filename).split(os.sep):       # but for what this launcher has put there
            return {"result": "failed", "message": "macOS doesn’t let this launcher read that in the Trash. Take it out first, for example onto the desktop."}
        if isinstance(fault, OSError):
            return {"result": "failed", "message": "%s%s" % (fault.strerror, ": " + str(fault.filename) if fault.filename else "")}
        # its text may have a token in it
        return {"result": "failed", "message": "Something is wrong with this launcher (%s). Where: %s" % (type(fault).__name__, os.path.join(FOLDER, LOG))}

    def log(self, text):
        os.makedirs(FOLDER, exist_ok=True)
        with open(os.path.join(FOLDER, LOG), "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))

    def keep(self, side, name, data, modified=None):
        write(os.path.join(self.kept, side, name), data, modified)

    # ---- GOG ----

    def sign_in(self, asked):
        try:
            answer = get_token(grant_type="authorization_code", code=asked["code"], redirect_uri=SIGNED_IN)
        except SignedOut:
            raise SignedOut("GOG hasn’t accepted the sign-in. Please try it once more.") from None
        self.remember(answer)
        return {"result": "done", "message": "Signed in."}

    def sign_out(self, asked):
        with alone(), contextlib.suppress(FileNotFoundError):
            os.remove(Memory(asked["token"]).path)
        return {"result": "done", "message": "Signed out."}

    def remember(self, answer):
        """The window puts it into the keychain, at once: the one before may not count any more"""
        token = {"refresh_token": answer["refresh_token"], "user_id": answer["user_id"], "renewed": time.time()}
        self.tell(token=token)
        return token

    def open(self, asked):
        """Reads what there is on both sides"""
        token = asked["token"]
        self.memory = Memory(token)
        self.tell(synced=self.memory.synced)
        if abs(time.time() - token["renewed"]) > DAY:
            token = self.remember(get_token(grant_type="refresh_token", refresh_token=token["refresh_token"]))
        self.cloud = Cloud(token, self)
        self.read_folder()

    def read_folder(self):
        """here: {save: checksum}, files: {save: {ending: path}}, damaged: the saves that aren't whole"""
        folder = own_folder()
        names = group(file.name for file in os.scandir(folder) if file.is_file()) if os.path.isdir(folder) else {}
        self.files = {save: {ending: os.path.join(folder, name) for ending, name in found.items()} for save, found in names.items()}
        self.here, self.damaged = {}, set()
        for save, found in self.files.items():
            data = read(found["sav"])
            if is_whole(data):
                self.here[save] = checksum(data)
            else:
                self.is_damaged(save, "here")

    def is_damaged(self, save, where):
        self.log("damaged %s: %s" % (where, save))
        self.damaged.add(save)

    def plan(self):
        """{what to do: [save]}, the newest first. compare: new or changed on both sides, but it may be the same. leave: deleted on one side"""
        todo = {"send": [], "fetch": [], "compare": [], "leave": []}
        age = lambda save: (saved_at(save) or datetime.datetime.min, save)
        for save in sorted(set(self.here) | set(self.cloud.saves) - self.damaged, key=age, reverse=True):
            here, there, before = self.here.get(save), self.cloud.saves.get(save), self.memory.known.get(save)
            new_here, new_there = here != (before or {}).get("here"), there != (before or {}).get("there")
            if here and there:
                what = "compare" if new_here and new_there else "send" if new_here else "fetch" if new_there else None
            elif here:
                what = "send" if new_here and (before or save not in self.cloud.deleted) else "leave"
            else:
                what = "fetch" if new_there else "leave"
            if what:
                todo[what].append(save)
        return todo

    def look(self, asked):
        self.open(asked)
        todo, there = self.plan(), len(self.cloud.saves)
        send, fetch = len(todo["send"]), len(todo["fetch"])
        text = "GOG has %s, %s of them new for this Mac." % (count(there), fetch or "none") if there else "GOG has no saves of this game yet."
        if not os.path.isdir(own_folder()):
            text += " The port has none yet."
        else:
            text += " %s from here %s new for GOG." % (count(send), "is" if send == 1 else "are") if send else " Nothing from here is new for GOG."
        return dict(self.space(), result="done", message=text, new={"here": send, "there": fetch})

    def sync(self, asked):
        if is_playing():
            raise Fault("The game is running. The saves are compared when it has ended.")
        prepare()
        with alone():
            self.open(asked)
            if not os.path.exists(self.memory.path) and self.files:
                shutil.copytree(own_folder(), self.kept + " before the first time", dirs_exist_ok=True)
                self.memory.write()
            cleared, stayed = self.clear(asked.get("trash") or [])      # first of all, because it makes room
            todo, ask = self.plan(), []
            for save in todo["compare"]:
                self.say("Comparing", save, todo["compare"].index(save), len(todo["compare"]))
                if self.is_same(save):
                    self.know(save)
                else:
                    ask.append(save)
            if asked.get("keep"):
                todo["send" if asked["keep"] == "here" else "fetch"] += ask
                ask = []
            fetched, sent, lost = self.fetch(todo["fetch"]), *self.send(todo["send"])
            if not lost:
                self.memory.synced = time.time()
            self.memory.write()
            return dict(self.space(), result="failed" if lost or stayed else "done",
                        message=self.summary(cleared, stayed, ask, fetched, sent, lost, todo["leave"]),
                        attention=bool(ask or self.full or self.damaged or lost or stayed), full=bool(self.full),
                        synced=self.memory.synced, ask=[{"name": save, "text": label(save)} for save in ask])

    def summary(self, cleared, stayed, ask, fetched, sent, lost, left):
        ask, full, damaged = len(ask), len(self.full), len(self.damaged)
        text = ["%s moved from GOG’s cloud to the Trash." % count(cleared, "old save")] * bool(cleared)
        if stayed:
            text.append("GOG hasn’t deleted %s." % count(stayed, "old save"))
        if sent or fetched:
            text.append(", ".join(["%s sent to GOG" % count(sent)] * bool(sent) + ["%s fetched" % count(fetched)] * bool(fetched)) + ".")
        if ask:
            text.append("%s changed here and at GOG." % (count(ask) + (" has" if ask == 1 else " have")))
        if full:
            text.append("GOG’s cloud is full for this game: %s from here %s no room there." % (count(full), "has" if full == 1 else "have"))
        if damaged:
            text.append("%s damaged and %s left out." % (count(damaged) + (" is" if damaged == 1 else " are"), "was" if damaged == 1 else "were"))
        if lost:
            text.append("GOG hasn’t kept %s. %s still here." % (count(lost), "It is" if lost == 1 else "They are"))
        if not text and left and not self.cloud.saves:
            return "GOG’s cloud is empty now. To send your saves there again, sign out and in again."
        return " ".join(text) or ("Nothing new on either side." if left else "Both have the same saves.")

    def say(self, doing, save, done, of):
        self.log("%s %s" % (doing.lower(), save))
        self.tell(message="%s save %d of %d…" % (doing, done + 1, of), progress=done / of)

    def know(self, save, there=None):
        self.memory.known[save] = {"here": self.here[save], "there": there or self.cloud.saves[save]}

    def is_same(self, save):
        """GOG's own program packs with another zlib than ours, so the checksums can differ although the save is the same"""
        mine = read(self.files[save]["sav"])
        return hashlib.md5(pack(mine)).hexdigest() == self.cloud.saves[save] or self.cloud.get(self.cloud.names[save]["sav"])[0] == mine

    def fetch(self, saves):
        """How many have come"""
        done = 0
        for save in saves:
            self.say("Fetching", save, saves.index(save), len(saves))
            got = {ending: self.cloud.get(self.cloud.names[save][ending]) for ending in ENDINGS if ending in self.cloud.names[save]}
            if not is_whole(got["sav"][0]):
                self.is_damaged(save, "at GOG")
                continue
            for ending, (data, modified) in got.items():
                path = self.files.get(save, {}).get(ending) or os.path.join(own_folder(), self.cloud.names[save][ending])
                if GOOD[ending](data):
                    if os.path.exists(path):
                        self.keep("this Mac", os.path.basename(path), read(path), os.path.getmtime(path))
                    write(path, data, modified)
            self.here[save] = checksum(got["sav"][0])
            self.know(save)
            self.memory.write()
            done += 1
        return done

    def send(self, saves):
        """How many have arrived, and how many haven't"""
        self.full, sent, before = [], [], dict(self.cloud.saves)
        for save in saves:
            self.say("Sending", save, saves.index(save), len(saves))
            files = {ending: self.files[save][ending] for ending in ENDINGS if ending in self.files[save]}
            data = {ending: read(path) for ending, path in files.items()}
            packed = {ending: pack(data[ending]) for ending in files if GOOD[ending](data[ending])}
            there = self.cloud.names.get(save, {})
            if self.cloud.used + sum(map(len, packed.values())) - sum(self.cloud.size(there.get(ending)) for ending in packed) > self.cloud.quota:
                self.full.append(save)
                continue
            for ending in [ending for ending in packed if ending in there]:
                self.keep("GOG", there[ending], *self.cloud.get(there[ending]))
            for ending in packed:
                self.cloud.put(there.get(ending) or usual(os.path.basename(files[ending])), packed[ending], os.path.getmtime(files[ending]))
            sent.append(save)
        arrived = self.seen(sent, lambda save: self.cloud.saves.get(save) not in (None, before.get(save)))
        for save in arrived:
            self.know(save)
        return len(arrived), len(sent) - len(arrived)

    def seen(self, saves, as_it_should_be):
        """Those of them that are as they should be in the cloud's own list, which may be a little late"""
        found, wait = [], [0, 2, 6]
        while len(found) < len(saves) and wait:
            time.sleep(wait.pop(0) * PAUSE)
            self.cloud.list()
            found = [save for save in saves if as_it_should_be(save)]
        return found

    # ---- old automatic saves at GOG ----

    def old(self):
        """The automatic saves that only GOG still has, because the game has replaced them here: all that are here of the same kind are newer. If there
        are none here, the folder is a new one or empty, and nothing is old"""
        def is_old(save):
            newer = [saved_at(other) for other in self.here if kind(other) == kind(save)]
            return kind(save) in AUTOMATIC and None not in [saved_at(save), *newer] and newer and saved_at(save) < min(newer)

        return [save for save in self.plan()["leave"] if is_old(save)]

    def space(self):
        """For the window: what is old, and how full the cloud is"""
        old, text = self.old(), ""
        if old:
            days = [day(saved_at(save)) for save in (old[-1], old[0])]
            size = sum(self.cloud.size(name) for save in old for name in self.cloud.names[save].values())
            text = "%s %s, %d MB" % (count(len(old), "automatic save"), "of " + days[0] if days[0] == days[1] else "from %s to %s" % tuple(days), megabytes(size))
        return {"old": {"names": old, "text": text}, "room": "%d of %d MB" % (megabytes(self.cloud.used), megabytes(self.cloud.quota))}

    def clear(self, chosen):
        """Moves old automatic saves from the cloud to the Mac's Trash: those that the user has agreed to, if they are still old. All are in the Trash
        before the first one is deleted at GOG. How many have gone, and how many GOG still has"""
        old, folder = [save for save in self.old() if save in chosen], os.path.join(FOLDER, time.strftime(OLD))
        try:
            for save in list(old):
                self.say("Fetching old", save, old.index(save), len(old))
                got = {name: self.cloud.get(name) for name in self.cloud.names[save].values()}
                arrived, written = got[self.cloud.names[save]["sav"]][0], self.memory.known[save]["here"]
                if is_whole(arrived) and written in (None, checksum(arrived)):  # it is what the game has written here
                    for name, (data, modified) in got.items():
                        write(os.path.join(folder, name), data, modified)
                else:
                    self.is_damaged(save, "at GOG")
                    old.remove(save)
            if old:
                trash(folder)
                self.log("in the Trash: " + os.path.basename(folder))
        finally:
            shutil.rmtree(folder, ignore_errors=True)       # not finished, so all of it is still at GOG
        for save in old:
            self.say("Deleting old", save, old.index(save), len(old))
            for ending in ENDINGS:              # the save itself last: as long as it is there, it is found again
                if ending in self.cloud.names[save]:
                    self.cloud.delete(self.cloud.names[save][ending])
            self.memory.known[save]["here"] = None          # if somebody brings it back from the Trash, it is new
            self.memory.write()
        gone = self.seen(old, lambda save: save not in self.cloud.saves)
        return len(gone), len(old) - len(gone)

    # ---- from elsewhere ----

    def bring(self, asked):
        """Copies the saves that aren't here yet. None that is here is replaced"""
        prepare()
        self.read_folder()
        given, wrong = [], 0
        for path in asked["files"]:
            if os.path.isdir(path):
                for folder in path, os.path.join(path, "gamesaves"), os.path.join(path, "The Witcher 3", "gamesaves"):
                    given += [os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.lower().endswith(".sav")] \
                        if os.path.isdir(folder) else []
            elif os.path.exists(path):
                given.append(path)
        stem, ending = lambda path: os.path.splitext(path)[0], lambda path: os.path.splitext(path)[1].lower().lstrip(".")
        chosen = [path for path in given if ending(path) == "sav"]
        belonging = {}                          # pictures and notes, by the name of their save
        for path in given + [stem(path) + "." + more for path in chosen for more in ENDINGS[:2]]:
            if ending(path) in ENDINGS[:2] and os.path.exists(path):
                belonging.setdefault(own_name(path), {})[ending(path)] = path
        wrong = sum(ending(path) != "sav" and not (ending(path) in ENDINGS and own_name(path) in map(own_name, chosen)) for path in given)
        there, brought, already = set(self.here.values()), 0, 0
        for path in chosen:
            self.go_on()
            data, name = read(path), own_name(path)
            if not is_whole(data):
                wrong += 1
            elif checksum(data) in there:
                already += 1
            else:
                new, number = name, 1
                while os.path.exists(os.path.join(own_folder(), new + ".sav")):
                    number += 1
                    new = "%s (%d)" % (name, number)
                at = saved_at(name)
                modified = time.mktime(at.timetuple()) if at else os.path.getmtime(path)
                for more, source in belonging.get(name, {}).items():
                    with contextlib.suppress(PermissionError):
                        if GOOD[more](read(source)):
                            write(os.path.join(own_folder(), new + "." + more), read(source), modified)
                write(os.path.join(own_folder(), new + ".sav"), data, modified)
                there.add(checksum(data))
                self.log("brought %s" % new)
                brought += 1
        text = ["%s brought over." % count(brought)] * bool(brought)
        if already:
            text.append("%s here already." % ("%d was" % already if already == 1 else "%d were" % already) if brought else
                        "%s here already." % (count(already) + (" is" if already == 1 else " are")))
        if wrong:
            text.append("%s of The Witcher 3." % ("1 file isn’t a whole save" if wrong == 1 else "%d files aren’t whole saves" % wrong))
        return {"result": "done" if brought or already else "failed", "message": " ".join(text) or "There are no saves of The Witcher 3 in it."}


def pack(data):
    return gzip.compress(data, 6, mtime=0)


def own_name(path):
    """The game's own name in the name that a browser has given a file, or that name without its ending"""
    name = os.path.splitext(os.path.basename(path))[0]
    found = NAME.search(name)
    return found[0] if found else re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", name).lstrip(".") or "Save"


def talk():
    """For the window"""
    line = b""
    while not line.endswith(b"\n"):
        more = os.read(0, 65536)
        if not more:
            return 1
        line += more

    def show(state):
        try:
            print(json.dumps(state), flush=True)
        except BrokenPipeError:                 # the window is gone
            work.stopping, sys.stdout = True, open(os.devnull, "w")

    def wait_for_the_end():
        while os.read(0, 4096):
            pass
        work.stopping = True

    work = Work(show)
    threading.Thread(target=wait_for_the_end, daemon=True).start()
    work.run(json.loads(line))
    return 0 if work.state["result"] == "done" else 1
