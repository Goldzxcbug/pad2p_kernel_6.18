#!/system/bin/sh
# Start ColorOS's stock oplusHmbirdBpfManager service through init on Linux 6.18.
# Using ctl.start preserves init's socket (/dev/socket/HmbirdBpfManager), capabilities,
# and SELinux domain defined in /system_ext/etc/init/oplusHmbirdBpfManager.rc.

MODDIR=${0%/*}
LOG="$MODDIR/hmbird_618.log"

log_msg() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"
}

# Wait for boot completion (up to 120s)
i=0
while [ "$(getprop sys.boot_completed)" != "1" ] && [ "$i" -lt 120 ]; do
    sleep 1
    i=$((i + 1))
done

kver=$(getprop ro.kernel.version)
enable=$(getprop sys.oplus.hmbird.manager.enable)

if [ "$kver" != "6.18" ]; then
    log_msg "skip: ro.kernel.version=$kver (not 6.18)"
    exit 0
fi

if [ ! -e /sys/kernel/sched_ext/state ] || [ ! -e /proc/oplus_hmbird/summary ]; then
    log_msg "skip: sched_ext or /proc/oplus_hmbird missing"
    exit 0
fi

if [ "$enable" = "0" ]; then
    log_msg "skip: sys.oplus.hmbird.manager.enable=0"
    exit 0
fi

# Optional plugin version override: create $MODDIR/plugin_version with "1" or "2".
if [ -f "$MODDIR/plugin_version" ]; then
    ver=$(tr -dc '12' < "$MODDIR/plugin_version" | head -c 1)
    if [ "$ver" = "1" ] || [ "$ver" = "2" ]; then
        setprop persist.sys.oplus.hmbird.force_version true
        setprop persist.sys.oplus.hmbird.force_version_num "$ver"
        log_msg "forced plugin version=$ver"
    fi
fi

# Reset crash counter guard only if service has not started yet in this boot
if ! pidof oplusHmbirdBpfManager >/dev/null 2>&1; then
    setprop ctl.start oplusHmbirdBpfManager
    sleep 2
    pid=$(pidof oplusHmbirdBpfManager 2>/dev/null)
    log_msg "started oplusHmbirdBpfManager pid=${pid:-none} scx=$(cat /sys/kernel/sched_ext/state 2>/dev/null)"
else
    log_msg "already running pid=$(pidof oplusHmbirdBpfManager)"
fi
