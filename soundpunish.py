# soundpunish.py - a minqlx plugin.
#
# Sentences a player to a private, looping soundtrack. Only they hear it, it
# survives reconnects and map changes, and the only lasting way out is to mute
# the game. Sounds are discovered from the server's own pk3s at load.
#
#   COMMAND                                        PERM  DOES
#   !soundpunish <id> [sound] [mins]                3    start
#   !unsoundpunish <id>|all   (alias !pardon)       3    stop, and forget it
#   !soundpunishes                                  3    who's serving, on what
#   !soundpunishtracks [search]                     3    packs, or find a sound
#   !soundpunishscan                                5    re-read the soundpacks
#
#   CVAR                             DEFAULT            MEANING
#   qlx_soundPunishTrack             scatman            used when unspecified
#   qlx_soundPunishInterval          0                  0 = each sound's length
#   qlx_soundPunishMusic             music/sonic1.ogg   "" disables
#   qlx_soundPunishMusicInterval     20                 re-send period, seconds
#   qlx_soundPunishDefaultDuration   0                  minutes, 0 = indefinite
#   qlx_soundPunishTellVictim        1                  never says how to stop
#   qlx_soundPunishAnnounce          1                  say it in chat
#   qlx_soundPunishDebug             0                  log every trigger
#
# README.md covers why s_volume 0 is the only lasting escape, and why the music
# channel is driven separately.

import glob
import json
import minqlx
import os
import re
import struct
import time
import zipfile

VERSION = "2.0"

# Sound files are discovered by reading the server's own pk3s, rather than kept
# in a table here. Two reasons that matters: the loop needs each sound's real
# length to pace itself, and the sfx loader silently refuses anything that isn't
# mono, so both facts have to come from the file rather than from a guess.
SOUND_EXT = (".ogg", ".wav")
# Skipped entirely - see scan(). These are the stock install, not soundpacks.
STOCK_PACKS = ("pak00", "bin")

# Only used when a scan turns up nothing at all, e.g. an install where
# fs_basepath doesn't lead anywhere readable. Not a curated list - just enough
# stock paths to keep the plugin usable while someone works out why. The keys
# are what a scan would have named these files, so the vocabulary doesn't
# change underfoot when the fallback kicks in.
FALLBACK_TRACKS = {
    "impressive1":  ("sound/vo_female/impressive1.ogg", 1.0),
    "humiliation1": ("sound/vo_evil/humiliation1.ogg",  1.3),
    "taunt":       ("sound/player/lucy/taunt.wav",     2.5),
    "welcome":     ("sound/vo_evil/welcome.ogg",       2.6),
    "yousuck":     ("sound/misc/yousuck.ogg",          5.7),
    "nightmare":   ("sound/misc/nightmare.ogg",       16.2),
}

# Assumed length of a path we don't know, e.g. one from a workshop item.
UNKNOWN_LENGTH = 15.0
# Floor on the re-trigger interval. Server commands are reliable, and a client
# is dropped once 64 pile up unacknowledged (qcommon.h:125, sv_main.c:142-148).
# Clients ack upwards of 30 times a second so a few Hz is comfortable; this
# keeps a fat-fingered cvar from getting anyone kicked.
MIN_INTERVAL = 0.25
# Give the client a moment to finish loading before hitting it.
ARM_DELAY = 3.0
# How long we're allowed to sleep between scans when nothing is due.
MAX_IDLE = 3600.0

DB_KEY = "minqlx:soundpunish"
PERSISTED = ("path", "length", "interval", "music", "music_interval", "expires")
# Anchored with \Z rather than $: in Python $ also matches just before a
# trailing newline, so a "$"-anchored allow-list passes "sound/x.ogg\n" - and a
# newline in a server command is a second command. Every path reaching
# send_server_command is checked against this, including ones read out of a pk3,
# because an archive entry name is no more trustworthy than chat input.
PATH_RE = re.compile(r"^[A-Za-z0-9_\-./]+\Z")


