"""Drives soundpunish.py against a stubbed minqlx.

Only minqlx (the external dependency) is faked. The soundpunish class under test is
the real one, and the clock is the only other thing under our control.
"""

import os
import shutil
import sys
import tempfile
import types
import unittest.mock as mock
import wave
import zipfile

# Import the plugin from the repo root, so this runs from anywhere without
# anyone having to set PYTHONPATH.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ----------------------------------------------------------------------
# Fake minqlx, standing in for the engine bindings.
# ----------------------------------------------------------------------

SENT = []          # (client_id, command)
CVARS = {}


class FakePlayer:
    def __init__(self, cid, steam_id, name):
        self.id = cid
        self.steam_id = steam_id
        self.name = name
        self.clean_name = name
        self.told = []

    def tell(self, msg):
        self.told.append(msg)


class FakeDB:
    def __init__(self):
        self.hashes = {}
        self.perms = {}

    def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = str(value)

    def hdel(self, key, field):
        self.hashes.get(key, {}).pop(field, None)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def get_permission(self, player):
        return self.perms.get(player.steam_id, 0)


DB = FakeDB()
ROSTER = []


class FakePlugin:
    database = FakeDB

    @property
    def name(self):
        return self.__class__.__name__

    @property
    def logger(self):
        return mock.Mock()

    @property
    def db(self):
        return DB

    def add_hook(self, event, handler, priority=0):
        # Real minqlx creates these lazily too; plugins don't call super().__init__.
        if not hasattr(self, "hooks"):
            self.hooks = {}
        self.hooks[event] = handler

    def add_command(self, name, handler, permission=0, usage=""):
        if not hasattr(self, "commands"):
            self.commands = {}
        for n in (name,) if isinstance(name, str) else name:
            self.commands[n] = handler

    @classmethod
    def set_cvar_once(cls, name, value, flags=0):
        CVARS.setdefault(name, value)

    @classmethod
    def get_cvar(cls, name, return_type=str):
        res = CVARS[name]
        if return_type is bool:
            return bool(int(res))
        return return_type(res)

    @classmethod
    def players(cls):
        return list(ROSTER)

    @classmethod
    def player(cls, ident):
        for p in ROSTER:
            if p.id == ident or p.steam_id == ident:
                return p
        return None

    @classmethod
    def msg(cls, msg, chat_channel="chat", **kwargs):
        SENT.append(("chat", msg))


fake = types.ModuleType("minqlx")
fake.Plugin = FakePlugin
fake.RET_STOP_ALL = 3
fake.RET_USAGE = 2
fake.PRI_NORMAL = 2
fake.send_server_command = lambda cid, cmd: SENT.append((cid, cmd))
# Run "threads" inline so the soundpack scan is finished by the time the
# constructor returns, and the tests stay deterministic.
fake.thread = lambda func: func
fake.next_frame = lambda func: func
sys.modules["minqlx"] = fake

CVARS["qlx_commandPrefix"] = "!"

import soundpunish  # noqa: E402


# ----------------------------------------------------------------------
# Harness
# ----------------------------------------------------------------------

CLOCK = [1000.0]
soundpunish.time = mock.Mock()
soundpunish.time.time = lambda: CLOCK[0]

# A fixed index, standing in for whatever a real scan would find, so the
# behavioural tests below don't depend on anyone's pk3s. Real scanning is
# exercised separately at the end against a pk3 built during the test.
#   name -> (path, seconds, pack)
TEST_SOUNDS = {
    "yousuck":  ("sound/funnysounds/yousuck.ogg", 5.7, "funnysounds"),
    "taunt":    ("sound/funnysounds/taunt.ogg", 2.5, "funnysounds"),
    "metal":    ("sound/funnysounds/metal.ogg", 261.2, "funnysounds"),
    "scatman":  ("sound/funnysounds/Scatman.ogg", 5.0, "funnysounds"),
    "nyancat":  ("sound/funnysounds/NyanCat.ogg", 4.2, "funnysounds"),
    "rekt":     ("sound/westcoastcrew/rekt.ogg", 1.9, "westcoastcrew"),
}

