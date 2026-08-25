# soundpunish dev tasks.  `just` on its own lists them.

# The image the test server runs. Override to reuse one you already built and
# skip a ~1.1 GB pull:  QL_IMAGE=my-quakelive-image just up
export QL_IMAGE := env_var_or_default("QL_IMAGE", "jamesla/quakelive:latest")

# -p is not optional here. Pointing -f at docker/ makes compose name the project
# after that directory, so containers and volumes would all be namespaced
# "docker" and collide with any other project doing the same thing.
compose := "docker compose -p soundpunish -f docker/docker-compose.yaml"
service := "soundpunish-test"

# List the tasks
default:
    @just --list --unsorted

# ---------------------------------------------------------------- code

# Run the test suite (116 checks, no dependencies)
test:
    uv run tests/test_soundpunish.py

# Byte-compile against the interpreter minqlx embeds
check:
    uv run python -m py_compile soundpunish.py tests/test_soundpunish.py
    @echo "compiles on $(uv run python --version)"

# test + check, what CI would run
ci: check test

# .python-version pins 3.8 so `just test` already proves this, but the check is
# quick and states the constraint out loud.

# Confirm the source stays inside Python 3.8, which is what minqlx embeds
compat:
    @uv run python -c "import ast; ast.parse(open('soundpunish.py').read(), feature_version=(3, 8)); print('soundpunish.py parses as Python 3.8')"

# ---------------------------------------------------------------- server

# Start the test server and redis
up: _check-steamid
    {{compose}} up -d
    @echo "server on 27963/udp - /connect 127.0.0.1:27963"

# Stop them, keeping redis data (live sentences survive)
down:
    {{compose}} down

# Stop them and wipe redis, clearing every live sentence
nuke:
    {{compose}} down -v

# Needed after renaming the plugin file or class: !reload can't do those,
# because the old module is already loaded under the old name.

# Restart the server
restart:
    {{compose}} restart {{service}}

# Follow the server log
logs:
    {{compose}} logs -f {{service}}

# What the last soundpack scan found
scan:
    @{{compose}} logs {{service}} 2>&1 | grep -i "soundpunish:" | tail -5

# Anything that went wrong
errors:
    @{{compose}} logs {{service}} 2>&1 | grep -iE "traceback|error|warning" | tail -20 || echo "clean"

# Is it up?
status:
    @{{compose}} ps

# ---------------------------------------------------------------- state

# Sentences currently stored in redis
sentences:
    @{{compose}} exec -T redis redis-cli hgetall minqlx:soundpunish || true

# Clear one player's stored sentence without being in game
forget steam_id:
    {{compose}} exec -T redis redis-cli hdel minqlx:soundpunish {{steam_id}}

# qlx_owner holds exactly one ID and short-circuits before the database is
# consulted, so a second admin has to be granted here instead.

# Grant a second account permission 5
grant steam_id:
    {{compose}} exec -T redis redis-cli set minqlx:players:{{steam_id}}:permission 5

# ---------------------------------------------------------------- install

# Copy the plugin into a server's minqlx-plugins directory
install qlds_path:
    cp soundpunish.py {{qlds_path}}/minqlx-plugins/soundpunish.py
    @echo "installed - now add soundpunish to qlx_plugins, then !load soundpunish"

# ---------------------------------------------------------------- internal

# The placeholder in docker-compose.yaml is easy to miss, and the symptom is a
# server where every command is silently ignored rather than an error.
_check-steamid:
    #!/usr/bin/env sh
    # Check the resolved config, not the file: the file carries the placeholder
    # as a default, and docker/.env is what's meant to override it.
    if {{compose}} config 2>/dev/null | grep -q YOUR_STEAM_ID_HERE; then
        echo "No SteamID64 set, so you would connect with permission 0 and"
        echo "every command would be silently ignored - which looks exactly"
        echo "like a broken plugin."
        echo
        echo "  echo 'STEAM_ID=7656...' > docker/.env"
        echo
        exit 1
    fi
