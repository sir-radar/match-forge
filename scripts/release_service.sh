#!/bin/sh
# Restart or stop one operating service through launchd for the release agent.
set -eu

action=${1:?usage: release_service.sh restart|stop LABEL PLIST}
label=${2:?Specify the launchd label}
plist=${3:?Specify the installed launchd property list}
domain="gui/$(id -u)"
# launchctl bootout returns before launchd has removed the job; a bootstrap in
# that window fails with "Input/output error" (seen after a migration fence,
# 22 Nov 2026). Wait for the removal and retry the bootstrap, briefly.
attempts=${MATCHFORGE_LAUNCHD_ATTEMPTS:-80}
poll=${MATCHFORGE_LAUNCHD_POLL_SECONDS:-0.25}

loaded() {
    launchctl print "$domain/$label" >/dev/null 2>&1
}

case "$action" in
    restart)
        # Load the job if a fence or reboot left it unloaded, then replace the process.
        tries=0
        until loaded || launchctl bootstrap "$domain" "$plist" 2>/dev/null; do
            tries=$((tries + 1))
            if [ "$tries" -ge "$attempts" ]; then
                launchctl bootstrap "$domain" "$plist"
                break
            fi
            sleep "$poll"
        done
        launchctl kickstart -k "$domain/$label"
        ;;
    stop)
        # Unload so KeepAlive does not restart a fenced writer.
        if loaded; then
            launchctl bootout "$domain/$label"
        fi
        tries=0
        while loaded && [ "$tries" -lt "$attempts" ]; do
            tries=$((tries + 1))
            sleep "$poll"
        done
        ;;
    *) exit 2 ;;
esac