EMPTY_DIR = tempfile.mkdtemp(prefix="soundpunish-nopk3-")

failures = []


def check(label, cond):
    print("{} {}".format("PASS" if cond else "FAIL", label))
    if not cond:
        failures.append(label)


def reset(perms=None, **cvars):
    SENT.clear()
    DB.hashes.clear()
    DB.perms.clear()
    DB.perms.update(perms or {})
    ROSTER.clear()
    ROSTER.extend([FakePlayer(0, 7000, "victim"), FakePlayer(1, 7001, "admin")])
    CLOCK[0] = 1000.0
    CVARS.update({
        # No pk3s here: the scan finds nothing and we install TEST_SOUNDS below.
        "fs_basepath": EMPTY_DIR,
        "fs_homepath": EMPTY_DIR,
        "qlx_soundPunishTrack": "scatman",
        "qlx_soundPunishInterval": "0",
        "qlx_soundPunishMusic": "music/sonic1.ogg",
        "qlx_soundPunishMusicInterval": "20",
        "qlx_soundPunishDefaultDuration": "0",
        "qlx_soundPunishTellVictim": "1",
        "qlx_soundPunishAnnounce": "1",
        "qlx_soundPunishDebug": "0",
    })
    CVARS.update(cvars)

    p = soundpunish.soundpunish()
    p._index = dict(TEST_SOUNDS)
    p._by_path = {e[0].lower(): (e[0], e[1]) for e in TEST_SOUNDS.values()}
    p._packs = {"funnysounds": 5, "westcoastcrew": 1}
    p._scanning = False
    return p


def sounds():
    return [c.split(" ", 1)[1] for cid, c in SENT
            if isinstance(c, str) and c.startswith("playSound ")]


def music():
    return [c.split(" ", 1)[1] for cid, c in SENT
            if isinstance(c, str) and c.startswith("playMusic ")]


def run(plugin, seconds, step=0.1):
    """Advances the clock in small steps, ticking the frame hook."""
    for _ in range(int(seconds / step)):
        CLOCK[0] += step
        plugin.hooks["frame"]()


# --- 1. default sentence: qlx_soundPunishTrack, on its own length ------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
p.hooks["frame"]()
check("plays immediately", sounds() == ["sound/funnysounds/Scatman.ogg"])
check("music starts with it", music() == ["music/sonic1.ogg"])

run(p, 4.9)
check("holds its own 5.0s", len(sounds()) == 1)
run(p, 0.2)
check("then repeats", sounds() == ["sound/funnysounds/Scatman.ogg"] * 2)

# --- 2. a forced cadence overrides every sound's length ----------------
p2 = reset(qlx_soundPunishInterval="1")
p2.commands["soundpunish"](ROSTER[1], ["!soundpunish", "0", "metal"], None)
p2.hooks["frame"]()
run(p2, 3.1)
check("forced cadence ignores the 261s length", len(sounds()) == 4)
check("cadence recorded on the target", p2._targets[7000]["interval"] == 1.0)

# --- 3. music re-sends on its own slower timer -------------------------
SENT.clear()
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
p.hooks["frame"]()
check("music not re-sent early", len(music()) == 1)
run(p, 19.0)
check("music still not re-sent just short of its 20s", len(music()) == 1)
run(p, 1.2)
check("music re-sent at its interval", len(music()) == 2)

# --- 4. an s_stop only costs us one interval ---------------------------
# s_stop is invisible to the server, so this asserts the recovery rate
# instead: whatever the victim silences, the next trigger is at most one
# interval away. A forced cadence is what makes that window small enough to
# render s_stop pointless.
p = reset(qlx_soundPunishInterval="1")
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
p.hooks["frame"]()
SENT.clear()
run(p, 1.05)
check("at a forced 1s cadence, sfx recovers within a second", len(sounds()) == 1)

# --- 5. frame is a no-op with nothing scheduled ------------------------
p2 = reset()
with mock.patch.object(soundpunish.soundpunish, "players") as players:
    p2.hooks["frame"]()
    check("idle frame never touches the roster", not players.called)

