# Test server

A throwaway Quake Live dedicated server with the plugin bind-mounted, for
trying things by hand. Built on [ql-docker](https://github.com/jamesla/ql-docker).

## Before you start

Put your SteamID64 in two places in `docker-compose.yaml` — `ACCESS` and
`qlx_owner`. The second is the one that actually matters: `qlx_owner` is what
grants minqlx permission 5, and every `soundpunish` command needs level 3. Get
this wrong and the commands are silently ignored, which looks exactly like a
broken plugin.

## Run

```bash
just up
just logs        # watch for "Loaded plugin 'soundpunish'"
```

Use the recipes rather than raw `docker compose`. They pin the project name
with `-p soundpunish`; without it compose names the project after this
directory, so you would end up with a second, parallel set of containers all
namespaced `docker`.

The first run pulls `jamesla/quakelive:latest`, roughly 1.1 GB compressed — the
QL server ships the full `pak00.pk3`. 

If you already have a ql-docker image built locally, skip the download:

```bash
QL_IMAGE=my-quakelive-image just up
```

Then, in Quake Live:

```
/connect 127.0.0.1:27963
```

`sv_strictAuth 0` is set, so a LAN connect works without Steam auth round-trips.
Ports are 27963 (game), 28963 (rcon) and 6380 (redis) rather than the defaults,
because a Quake Live client running on the same box already holds 27960.

## What to check

You're client 0 if you're alone; `!id` lists everyone.

```
!soundpunishtracks          # the packs that were indexed
!soundpunishtracks nyan     # search for a sound
!soundpunish 0              # default: scatman + music
```

Then work through the escape hatches in your own console:

| Try | Expected |
|---|---|
| `/s_stop` | Silence until the next trigger — one sound's length by default, or `qlx_soundPunishInterval` if you've forced a cadence |
| `/snd_restart` | Same, plus a hitch while sounds re-decode |
| `/s_volume 0` | Sfx gone. Music keeps playing |
| `/s_musicvolume 0` | Now fully silent — both had to be surrendered |
| `/s_volume 1` | Still going; nothing was ever "used up" |

Worth exercising too:

```
!soundpunish 0 scatman 1      # one-minute sentence, auto-pardons
!soundpunish 0 yousuck,taunt  # rotation, each played to its own length
!soundpunish 0 funnysounds    # shuffled rotation from the whole pack
!soundpunishes                # who's serving, and how long is left
!unsoundpunish 0              # clearSounds + stopMusic
```

Persistence is the part unit tests can only simulate: sentence someone,
disconnect, reconnect — it should resume after ~3s. Same across `just restart`,
since the sentence lives in redis.

From outside the game, `just sentences` shows what's stored, `just forget <id>`
clears one, and `just grant <id>` gives a second account permission 5 —
`qlx_owner` holds only one ID, so any other admin has to come from the database.

## Iterating

The plugin is bind-mounted, so:

```bash
# edit ../soundpunish.py, then in game:
!reload soundpunish
```

`plugin_manager` is loaded for this. Tracebacks land in `just logs`.
A rename of the plugin file or class needs a real restart, not a reload.

`qlx_soundPunishDebug` is `1` here, so the log narrates every trigger:

```
[minqlx.soundpunish._sentence] INFO: soundpunish: sentenced you (7656...):
    1 sound(s) back to back, music music/sonic1.ogg, indefinite
[minqlx.soundpunish._fire] INFO: playSound -> 0 (7656...): sound/funnysounds/Scatman.ogg
```

That's how you tell "the loop is running and they've muted" apart from "the loop
isn't running". Leave it `0` on a real server — one line per second per victim.

## Stop

```bash
just down        # keeps redis, so live sentences survive
just nuke        # also wipes redis, clearing every live sentence
```
