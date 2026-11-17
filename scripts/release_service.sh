#!/bin/sh
# Restart or stop one operating service through launchd for the release agent.
set -eu

action=${1:?usage: release_service.sh restart|stop LABEL PLIST}
label=${2:?Specify the launchd label}
plist=${3:?Specify the installed launchd property list}
domain="gui/$(id -u)"

case "$action" in
    restart)
        # Load the job if a fence or reboot left it unloaded, then replace the process.
        launchctl print "$domain/$label" >/dev/null 2>&1 ||
            launchctl bootstrap "$domain" "$plist"
        launchctl kickstart -k "$domain/$label"
        ;;
    stop)
        # Unload so KeepAlive does not restart a fenced writer.
        if launchctl print "$domain/$label" >/dev/null 2>&1; then
            launchctl bootout "$domain/$label"
        fi
        ;;
    *) exit 2 ;;
esac