# --- 6. a sentence is one sound, and only one -------------------------
# Rotations, comma lists and pack selectors are gone: naming a single sound is
# the whole interface, which is what keeps every sound addressable.
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "yousuck"], None)
p.hooks["frame"]()
check("no fixed cadence when none was asked for", p._targets[7000]["interval"] is None)
check("the sound is stored on its own, not in a list",
      p._targets[7000]["path"] == "sound/funnysounds/yousuck.ogg"
      and abs(p._targets[7000]["length"] - 5.7) < 0.01)

run(p, 5.6)
check("holds its own 5.7s", len(sounds()) == 1)
run(p, 0.3)
check("then repeats the same sound", sounds() == ["sound/funnysounds/yousuck.ogg"] * 2)

for rejected in ["yousuck,taunt", "funnysounds", "yousuck taunt"]:
    p = reset()
    victim, admin = ROSTER
    p.commands["soundpunish"](admin, ["!soundpunish", "0", rejected], None)
    check("refuses {!r} - one sound only".format(rejected), not p._targets)

# --- 7. single named track uses its own length -------------------------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "yousuck"], None)
p.hooks["frame"]()
run(p, 5.8)
check("5.7s track loops on its own length", sounds() == ["sound/funnysounds/yousuck.ogg"] * 2)

# --- 8. interval cvar overrides, and the floor holds -------------------
p = reset(qlx_soundPunishInterval="2")
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "metal"], None)
p.hooks["frame"]()
run(p, 2.1)
check("qlx_soundPunishInterval overrides length", len(sounds()) == 2)

p = reset(qlx_soundPunishInterval="0.01")
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "metal"], None)
check("interval floored at MIN_INTERVAL",
      p._targets[7000]["interval"] == soundpunish.MIN_INTERVAL)

# --- 9. music channel can be turned off --------------------------------
p = reset(qlx_soundPunishMusic="")
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
run(p, 30.0)
check("no music when disabled", not music())

p = reset(qlx_soundPunishMusic="sound/funnysounds/yousuck.ogg")
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
run(p, 30.0)
check("non-music path rejected for the music channel", not music())

# --- 10. duration expires, both channels stopped -----------------------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "yousuck", "1"], None)
p.hooks["frame"]()
SENT.clear()
run(p, 61.0)
check("expiry sends clearSounds", (0, "clearSounds") in SENT)
check("expiry sends stopMusic", (0, "stopMusic") in SENT)
check("expiry drops the target", not p._targets)
check("expiry clears the db record", DB.hgetall(soundpunish.DB_KEY) == {})

# --- 11. music/ paths refused for the sfx channel ----------------------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "music/sonic1.ogg"], None)
check("music/ refused as sfx", not p._targets)
check("music/ explains why", any("stereo" in t for t in admin.told))

# --- 12. command injection in the path is rejected ---------------------
for bad in ["sound/x.ogg;kick 0", "sound/x.ogg\nkick 0", 'sound/"x".ogg',
            "sound/x ogg", "yousuck,sound/x.ogg;kick 0"]:
    p = reset()
    victim, admin = ROSTER
    p.commands["soundpunish"](admin, ["!soundpunish", "0", bad], None)
    check("rejects {!r}".format(bad), not p._targets and not sounds())

# --- 13. unknown track name (no slash) is not taken for a path ---------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "metl"], None)
check("typo'd track name refused", not p._targets)

# --- 14. arbitrary mono path (e.g. from a workshop item) is allowed ----
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "sound/troll/rickroll.ogg"], None)
p.hooks["frame"]()
check("custom path accepted", sounds() == ["sound/troll/rickroll.ogg"])
run(p, soundpunish.UNKNOWN_LENGTH + 0.2)
check("unknown path falls back to UNKNOWN_LENGTH", len(sounds()) == 2)

# --- 15. rank guard ----------------------------------------------------
p = reset(perms={7000: 5, 7001: 3})
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
check("cannot target someone who outranks you", not p._targets)

p = reset(perms={7000: 3, 7001: 3})
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
check("equal rank is allowed", bool(p._targets))

