#!/usr/bin/env bash
# Run on a Raspberry Pi with NetworkManager and dnsmasq-base.
set -euo pipefail
cd "$(dirname "$0")"
[[ $EUID == 0 ]] || { echo "Run with sudo" >&2; exit 1; }
systemctl is-active --quiet NetworkManager
/usr/bin/python3 -I -c 'import dbus'
test -x /usr/sbin/dnsmasq
test "$(LC_ALL=C nmcli -g WIFI-PROPERTIES.AP device show wlan0)" = yes
install -d -m700 /var/lib/lsf-wifi
umask 077
if [[ ! -e /var/lib/lsf-wifi/password ]]; then
    /usr/bin/python3 -I -c 'import secrets; print(secrets.token_hex(10))' > /var/lib/lsf-wifi/password
fi
install -D -m644 wifi_portal.py /usr/local/lib/lsf-wifi/wifi_portal.py
install -m644 lsf-wifi.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now lsf-wifi.service
echo 'Read the setup password locally with sudo cat /var/lib/lsf-wifi/password'
