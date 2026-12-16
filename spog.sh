#!/bin/sh
# Usage: ./spog.sh [start|stop|restart|status|install|uninstall]
# "start" is the default. It starts the server if needed, then opens the page.
# "install" makes a launchd agent, so the server starts at login and restarts if it stops.

cd "$(dirname "$0")" || exit 1

CONFIG_DIR="$HOME/.config/spog"
LOG="$CONFIG_DIR/spog.log"
PORT="${SPOG_PORT:-$(python3 -c 'from spog.store import Store; print(Store().config["port"])')}"
URL="http://127.0.0.1:$PORT"
LABEL="local.spog"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

server_pid() { lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null | head -1; }
installed() { [ -f "$PLIST" ]; }
loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

wait_for_server() {
    tries=0
    until [ -n "$(server_pid)" ]; do
        tries=$((tries + 1))
        if [ "$tries" -gt 50 ]; then
            echo "SPOG did not start. See $LOG" >&2
            exit 1
        fi
        sleep 0.1
    done
}

run_server() {
    if [ -n "$(server_pid)" ]; then
        echo "SPOG is already running at $URL"
    elif installed; then
        loaded || launchctl bootstrap "$DOMAIN" "$PLIST"
        wait_for_server
        echo "SPOG started by launchd at $URL (log: $LOG)"
    else
        mkdir -p "$CONFIG_DIR"
        SPOG_PORT="$PORT" nohup python3 -m spog >"$LOG" 2>&1 &
        wait_for_server
        echo "SPOG started at $URL (log: $LOG)"
    fi
}

stop() {
    pid="$(server_pid)"
    if [ -z "$pid" ]; then
        echo "SPOG is not running"
        return
    fi
    # launchd restarts a killed agent, so unload the agent instead.
    if loaded; then launchctl bootout "$DOMAIN/$LABEL"; else kill "$pid"; fi
    while [ -n "$(server_pid)" ]; do sleep 0.1; done
    echo "SPOG stopped"
}

write_plist() {
    # launchd gives a very short PATH. SPOG and its plugins need python3, tmux and other tools from the current one.
    cat >"$1" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array><string>$(command -v python3)</string><string>-m</string><string>spog</string></array>
    <key>WorkingDirectory</key><string>$(pwd)</string>
    <key>EnvironmentVariables</key>
    <dict><key>PATH</key><string>$PATH</string><key>SPOG_PORT</key><string>$PORT</string></dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>StandardOutPath</key><string>$LOG</string>
    <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PLIST_END
}

install() {
    mkdir -p "$CONFIG_DIR" "$(dirname "$PLIST")"
    stop >/dev/null
    write_plist "$PLIST"
    loaded || launchctl bootstrap "$DOMAIN" "$PLIST"
    wait_for_server
    echo "SPOG is installed as a launchd agent. It starts at login and runs at $URL"
}

uninstall() {
    if ! installed; then
        echo "SPOG is not installed as a launchd agent"
        return
    fi
    loaded && launchctl bootout "$DOMAIN/$LABEL"
    rm "$PLIST"
    echo "SPOG launchd agent removed"
}

case "${1:-start}" in
    start) run_server; open "$URL" ;;
    stop) stop ;;
    restart) stop; run_server; open "$URL" ;;
    status)
        if [ -n "$(server_pid)" ]; then echo "SPOG is running at $URL"; else echo "SPOG is not running"; fi
        if installed; then echo "launchd agent: installed"; else echo "launchd agent: not installed"; fi
        ;;
    install) install ;;
    uninstall) uninstall ;;
    print-plist) write_plist /dev/stdout ;;
    *)
        echo "Usage: $0 [start|stop|restart|status|install|uninstall]" >&2
        exit 2
        ;;
esac