# --- 16. pardon --------------------------------------------------------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
p.hooks["frame"]()
SENT.clear()
p.commands["unsoundpunish"](admin, ["!unsoundpunish", "0"], None)
check("pardon sends clearSounds", (0, "clearSounds") in SENT)
check("pardon sends stopMusic", (0, "stopMusic") in SENT)
check("pardon drops the target", not p._targets)
check("pardon clears the db record", DB.hgetall(soundpunish.DB_KEY) == {})
run(p, 300.0, step=5.0)
check("pardoned player stays silent", not sounds())

# --- 17. persistence across a reload ----------------------------------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0", "yousuck", "5"], None)
stored = DB.hgetall(soundpunish.DB_KEY)
check("record written", list(stored) == ["7000"])

revived = soundpunish.soundpunish()          # fresh instance, same db
t = revived._targets.get(7000)
check("record restored", t is not None)
check("path restored", t["path"] == "sound/funnysounds/yousuck.ogg")
check("length restored with it", abs(t["length"] - 5.7) < 0.01)
check("natural pacing restored", t["interval"] is None)
check("music restored", t["music"] == "music/sonic1.ogg")
check("expiry restored", abs(t["expires"] - (1000.0 + 300.0)) < 0.01)

SENT.clear()
run(revived, soundpunish.ARM_DELAY + 0.2)
check("restored sentence resumes", sounds() == ["sound/funnysounds/yousuck.ogg"])

# --- 18. malformed and expired records are dropped on restore ---------
DB.hashes[soundpunish.DB_KEY]["7002"] = "not json"
DB.hashes[soundpunish.DB_KEY]["7003"] = '{"path": ""}'
revived2 = soundpunish.soundpunish()
check("malformed records dropped", 7002 not in revived2._targets and 7003 not in revived2._targets)
check("malformed records removed from db", set(DB.hgetall(soundpunish.DB_KEY)) == {"7000"})

CLOCK[0] += 3600.0
revived3 = soundpunish.soundpunish()
check("expired record dropped on restore", not revived3._targets)
check("expired record removed from db", DB.hgetall(soundpunish.DB_KEY) == {})

# --- 19. offline targets are skipped, then re-armed on load -----------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
ROSTER.remove(victim)
SENT.clear()
run(p, 30.0)
check("offline target is skipped", not sounds())

ROSTER.append(victim)
p.hooks["player_loaded"](victim)
run(p, soundpunish.ARM_DELAY + 0.2)
check("re-armed on player_loaded", len(sounds()) >= 1)

# --- 20. unload stops what's playing -----------------------------------
p = reset()
victim, admin = ROSTER
p.commands["soundpunish"](admin, ["!soundpunish", "0"], None)
p.hooks["frame"]()
SENT.clear()
p.hooks["unload"]("someotherplugin")
check("unload of another plugin is ignored", not SENT)
p.hooks["unload"]("soundpunish")
check("unload clears the victim's sounds", (0, "clearSounds") in SENT)
check("unload stops the victim's music", (0, "stopMusic") in SENT)

# --- 21. usage / bad id ------------------------------------------------
p = reset()
victim, admin = ROSTER
check("no args returns usage", p.commands["soundpunish"](admin, ["!soundpunish"], None) == fake.RET_USAGE)
p.commands["soundpunish"](admin, ["!soundpunish", "99"], None)
check("bad id refused", not p._targets)

# --- 22. resolution over the discovered index ---------------------------
p = reset()
for name, (path, length, _pack) in TEST_SOUNDS.items():
    check("sound {} resolves to its path and real length".format(name),
          p._resolve(name) == (path, length))

check("names are case-insensitive", p._resolve("SCATMAN") == p._resolve("scatman"))
check("unknown name refused", p._resolve("nosuchsound") is None)
check("a pack name is not a sound", p._resolve("funnysounds") is None)
check("a comma list is not a sound", p._resolve("yousuck,taunt") is None)
check("empty spec refused", p._resolve("   ") is None)
check("a known path resolves to its real length, not the fallback",
      p._resolve("sound/funnysounds/yousuck.ogg") == ("sound/funnysounds/yousuck.ogg", 5.7))
check("an unknown path falls back to UNKNOWN_LENGTH",
      p._resolve("sound/nope/other.ogg") == ("sound/nope/other.ogg",
                                             soundpunish.UNKNOWN_LENGTH))
