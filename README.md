# soundpunish

A [minqlx](https://github.com/MinoMino/minqlx) plugin that sentences a Quake Live player to a private, looping soundtrack.
Only they hear it, it survives reconnects and map changes, and the only lasting way out is to mute the game.

```
!soundpunish 3 scatman 10   # player 3, scatman, ten minutes
!unsoundpunish 3            # or let it expire
```

## Install

It needs Python 3.8+, which is what minqlx embeds.

**1. Copy soundpunish.py into your plugins directory** — `qlx_pluginsPath`, which defaults
to `minqlx-plugins/` next to the server binary:

```bash
cp soundpunish.py /path/to/qlds/minqlx-plugins/
```

**2. Load it.** Immediately, with no restart (needs `plugin_manager`, and the command is permission 5):

```
!load soundpunish
```

and add it to `server.cfg` so it comes back after a restart:

```
set qlx_plugins "..., soundpunish"
```

**3. Grant permission.** Every command is level 3. `qlx_owner` already has 5.

```
!setperm <id> 3
```

Confirm with `Loaded plugin 'soundpunish'` in the server log, then `!soundpunishtracks` in game.

### Notes

- **The music channel is on by default.** `qlx_soundPunishMusic` ships as
  `music/sonic1.ogg`, so a sentence drives the sfx *and* music channels and the
  victim has to zero both cvars. Set it empty for sfx only.
- **Redis is optional but assumed.** minqlx defaults to Redis on `127.0.0.1`, so
  if you run any stock plugins it's already there and sentences survive
  restarts. If it isn't reachable the plugin logs a warning and runs without
  persistence — easy to miss, so check the log once.
- **The default is `scatman`**, which lives in the workshop pack below. On a
  server without it, set `qlx_soundPunishTrack` to something the scan actually
  found - `!soundpunishtracks` lists the packs.
- **No command collisions** with the stock plugin set, or with BarelyMiSSeD's
  `myFun.py` — that one strips commands named exactly `sound` from every other
  loaded plugin, and none of these are.

## Commands

All require permission 3.

| Command | Does |
|---|---|
| `!soundpunish <id> [sound] [minutes]` | Start. Sound defaults to `qlx_soundPunishTrack`, minutes to `qlx_soundPunishDefaultDuration` (0 = indefinite) |
| `!unsoundpunish <id>` / `!pardon <id>` | Stop, and forget it |
| `!unsoundpunish all` | Stop for everyone |
| `!soundpunishes` | Who's serving, on what, how long left |
| `!soundpunishtracks [search]` | Lists packs, or searches the indexed sounds |
| `!soundpunishscan` | Re-reads the soundpacks and reports the result (permission 5) |

`!unsoundpunish` is the clean stop: it sends `clearSounds` + `stopMusic` and
deletes the redis record.
Note that **unloading the plugin is not the same thing** — it silences anyone currently serving, but the sentence stays in redis and resumes when the plugin loads again.
That's deliberate; sentences are meant to survive restarts.

## Cvars

| Cvar | Default | Meaning |
|---|---|---|
| `qlx_soundPunishTrack` | `scatman` | Sound used when the command doesn't name one |
| `qlx_soundPunishInterval` | `0` | `0` = every sound plays for its own length. Anything else forces that cadence in seconds |
| `qlx_soundPunishMusic` | `music/sonic1.ogg` | Background track, on the separate `s_musicvolume` channel. Empty disables |
| `qlx_soundPunishMusicInterval` | `20` | Re-send period. The engine loops music by itself; this only recovers from an `s_stop` |
| `qlx_soundPunishDefaultDuration` | `0` | Minutes; `0` = until pardoned |
| `qlx_soundPunishTellVictim` | `1` | Tell them they've been sentenced. Never tells them how to stop it |
| `qlx_soundPunishAnnounce` | `1` | Announce in chat rather than only to the caller |
| `qlx_soundPunishDebug` | `0` | Log every trigger. Useful when debugging, far too noisy for a live server |

## Sounds

At load the plugin reads the **soundpacks** — anything under
`steamapps/workshop/content/`, plus any pk3 you dropped in `baseq3/` yourself —
and indexes each file under `sound/`, taking its real length and channel count
from the file's own header. Two packs is about 500 sounds in half a second, off
the main thread.

**The stock `pak00` is deliberately skipped.** It's a thousand engine sounds
nobody wants to be sentenced to, and it ships `.ogg` and `.wav` of the same
sound, so half of them would shadow the other half out of the name index.
Skipping it is what makes every indexed sound addressable by name, with none
left reachable only by path.

Two things fall out of reading the headers rather than keeping a table:

- **Length is exact**, so each sound can be followed by the next after precisely its own duration.
- **Stereo files are dropped**, because the sfx loader refuses them and they would be silence in game.

A sentence is **one sound**. Name it by its filename, or give an explicit path
for anything the scan didn't reach:

```
!soundpunish 3 scatman
!soundpunish 3 sound/funnysounds/NyanCat.ogg
```

Where a filename repeats across packs, each also gets a `parentdir_filename`
name, so `funnysounds_haha` and `westcoastcrew_haha` both work while the bare
`haha` goes to whichever pack was scanned first.

`!soundpunishtracks <text>` searches the index; with no argument it lists the packs.
`!soundpunishscan` re-reads them after you add a workshop item, and reports what
it found straight back to you.

A path the scan never saw is assumed to be 15s, so set `qlx_soundPunishInterval` if that's wrong.

## Custom sounds

Files that aren't in a stock install reach clients **only** through Steam Workshop.

Package a **mono 22 kHz** ogg or wav into a workshop item, then reference it with the `workshop` plugin (`qlx_workshopReferences`),
which publishes it into the configstring for connecting clients.
Item `620087103` is where the default `scatman` comes from.

Once the item is on the server, `!soundpunishscan` picks up its sounds without a restart.

## Development

Needs [uv](https://docs.astral.sh/uv/), [just](https://just.systems), and Docker for the test server.

`uv sync` fetches the interpreter; there is nothing else to install.

```bash
uv sync          # pulls CPython 3.8, no dependencies to resolve
just             # list every task
just ci          # what you run before pushing: compile + 116 checks
```

| Task | Does |
|---|---|
| `just test` | The 116-check suite |
| `just check` | Byte-compile the plugin and the suite |
| `just compat` | Assert the source still parses as Python 3.8 |
| `just up` | Start the test server and redis |
| `just down` / `just nuke` | Stop; `nuke` also wipes redis and every live sentence |
| `just restart` | Restart the server |
| `just logs` | Follow the server log |
| `just scan` | What the last soundpack scan found |
| `just errors` | Recent warnings and tracebacks |
| `just sentences` | Sentences currently stored in redis |
| `just forget <steamid>` | Clear one stored sentence from outside the game |
| `just grant <steamid>` | Give a second account permission 5 |
| `just install <qlds_path>` | Copy the plugin into a server's `minqlx-plugins/` |

### The edit loop

`docker/docker-compose.yaml` bind-mounts `soundpunish.py` into the server, so the loop is edit,
then `!reload soundpunish` in game. 

Before `just up` will do anything, put your SteamID64 in `docker/.env` — the
compose file reads `${STEAM_ID}` and the recipe refuses to start without it,
because the symptom otherwise is a server where every command is silently
ignored:

```bash
echo 'STEAM_ID=7656...' > docker/.env
```

Set `QL_IMAGE` to reuse a ql-docker image you already have and skip the ~1.1 GB pull:

```bash
QL_IMAGE=my-quakelive-image just up
```

`docker/README.md` has the manual test procedure — what to try in game, and the escape-hatch matrix worth walking through after any change to the loop.

## Review
Use this AI review guide: https://github.com/dngrtech/minqlx-plugin-review/blob/main/minqlx-plugin-review/SKILL.md.

Thanks [Doomsday](https://github.com/D00MSDAYDEVICE), [rage](https://github.com/dngrtech) 