# ====================================================================
#                        SOUND FILE HEADERS
# ====================================================================
# Enough of the container formats to answer two questions per file: how long is
# it, and is it mono. Both are needed before a sound is usable - length paces
# the loop, and the engine's sfx loader refuses anything that isn't mono.
# Verified against ffprobe over 50 random files from pak00.pk3 and a workshop
# pack: exact match on channels, rate and duration.

def wav_info(data):
    """(channels, seconds) from RIFF bytes, or None if it isn't parseable."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None

    pos, channels, rate, bits, nbytes = 12, None, None, None, None
    while pos + 8 <= len(data):
        chunk = data[pos:pos + 4]
        size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = pos + 8
        if chunk == b"fmt " and size >= 16:
            _fmt, channels, rate, _rate2, _align, bits = struct.unpack(
                "<HHIIHH", data[body:body + 16])
        elif chunk == b"data":
            nbytes = size
            break
        pos = body + size + (size & 1)   # chunks are word-aligned

    if not (channels and rate and bits and nbytes):
        return None
    return channels, nbytes / float(rate * channels * (bits // 8))


def ogg_info(head, tail):
    """(channels, seconds) from the start and end of an Ogg Vorbis stream.

    Channels and sample rate come from the identification header on the first
    page; length is the granule position on the last page, which for Vorbis is
    the sample count.
    """
    ident = head.find(b"\x01vorbis")
    if ident < 0:
        return None

    channels = head[ident + 11]
    if isinstance(channels, str):        # Python 2 style indexing, just in case
        channels = ord(channels)
    rate = struct.unpack("<I", head[ident + 12:ident + 16])[0]

    last_page = tail.rfind(b"OggS")
    if last_page < 0 or not rate:
        return None

    granule = struct.unpack("<q", tail[last_page + 6:last_page + 14])[0]
    if granule < 0:
        return None
    return channels, granule / float(rate)


def _name_of(path):
    """The typeable name for a sound path: 'sound/x/NyanCat.ogg' -> 'nyancat'."""
    return re.sub(r"[^a-z0-9_\-]", "", os.path.splitext(path.split("/")[-1])[0].lower())


def sound_info(zf, name):
    """(channels, seconds) for one entry in an open pk3, or None."""
    try:
        if name.lower().endswith(".wav"):
            return wav_info(zf.read(name))
        data = zf.read(name)
        return ogg_info(data[:4096], data[-65536:])
    except Exception:
        return None




class soundpunish(minqlx.Plugin):
    def __init__(self):
        self.add_hook("player_loaded", self.handle_player_loaded)
        self.add_hook("unload", self.handle_unload)
        self.add_hook("frame", self.handle_frame)

        self.add_command("soundpunish", self.cmd_soundpunish, 3, usage="<id> [sound] [minutes]")
        self.add_command(("unsoundpunish", "pardon"), self.cmd_unsoundpunish, 3, usage="<id>|all")
        self.add_command("soundpunishes", self.cmd_soundpunishes, 3)
        self.add_command("soundpunishtracks", self.cmd_soundpunishtracks, 3, usage="[search]")
        self.add_command("soundpunishscan", self.cmd_soundpunishscan, 5)

        self.set_cvar_once("qlx_soundPunishTrack", "scatman")
        # 0 = every sound runs for its own length, anything else forces that cadence.
        self.set_cvar_once("qlx_soundPunishInterval", "0")
        # The music channel rides s_musicvolume, so it has to be surrendered
        # separately from the sfx channel. Empty disables it.
        self.set_cvar_once("qlx_soundPunishMusic", "music/sonic1.ogg")
        # Only needs re-sending to recover from an s_stop, since the engine
        # loops it by itself. Set it to the track length to hear it through.
        self.set_cvar_once("qlx_soundPunishMusicInterval", "20")
        # 0 = until pardoned, anything else is minutes.
        self.set_cvar_once("qlx_soundPunishDefaultDuration", "0")
        self.set_cvar_once("qlx_soundPunishTellVictim", "1")
        self.set_cvar_once("qlx_soundPunishAnnounce", "1")
        # Logs every trigger to the server console. Noisy by design - it's the
        # only way to tell "the loop is running and they've muted" apart from
        # "the loop isn't running".
        self.set_cvar_once("qlx_soundPunishDebug", "0")

        # steam_id -> target dict, see _sentence().
        self._targets = {}
        self._next_due = 0.0

        # name -> (path, seconds, pack), built by scan().
        self._index = {}
        self._by_path = {}
        self._packs = {}
        self._scanning = True

        self._restore()
        self.scan()

    # ====================================================================
    #                             HOOKS
    # ====================================================================

    def handle_player_loaded(self, player):
        """Re-arms a sentenced player once they've finished loading. Also fires
        after a map change, which is when the client drops all its sounds."""
        target = self._targets.get(player.steam_id)
        if not target:
            return

        self._arm(target, ARM_DELAY)

        if self.get_cvar("qlx_soundPunishTellVictim", bool):
            player.tell("^1You are still serving your sentence.")

    def handle_unload(self, plugin):
        """Doesn't leave a track running on someone when we're pulled."""
        if plugin != self.name:
            return

        for player in self.players():
            if player.steam_id in self._targets:
                self._silence(player, self._targets[player.steam_id])

    def handle_frame(self):
        if not self._targets:
            return

        now = time.time()
        if now < self._next_due:
            return

        players = {p.steam_id: p for p in self.players()}
        next_due = now + MAX_IDLE
        debug = self.get_cvar("qlx_soundPunishDebug", bool)
        expired = []

        for steam_id in list(self._targets):
            target = self._targets[steam_id]

            if target["expires"] and now >= target["expires"]:
                # Drop it from memory and silence the client here, but leave the
                # Redis delete to _forget_expired: a frame handler has no
                # business making DB round trips, and a batch of sentences timing
                # out on the same tick would make several.
                self._release(steam_id, players.get(steam_id), expired=True, forget=False)
                expired.append(steam_id)
                continue

            player = players.get(steam_id)
            if player is not None:
                if now >= target["next"]:
                    # No interval means the sound runs for exactly as long as it
                    # lasts, then starts again.
                    target["next"] = now + max(
                        MIN_INTERVAL, target["interval"] or target["length"])
                    self._fire(player, "playSound", target["path"], debug)
                next_due = min(next_due, target["next"])

                if target["music"]:
                    if now >= target["music_next"]:
                        target["music_next"] = now + target["music_interval"]
                        self._fire(player, "playMusic", target["music"], debug)
                    next_due = min(next_due, target["music_next"])

            if target["expires"]:
                next_due = min(next_due, target["expires"])

        self._next_due = next_due

        if expired:
            self._forget_expired(expired)

    # ====================================================================
    #                            COMMANDS
    # ====================================================================

    def cmd_soundpunish(self, player, msg, channel):
        """Puts a player on a looping soundtrack only muting can stop."""
        if len(msg) < 2:
            return minqlx.RET_USAGE

        target_player = self._target(player, msg[1])
        if not target_player:
            return minqlx.RET_STOP_ALL

        if not self._may_target(player, target_player):
            player.tell("^7{}^7 outranks you.".format(target_player.name))
            return minqlx.RET_STOP_ALL

        if self._scanning:
            player.tell("^7Still reading the soundpacks, try again in a moment.")
            return minqlx.RET_STOP_ALL

        spec = msg[2] if len(msg) > 2 else self.get_cvar("qlx_soundPunishTrack")
        resolved = self._resolve(spec)
        if resolved is None:
            if spec.lower().startswith("music/"):
                player.tell("^7QL music tracks are stereo and the client's sfx loader refuses those. "
                    "Use ^6qlx_soundPunishMusic^7 for the music channel instead.")
            else:
                player.tell("Unknown sound ^6{}^7. Search with ^6{}soundpunishtracks <text>^7, "
                    "or pass a full path.".format(spec, self.get_cvar("qlx_commandPrefix")))
            return minqlx.RET_STOP_ALL

        minutes = self._minutes(player, msg)
        if minutes is None:
            return minqlx.RET_STOP_ALL

        interval = self._interval()
        self._sentence(target_player, resolved[0], resolved[1], interval, minutes)

        if self.get_cvar("qlx_soundPunishTellVictim", bool):
            # Deliberately no hint at s_volume/s_musicvolume. Working out that
            # muting is the only way off is the punishment.
            target_player.tell("^1You have been sentenced to sound punishment.")

        summary = "^6{}^7 {}".format(spec,
            "every ^6{:g}^7s".format(interval) if interval else "back to back")
        if self.get_cvar("qlx_soundPunishAnnounce", bool):
            self.msg("^7{}^7 has been sentenced to {}{}."
                .format(target_player.name, summary,
                    " for ^6{:g}^7 minute(s)".format(minutes) if minutes > 0 else ""))
        else:
            player.tell("^7{}^7 is now listening to {}.".format(target_player.name, summary))

        return minqlx.RET_STOP_ALL

    def cmd_unsoundpunish(self, player, msg, channel):
        """Pardons a player, or everyone with 'all'."""
        if len(msg) < 2:
            return minqlx.RET_USAGE

        if msg[1].lower() == "all":
            if not self._targets:
                player.tell("Nobody is serving a sentence.")
                return minqlx.RET_STOP_ALL

            players = {p.steam_id: p for p in self.players()}
            count = len(self._targets)
            for steam_id in list(self._targets):
                self._release(steam_id, players.get(steam_id))
            player.tell("Pardoned ^6{}^7 player(s).".format(count))
            return minqlx.RET_STOP_ALL

        target_player = self._target(player, msg[1])
        if not target_player:
            return minqlx.RET_STOP_ALL

        if target_player.steam_id not in self._targets:
            player.tell("^7{}^7 isn't serving a sentence.".format(target_player.name))
            return minqlx.RET_STOP_ALL

        self._release(target_player.steam_id, target_player)
        player.tell("^7{}^7 has been pardoned.".format(target_player.name))
        return minqlx.RET_STOP_ALL

    def cmd_soundpunishes(self, player, msg, channel):
        """Lists everyone currently serving a sentence."""
        if not self._targets:
            player.tell("Nobody is serving a sentence.")
            return minqlx.RET_STOP_ALL

        players = {p.steam_id: p for p in self.players()}
        now = time.time()
        player.tell("^5Sentenced players:")
        for steam_id, target in self._targets.items():
            here = players.get(steam_id)
            if target["expires"]:
                left = "^6{:.0f}^7s left".format(max(0.0, target["expires"] - now))
            else:
                left = "^6indefinite^7"
            player.tell("^6{}^7 ({}) - ^6{}^7 sound(s) {}, music ^6{}^7, {}"
                .format(here.name if here else "offline", steam_id, target["path"],
                    "every ^6{:g}^7s".format(target["interval"]) if target["interval"]
                    else "back to back", target["music"] or "off", left))

        return minqlx.RET_STOP_ALL

    def cmd_soundpunishtracks(self, player, msg, channel):
        """Lists presets and packs, or searches the discovered sounds."""
        if self._scanning:
            player.tell("^7Still reading the soundpacks, try again in a moment.")
            return minqlx.RET_STOP_ALL

        prefix = self.get_cvar("qlx_commandPrefix")

        if len(msg) > 1:
            term = " ".join(msg[1:]).lower()
            hits = sorted(n for n in self._index if term in n)
            if not hits:
                player.tell("^7Nothing matches ^6{}^7.".format(term))
                return minqlx.RET_STOP_ALL

            player.tell("^5{}^7 match(es) for ^6{}^7:".format(len(hits), term))
            for name in hits[:40]:
                path, length, pack = self._index[name]
                player.tell("^6{:<24}^7 {:>6.1f}s  ^7{}".format(name, length, pack))
            if len(hits) > 40:
                player.tell("^7...and ^6{}^7 more. Narrow the search.".format(len(hits) - 40))
            return minqlx.RET_STOP_ALL

        player.tell("^5Packs ^7(name one to rotate through it):")
        for pack in sorted(self._packs):
            player.tell("^6{:<24}^7 {} sound(s)".format(pack, self._packs[pack]))

        player.tell("^7{} sounds indexed. Search with ^6{}soundpunishtracks <text>^7, "
            "or pass any mono ^6sound/^7 path.".format(len(self._index), prefix))

        return minqlx.RET_STOP_ALL

    def cmd_soundpunishscan(self, player, msg, channel):
        """Re-reads the soundpacks, after adding a workshop item for instance."""
        if self._scanning:
            player.tell("^7A scan is already running.")
            return minqlx.RET_STOP_ALL

        player.tell("^7Rescanning soundpacks...")
        # Set here rather than inside the thread: two calls in the same tick
        # would both pass the check above before either thread started.
        self._scanning = True
        self.scan(player)
        return minqlx.RET_STOP_ALL

    # ====================================================================
    #                            HELPERS
    # ====================================================================

    def _resolve(self, spec):
        """A sound name or an explicit path -> (path, seconds). None if it
        doesn't resolve to anything the client could play."""
        spec = spec.strip()
        if not spec:
            return None

        entry = self._index.get(spec.lower())
        if entry:
            return entry[0], entry[1]

        # An explicit path, for anything the scan didn't reach - a sound in a
        # pack you have but haven't referenced, say. The "/" keeps a mistyped
        # name from being read as one, and PATH_RE keeps anything odd out of
        # the server command.
        if ("/" in spec and PATH_RE.match(spec)
                and not spec.lower().startswith("music/")):
            known = self._by_path.get(spec.lower())
            return known if known else (spec, UNKNOWN_LENGTH)

        return None

    # ====================================================================
    #                        SOUNDPACK DISCOVERY
    # ====================================================================

    def pk3_paths(self):
        """Every pk3 the server would load, stock and workshop alike."""
        roots, found = [], []
        for cvar in ("fs_basepath", "fs_homepath"):
            root = self.get_cvar(cvar)
            if root and root not in roots:
                roots.append(root)

        for root in roots:
            for pattern in ("baseq3/*.pk3",
                            "steamapps/workshop/content/*/*/*.pk3"):
                for path in sorted(glob.glob(os.path.join(root, pattern))):
                    if path not in found:
                        found.append(path)
        return found

    @minqlx.thread
    def scan(self, caller=None):
        """Index every usable sound in every loaded pk3.

        Runs off the main thread: reading a thousand-odd headers out of a
        962 MB pak takes about a second, which is fine in the background and
        very much not fine in a server frame.
        """
        self._scanning = True
        try:
            self._scan(caller)
        except Exception as e:
            # Without this the flag below stays set and the plugin is wedged:
            # every later scan answers "already running" and every sentence
            # answers "still reading the soundpacks", forever, with nothing
            # said to whoever asked.
            self.logger.exception("soundpunish: scan failed")
            # A rescan that dies keeps whatever the last good one built. A
            # first scan that dies would otherwise leave the plugin with no
            # sounds at all, since the fallback lives past the crash point.
            if not self._index:
                self._install_fallback()
            if caller:
                self._tell(caller.id, caller.steam_id,
                    "^1Scan failed: {}^7. See the server log.".format(type(e).__name__))
        finally:
            self._scanning = False

    def _scan(self, caller):
        started = time.time()
        found, packs, skipped, unreadable = [], {}, 0, 0

        for pk3 in self.pk3_paths():
            pack = os.path.splitext(os.path.basename(pk3))[0].lower()
            # Soundpacks only. The stock pak is 1000-odd engine sounds - weapon
            # fires, footsteps, item pickups - which nobody wants to be
            # sentenced to, and it is also where every duplicated filename
            # lives: it ships .ogg and .wav of the same sound, so half of them
            # would shadow the other half out of the name index. Skipping it
            # is what makes every remaining sound addressable by name.
            if pack in STOCK_PACKS:
                continue
            try:
                archive = zipfile.ZipFile(pk3)
            except Exception as e:
                self.logger.warning("soundpunish: can't read {}: {}".format(pk3, e))
                unreadable += 1
                continue

            try:
                entries, dropped = self._index_archive(archive, pack)
            except Exception as e:
                self.logger.warning("soundpunish: giving up on {}: {}".format(pk3, e))
                unreadable += 1
                continue
            finally:
                archive.close()

            found.extend(entries)
            skipped += dropped
            if entries:
                # Accumulate rather than assign: two pk3s in different
                # directories can share a basename, and they're one pack here.
                packs[pack] = packs.get(pack, 0) + len(entries)

        self._index, self._by_path = self._name_sounds(found)
        self._packs = packs

        if not self._index:
            self.logger.warning("soundpunish: found no usable sounds in {} pk3(s)"
                .format(len(self.pk3_paths())))
            self._install_fallback()

        packs = ", ".join("{} ({})".format(name, self._packs[name])
                          for name in sorted(self._packs)) or "none"
        summary = ("{} sound(s) in {:.1f}s from {}; {} name(s) to address them by"
                   "{}{}".format(
                       len(self._by_path), time.time() - started, packs,
                       len(self._index),
                       ", {} skipped as stereo or unreadable".format(skipped) if skipped else "",
                       ", {} pk3(s) unreadable".format(unreadable) if unreadable else ""))

        self.logger.info("soundpunish: " + summary)
        if caller:
            self._tell(caller.id, caller.steam_id, "^7" + summary)

    def _install_fallback(self):
        """Enough stock paths to stay usable when discovery gave us nothing."""
        self.logger.warning("soundpunish: falling back to {} stock path(s)"
            .format(len(FALLBACK_TRACKS)))
        self._index = {n: (p, s, "fallback") for n, (p, s) in FALLBACK_TRACKS.items()}
        self._by_path = {p.lower(): (p, s) for p, s in FALLBACK_TRACKS.values()}
        self._packs = {"fallback": len(FALLBACK_TRACKS)}

    def _index_archive(self, archive, pack):
        """Usable sounds in one open pk3, plus a count of what was rejected."""
        entries, skipped = [], 0

        for entry in archive.namelist():
            # Guarded per entry, not per archive: one unusable track should
            # cost that track and nothing else. sound_info already swallows
            # read and parse errors, so nothing below is known to throw - this
            # is for the case nobody thought of, because the alternative is
            # losing a whole pack to one bad file.
            try:
                found, rejected = self._read_entry(archive, entry, pack)
            except Exception as e:
                self.logger.warning("soundpunish: skipping an entry in {}: {}"
                    .format(pack, e))
                found, rejected = None, 1

            if found:
                entries.append(found)
            skipped += rejected

        return entries, skipped

    def _read_entry(self, archive, entry, pack):
        """One archive entry -> (sound tuple or None, 1 if rejected else 0).

        Rejected means it looked like a sound and we couldn't use it, which is
        worth counting. Anything that isn't a sound file at all doesn't count.
        """
        low = entry.lower()
        if not low.startswith("sound/") or not low.endswith(SOUND_EXT):
            return None, 0

        # An archive entry name ends up inside a server command, so it gets the
        # same allow-list as anything a player types. A crafted pk3 could
        # otherwise smuggle a newline through.
        if not PATH_RE.match(entry):
            self.logger.warning("soundpunish: skipping {} in {}, unsafe "
                "characters in the path".format(entry, pack))
            return None, 1

        info = sound_info(archive, entry)
        if not info:
            return None, 1

        channels, length = info
        # The sfx loader refuses anything that isn't mono, so a stereo file here
        # would just be silence in game.
        if channels != 1 or length <= 0:
            return None, 1

        return (entry, length, pack), 0

    @staticmethod
    def _name_sounds(found):
        """Turn (path, length, pack) tuples into addressable names.

        A bare filename is the nicest thing to type, but plenty repeat across
        directories - pak00 has a taunt.wav for every character. So every sound
        also gets a parentdir_filename name, and the bare one goes to whichever
        was seen first.
        """
        # Count and look up under the same key. Deriving the counting key from
        # the raw filename and the lookup key from the sanitised one agrees
        # only while every filename happens to be plain ASCII - one space or
        # apostrophe in a third-party pack and the whole scan dies on a
        # KeyError.
        counts = {}
        for entry in found:
            base = _name_of(entry[0])
            if base:
                counts[base] = counts.get(base, 0) + 1

        index, by_path = {}, {}
        for path, length, pack in found:
            value = (path, length, pack)
            by_path[path.lower()] = (path, length)

            parts = path.split("/")
            base = _name_of(path)
            if not base:
                continue

            if counts[base] > 1 and len(parts) > 1:
                qualified = "{}_{}".format(re.sub(r"[^a-z0-9_\-]", "", parts[-2].lower()), base)
                index.setdefault(qualified, value)
            index.setdefault(base, value)

        return index, by_path

    def _resolve_part(self, part):
        """One track name or path -> (path, length). ("", 0) for an empty part,
        None if it doesn't resolve."""
        if not part:
            return "", 0

        entry = self._index.get(part.lower())
        if entry:
            return entry[0], entry[1]

        # A raw path, e.g. from a workshop item. The "/" keeps a mistyped track
        # name from being taken for one, and the regex keeps anything odd out
        # of the server command.
        if ("/" in part and PATH_RE.match(part)
                and not part.lower().startswith("music/")):
            # If the scan saw this file we know its real length, so the loop
            # can pace itself instead of guessing.
            known = self._by_path.get(part.lower())
            return known if known else (part, UNKNOWN_LENGTH)

        return None

    def _music(self):
        """The configured music path, or "" if it's off or malformed."""
        music = self.get_cvar("qlx_soundPunishMusic").strip()
        if not music:
            return ""

        if not music.lower().startswith("music/") or not PATH_RE.match(music):
            self.logger.warning("soundpunish: ignoring qlx_soundPunishMusic '{}', it has to be a "
                "music/ path".format(music))
            return ""

        return music

    def _sentence(self, target_player, path, length, interval, minutes):
        self._targets[target_player.steam_id] = {
            "path": path,
            "length": length,
            "interval": interval,
            "music": self._music(),
            "music_interval": max(1.0, self.get_cvar("qlx_soundPunishMusicInterval", float)),
            "expires": time.time() + minutes * 60 if minutes > 0 else 0.0,
            "next": 0.0,
            "music_next": 0.0,
        }
        self._next_due = 0.0
        self._remember(target_player.steam_id)

        target = self._targets[target_player.steam_id]
        self.logger.info("sentenced {} ({}): {} {}, music {}, {}"
            .format(target_player.clean_name, target_player.steam_id, path,
                "every {:g}s".format(interval) if interval else "on repeat",
                target["music"] or "off",
                "{:g} min".format(minutes) if minutes > 0 else "indefinite"))

    @minqlx.next_frame
    def _tell(self, client_id, steam_id, message):
        """Say something to a player from a thread.

        scan() runs off the game thread, and engine-facing writes have to be
        queued back onto a frame. Half a second is long enough for the caller
        to have disconnected or for the slot to have been reused, so the
        identity is re-checked rather than a Player object being carried over.
        """
        try:
            player = self.player(client_id)
        except Exception:
            return
        if player and player.steam_id == steam_id:
            player.tell(message)

    def _fire(self, player, command, path, debug):
        """Send one sound command, and say so if anyone's watching the log."""
        minqlx.send_server_command(player.id, "{} {}".format(command, path))
        if debug:
            self.logger.info("{} -> {} ({}): {}"
                .format(command, player.id, player.steam_id, path))

    def _target(self, caller, arg):
        """Resolve a command's <id> argument, telling the caller if it's bad.

        Plugin.player() reads an int below 64 as a client slot rather than a
        SteamID, which is what we want here - but it means the range check has
        to happen too, or a stray large number silently becomes a SteamID
        lookup.
        """
        try:
            i = int(arg)
            target_player = self.player(i)
            if not (0 <= i < 64) or not target_player:
                raise ValueError
        except ValueError:
            caller.tell("Invalid ID.")
            return None
        return target_player

    def _minutes(self, caller, msg):
        """Sentence length from the command, or the configured default.
        None means the caller typed something that isn't a duration."""
        if len(msg) <= 3:
            return self.get_cvar("qlx_soundPunishDefaultDuration", float)

        try:
            minutes = float(msg[3])
            if minutes < 0:
                raise ValueError
        except ValueError:
            caller.tell("Invalid duration.")
            return None
        return minutes

    def _interval(self):
        """Forced cadence in seconds, or None for each sound's own length.

        A cadence shorter than the sounds is how s_stop is made worthless:
        re-firing faster than the clips run stacks them up.
        """
        interval = self.get_cvar("qlx_soundPunishInterval", float)
        if interval <= 0:
            return None
        if interval < MIN_INTERVAL:
            self.logger.warning("soundpunish: interval {} raised to {}, the reliable command "
                "budget won't take more".format(interval, MIN_INTERVAL))
            return MIN_INTERVAL
        return interval

    def _may_target(self, player, target_player):
        """Stops a mod from putting a track on someone above them."""
        try:
            return self.db.get_permission(target_player) <= self.db.get_permission(player)
        except Exception as e:
            self.logger.warning("soundpunish: permission check failed: {}".format(e))
            return True

    def _arm(self, target, delay):
        target["next"] = time.time() + delay
        target["music_next"] = target["next"]
        self._next_due = min(self._next_due, target["next"])

    def _silence(self, player, target):
        minqlx.send_server_command(player.id, "clearSounds")
        if target["music"]:
            minqlx.send_server_command(player.id, "stopMusic")

    @minqlx.thread
    def _forget_expired(self, steam_ids):
        """Redis cleanup for timed-out sentences, off the game frame."""
        for steam_id in steam_ids:
            # Someone may have been sentenced again between the frame and this
            # thread running, in which case their record is current - deleting
            # it would lose the new sentence on the next restart.
            if steam_id not in self._targets:
                self._forget(steam_id)

    def _release(self, steam_id, player=None, expired=False, forget=True):
        target = self._targets.pop(steam_id, None)
        if forget:
            self._forget(steam_id)
        self.logger.info("released {} ({})".format(steam_id, "expired" if expired else "pardoned"))

        if player is None or target is None:
            return

        self._silence(player, target)
        if expired and self.get_cvar("qlx_soundPunishTellVictim", bool):
            player.tell("^7Your sentence is over.")

    # ====================================================================
    #                           PERSISTENCE
    # ====================================================================
    # Sentences survive reconnects, map changes and server restarts. Stored as
    # one hash of steam_id -> JSON so we can list them without scanning the
    # keyspace.

    def _remember(self, steam_id):
        target = self._targets[steam_id]
        try:
            self.db.hset(DB_KEY, str(steam_id),
                json.dumps({k: target[k] for k in PERSISTED}))
        except Exception as e:
            self.logger.warning("soundpunish: could not persist {}: {}".format(steam_id, e))

    def _forget(self, steam_id):
        try:
            self.db.hdel(DB_KEY, str(steam_id))
        except Exception as e:
            self.logger.warning("soundpunish: could not clear {}: {}".format(steam_id, e))

    def _restore(self):
        try:
            stored = self.db.hgetall(DB_KEY)
        except Exception as e:
            self.logger.warning("soundpunish: no database, sentences won't survive a restart: {}".format(e))
            return

        now = time.time()
        for steam_id, value in stored.items():
            try:
                stored_target = json.loads(value)
                # Records written when a sentence could hold a rotation. Keep
                # the first sound; the rest of that rotation is gone.
                if "paths" in stored_target and "path" not in stored_target:
                    first = (stored_target["paths"] or [None])[0]
                    if isinstance(first, list):
                        stored_target["path"], stored_target["length"] = first[0], first[1]
                    else:
                        stored_target["path"], stored_target["length"] = first, UNKNOWN_LENGTH

                target = {k: stored_target[k] for k in PERSISTED}
                steam_id = int(steam_id)
                if not target["path"]:
                    raise ValueError("no sound")
            except (ValueError, TypeError, KeyError) as e:
                self.logger.warning("soundpunish: dropping malformed record {}: {}".format(value, e))
                self._forget(steam_id)
                continue

            if target["expires"] and now >= target["expires"]:
                self._forget(steam_id)
                continue

            target.update({"next": now + ARM_DELAY, "music_next": now + ARM_DELAY})
            self._targets[steam_id] = target