check("music/ paths refused as sfx", p._resolve("music/sonic1.ogg") is None)

# --- 23. header parsers, against files written by the stdlib -----------
# wave writes real RIFF files, so these durations are independent ground truth
# rather than a restatement of the parser. The ogg parser was validated the
# same way against ffprobe over 50 real files from pak00.pk3 and a workshop
# pack (exact match on channels, rate and duration); the case below only
# guards the byte offsets against regression.
def write_wav(path, seconds, channels=1, rate=22050):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds) * channels)


tmp = tempfile.mkdtemp(prefix="soundpunish-scan-")
try:
    for name, secs, ch in [("short.wav", 0.5, 1), ("long.wav", 3.0, 1),
                           ("stereo.wav", 2.0, 2)]:
        write_wav(os.path.join(tmp, name), secs, ch)

    for name, secs, ch in [("short.wav", 0.5, 1), ("long.wav", 3.0, 1),
                           ("stereo.wav", 2.0, 2)]:
        with open(os.path.join(tmp, name), "rb") as f:
            info = soundpunish.wav_info(f.read())
        check("wav_info reads {}".format(name),
              info and info[0] == ch and abs(info[1] - secs) < 0.001)

    check("wav_info rejects non-RIFF", soundpunish.wav_info(b"not a wav at all") is None)

    head = b"OggS" + b"\x00" * 24 + b"\x01vorbis" + b"\x00" * 4 + bytes([1]) \
        + (22050).to_bytes(4, "little")
    tail = b"OggS" + b"\x00\x00" + (44100).to_bytes(8, "little")
    info = soundpunish.ogg_info(head, tail)
    check("ogg_info reads channels and granule-derived length",
          info and info[0] == 1 and abs(info[1] - 2.0) < 0.001)
    check("ogg_info rejects non-Ogg", soundpunish.ogg_info(b"nope", b"nope") is None)

    # --- 24. a real scan over a real pk3 -------------------------------
    pk3 = os.path.join(tmp, "testpack.pk3")
    with zipfile.ZipFile(pk3, "w") as z:
        z.write(os.path.join(tmp, "short.wav"), "sound/testpack/short.wav")
        z.write(os.path.join(tmp, "long.wav"), "sound/testpack/long.wav")
        z.write(os.path.join(tmp, "stereo.wav"), "sound/testpack/stereo.wav")
        z.write(os.path.join(tmp, "short.wav"), "sound/other/short.wav")
        z.write(os.path.join(tmp, "long.wav"), "notsound/long.wav")

    root = os.path.join(tmp, "root")
    os.makedirs(os.path.join(root, "baseq3"))
    shutil.copy(pk3, os.path.join(root, "baseq3", "testpack.pk3"))

    scanned = reset(fs_basepath=root, fs_homepath=root)
    scanned._index, scanned._by_path, scanned._packs = {}, {}, {}
    scanned.scan()

    check("scan finds the mono sounds", len(scanned._by_path) == 3)
    check("scan skips the stereo one",
          "sound/testpack/stereo.wav" not in scanned._by_path)
    check("scan ignores files outside sound/",
          "notsound/long.wav" not in scanned._by_path)
    check("scan reads real durations",
          abs(scanned._by_path["sound/testpack/long.wav"][1] - 3.0) < 0.01)
    check("pack is named after the pk3", scanned._packs == {"testpack": 3})
    check("unique basename is addressable", "long" in scanned._index)
    check("duplicate basenames get qualified names",
          "testpack_short" in scanned._index and "other_short" in scanned._index)
    check("bare duplicate name still resolves to one of them",
          scanned._index["short"][0].endswith("short.wav"))

    # --- 24b. the stock pak is not a soundpack --------------------------
    # pak00 is engine sounds, and the place where every .ogg/.wav duplicate
    # lives. Skipping it is what keeps every indexed sound nameable.
    stock_root = os.path.join(tmp, "stockroot")
    os.makedirs(os.path.join(stock_root, "baseq3"))
    shutil.copy(pk3, os.path.join(stock_root, "baseq3", "pak00.pk3"))
    shutil.copy(pk3, os.path.join(stock_root, "baseq3", "mypack.pk3"))

    mixed = reset(fs_basepath=stock_root, fs_homepath=stock_root)
    mixed._index, mixed._by_path, mixed._packs = {}, {}, {}
    mixed.scan()
    check("stock pak00 is skipped entirely", "pak00" not in mixed._packs)
    check("the soundpack beside it is indexed", mixed._packs == {"mypack": 3})

    # Every sound the scan keeps must be reachable by some name - that is the
    # whole reason for skipping stock.
    named = set(e[0] for e in mixed._index.values())
    check("every indexed sound is addressable by name",
          named == set(p for p, _l in mixed._by_path.values()))

    # --- 24c. a scan reports back to whoever asked for it ---------------
    reporter = reset(fs_basepath=stock_root, fs_homepath=stock_root)
    _victim, caller = ROSTER
    caller.told = []
    reporter.commands["soundpunishscan"](caller, ["!soundpunishscan"], None)
    check("scan acknowledges the request", any("Rescan" in m for m in caller.told))
    check("scan reports its summary to the caller",
          any("sound(s)" in m and "mypack" in m for m in caller.told))

    # --- 24d. a scan that blows up must not wedge the plugin ------------
    # The failure this guards against: _scanning stays True, so every later
    # scan answers "already running" and every sentence answers "still
    # reading the soundpacks" - forever, with nothing said to anyone.
    wedged = reset(fs_basepath=stock_root, fs_homepath=stock_root)
    _victim, caller = ROSTER
    caller.told = []
    with mock.patch.object(soundpunish.soundpunish, "_index_archive",
                           side_effect=RuntimeError("boom")):
        wedged.commands["soundpunishscan"](caller, ["!soundpunishscan"], None)
    check("a failing archive is survivable, not fatal", not wedged._scanning)
    check("the scan still finishes and says which pack it gave up on",
          any("unreadable" in m for m in caller.told))

    # A hard failure inside scan() itself, past the per-archive guard.
    # A *rescan* that dies keeps whatever the last good scan built.
    wedged2 = reset(fs_basepath=stock_root, fs_homepath=stock_root)
    _victim, caller2 = ROSTER
    caller2.told = []
    with mock.patch.object(soundpunish.soundpunish, "_name_sounds",
                           side_effect=RuntimeError("boom")):
        wedged2.commands["soundpunishscan"](caller2, ["!soundpunishscan"], None)
    check("scan clears its flag even when it throws", not wedged2._scanning)
    check("a failed rescan keeps the sounds the last good one found",
          set(wedged2._index) == set(TEST_SOUNDS))
    check("and still reports the failure", any("failed" in m.lower() for m in caller2.told))
    wedged2.commands["soundpunish"](caller2, ["!soundpunish", "0", "scatman"], None)
    check("sentences still work after a failed scan", bool(wedged2._targets))

    # A *first* scan that dies has nothing to keep, so the fallback has to
    # cover it - otherwise the plugin has zero sounds and every sentence
    # answers "unknown sound".
    cold = reset(fs_basepath=stock_root, fs_homepath=stock_root)
    cold._index, cold._by_path, cold._packs = {}, {}, {}
    _victim, caller3 = ROSTER
    caller3.told = []
    with mock.patch.object(soundpunish.soundpunish, "_name_sounds",
                           side_effect=RuntimeError("boom")):
        cold.commands["soundpunishscan"](caller3, ["!soundpunishscan"], None)
    check("a first scan that dies still leaves usable sounds",
          set(cold._index) == set(soundpunish.FALLBACK_TRACKS))
    check("and those fallback sounds actually resolve",
          cold._resolve("yousuck") is not None)

    # --- 24e. one poison track must not cost the whole pack -------------
    # sound_info swallows read and parse errors itself, so this reaches past
    # it and breaks the call site - the case where something nobody predicted
    # throws while a specific file is being looked at.
    real_sound_info = soundpunish.sound_info

    def explode_on_long(archive, name):
        if name.endswith("long.wav"):
            raise RuntimeError("poison track")
        return real_sound_info(archive, name)

    poisoned = reset(fs_basepath=stock_root, fs_homepath=stock_root)
    poisoned._index, poisoned._by_path, poisoned._packs = {}, {}, {}
    with mock.patch.object(soundpunish, "sound_info", explode_on_long):
        poisoned.scan()

    check("the poison track is dropped",
          not any(p.endswith("long.wav") for p in poisoned._by_path))
    check("every other sound in that pack still loads",
          sorted(poisoned._by_path) == ["sound/other/short.wav",
                                        "sound/testpack/short.wav"])
    check("the pack is not written off as unreadable",
          poisoned._packs.get("mypack") == 2)

    # --- 25. an archive entry name is untrusted input -------------------
    # A pk3 is a file someone downloaded. Its entry names reach
    # send_server_command, so they get the same allow-list as chat input.
    evil = os.path.join(tmp, "evil.pk3")
    with zipfile.ZipFile(evil, "w") as z:
        z.write(os.path.join(tmp, "short.wav"), "sound/evil/ok.wav")
        z.write(os.path.join(tmp, "short.wav"), "sound/evil/bad\nclearSounds.wav")
        z.write(os.path.join(tmp, "short.wav"), 'sound/evil/qu"ote.wav')
    evil_root = os.path.join(tmp, "evilroot")
    os.makedirs(os.path.join(evil_root, "baseq3"))
    shutil.copy(evil, os.path.join(evil_root, "baseq3", "evil.pk3"))

    hostile = reset(fs_basepath=evil_root, fs_homepath=evil_root)
    hostile._index, hostile._by_path, hostile._packs = {}, {}, {}
    hostile.scan()
    check("scan keeps the clean entry", "sound/evil/ok.wav" in hostile._by_path)
    check("scan rejects a newline in an entry name",
          not any("\n" in p for p in hostile._by_path))
    check("scan rejects a quote in an entry name",
          not any('"' in p for p in hostile._by_path))
    check("nothing unsafe can reach a server command",
          all(soundpunish.PATH_RE.match(p) for p in hostile._by_path))

    # --- 25b. an ordinary awkward filename must not kill the scan -------
    # Spaces and apostrophes are common in third-party packs. These get
    # skipped by the allow-list, but the point is that the scan survives them
    # and still indexes everything else.
    awkward = os.path.join(tmp, "awkward.pk3")
    with zipfile.ZipFile(awkward, "w") as z:
        z.write(os.path.join(tmp, "short.wav"), "sound/awk/hello world.wav")
        z.write(os.path.join(tmp, "long.wav"), "sound/awk/don't.wav")
        z.write(os.path.join(tmp, "long.wav"), "sound/awk/fine.wav")
    awk_root = os.path.join(tmp, "awkroot")
    os.makedirs(os.path.join(awk_root, "baseq3"))
    shutil.copy(awkward, os.path.join(awk_root, "baseq3", "awkward.pk3"))

    survived = reset(fs_basepath=awk_root, fs_homepath=awk_root)
    survived._index, survived._by_path, survived._packs = {}, {}, {}
    survived.scan()
    check("scan survives spaces and apostrophes in filenames",
          "sound/awk/fine.wav" in survived._by_path)
    check("the clean sound is still addressable by name", "fine" in survived._index)

    # --- 26. the allow-list is \Z-anchored, not $ -----------------------
    # "$" also matches before a trailing newline, so a $-anchored pattern
    # would accept this and hand the client a second command.
    check("PATH_RE rejects a trailing newline",
          not soundpunish.PATH_RE.match("sound/x.ogg\n"))
    check("PATH_RE still accepts an ordinary path",
          bool(soundpunish.PATH_RE.match("sound/misc/yousuck.ogg")))

    # --- 25. no pk3s at all falls back rather than dying ---------------
    bare = reset()
    bare._index, bare._by_path, bare._packs = {}, {}, {}
    bare.scan()
    check("empty scan falls back to stock paths",
          set(bare._index) == set(soundpunish.FALLBACK_TRACKS))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(EMPTY_DIR, ignore_errors=True)

print("\n{} failure(s)".format(len(failures)))
for f in failures:
    print("  - " + f)
sys.exit(1 if failures else 0)
