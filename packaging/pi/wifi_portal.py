"""Single-radio Wi-Fi provisioning for NetworkManager on Raspberry Pi OS."""
import contextlib
import html
import ipaddress
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

import dbus

NM = 'org.freedesktop.NetworkManager'
ROOT = '/org/freedesktop/NetworkManager'
WIFI = '802-11-wireless'
SEC = WIFI + '-security'
IFACE = os.getenv('WIFI_INTERFACE', 'wlan0')
IP = '10.42.73.1'
URL = f'http://{IP}/'
AP_NAME = 'LSF-Setup-' + socket.gethostname()[:20]
AP_UUID = '06b80d32-f796-4b02-9d91-4bc8e3f55120'
KEY = Path('/var/lib/lsf-wifi/password')


class Network:
    def __init__(self):
        self.bus = dbus.SystemBus()
        self.manager = self.interface(ROOT, '')
        self.settings = self.interface(ROOT + '/Settings', '.Settings')
        self.device = self.manager.GetDeviceByIpIface(IFACE)
        self.radio = self.interface(self.device, '.Device.Wireless')

    def interface(self, path, suffix):
        return dbus.Interface(self.bus.get_object(NM, path), NM + suffix)

    def prop(self, path, suffix, name):
        return self.bus.get_object(NM, path).Get(NM + suffix, name,
                                                dbus_interface=dbus.PROPERTIES_IFACE)

    def disconnected(self):
        # Do not interrupt association, DHCP, disabled radios or an active connection.
        return self.prop(self.device, '.Device', 'State') in (30, 120)

    def scan(self):
        with contextlib.suppress(dbus.DBusException):
            self.radio.RequestScan(dbus.Dictionary({}, signature='sv'))
            time.sleep(4)
        networks = {}
        for path in self.radio.GetAccessPoints():
            try:
                ap = self.bus.get_object(NM, path).GetAll(
                    NM + '.AccessPoint', dbus_interface=dbus.PROPERTIES_IFACE)
                name = bytes(ap['Ssid']).decode('utf-8')
                if not name or name == AP_NAME or '\0' in name:
                    continue
                # NM_802_11_AP_SEC_KEY_MGMT_PSK. Exclude WEP, enterprise and SAE-only.
                if (ap['RsnFlags'] | ap['WpaFlags']) & 0x100:
                    networks[name] = True
                elif not (ap['Flags'] & 1 or ap['RsnFlags'] or ap['WpaFlags']):
                    networks.setdefault(name, False)
            except (UnicodeError, dbus.DBusException):
                continue
        return sorted(networks.items())

    @contextlib.contextmanager
    def connect(self, name, password, hotspot=False):
        profile = {
            'connection': {'type': WIFI, 'id': name, 'uuid': AP_UUID if hotspot else str(uuid.uuid4()),
                           'autoconnect': not hotspot},
            WIFI: {'ssid': dbus.ByteArray(name.encode()),
                   'mode': 'ap' if hotspot else 'infrastructure'},
            'ipv4': {'method': 'auto'},
            'ipv6': {'method': 'disabled' if hotspot else 'auto'},
        }
        if hotspot:
            profile[WIFI]['band'] = 'bg'
            profile['ipv4'] = {'method': 'manual', 'never-default': True,
                               'address-data': dbus.Array([{'address': IP,
                                   'prefix': dbus.UInt32(24)}], signature='a{sv}')}
        if password:
            profile[SEC] = {'key-mgmt': 'wpa-psk', 'psk': password}
            if hotspot:
                profile[SEC]['proto'] = dbus.Array(['rsn'], signature='s')
        path = self.settings.AddConnectionUnsaved(profile)
        conn = self.interface(path, '.Settings.Connection')
        saved = False
        try:
            active = self.manager.ActivateConnection(path, self.device, '/')
            for _ in range(45):
                state = self.prop(active, '.Connection.Active', 'State')
                if state == 2:
                    if not hotspot:
                        conn.Save()
                        saved = True
                    yield active
                    return
                if state >= 3:
                    break
                time.sleep(1)
            raise TimeoutError
        finally:
            if not saved:
                with contextlib.suppress(dbus.DBusException):
                    conn.Delete()


def selection(data, token, networks):
    fields = parse_qs(data.decode('ascii'), strict_parsing=True, errors='strict', max_num_fields=3)
    if fields.get('token') != [token]:
        raise ValueError
    index = int(fields.get('network', ['-1'])[0])
    if not 0 <= index < len(networks):
        raise ValueError
    name, protected = networks[index]
    password = fields.get('password', [''])[0] if protected else ''
    if protected and not (8 <= len(password.encode()) <= 63 and '\0' not in password):
        raise ValueError
    return name, password


class Portal(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log request data.

    def reply(self, body, status=200):
        data = ("""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>LSF Wi-Fi</title><style>
body{background:#07150e;color:#a6ffc1;font:17px monospace;max-width:26em;margin:8vh auto;padding:1em}
input,select,button{box-sizing:border-box;width:100%;padding:.8em;margin:.6em 0 1.2em;font:inherit}
button{background:#85ffab;border:0}</style><h2>LSF / WI-FI SETUP</h2>""" + body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get('Host') not in (IP, IP + ':80') or self.path != '/':
            self.send_response(302)
            self.send_header('Location', URL)
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return
        options = ''.join(f'<option value="{i}">{html.escape(name)} ({ "WPA" if secure else "open" })</option>'
                          for i, (name, secure) in enumerate(self.server.networks))
        self.reply(f"""<form method=post action="/connect">
<input type=hidden name=token value="{self.server.token}">
<label>Network<select name=network required><option value="">Select Wi-Fi</option>{options}</select></label>
<label>Password (blank for open networks)<input type=password name=password maxlength=63 autocomplete=off></label>
<button>Connect</button></form>
Setup Wi-Fi disconnects during connection. Rejoin it if the connection fails.
The list refreshes when the hotspot restarts in up to five minutes.""")

    def do_POST(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if (self.path != '/connect' or self.headers.get('Host') not in (IP, IP + ':80')
                    or self.headers.get('Origin', URL.rstrip('/')) != URL.rstrip('/')
                    or self.headers.get_content_type() != 'application/x-www-form-urlencoded'
                    or not 0 < length <= 2048):
                raise ValueError
            choice = selection(self.rfile.read(length), self.server.token, self.server.networks)
        except ValueError:
            self.reply('Invalid selection or password. <a href="/">Try again</a>', 400)
            return
        self.reply('Connecting. If setup Wi-Fi returns, rejoin and try again.')
        self.server.choice = choice


class SetupServer(HTTPServer):
    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, IFACE.encode()+b'\0')
        super().server_bind()

    def verify_request(self, request, client_address):
        request.settimeout(4)
        return ipaddress.ip_address(client_address[0]) in ipaddress.ip_network(IP+'/24', strict=False)


def serve(net, active, networks):
    with SetupServer((IP, 80), Portal) as server:
        server.token = secrets.token_hex(24)
        server.networks = networks
        server.choice = None
        server.timeout = 2
        dns = subprocess.Popen(['/usr/sbin/dnsmasq', '--keep-in-foreground', '--conf-file=/dev/null',
            '--bind-interfaces', '--except-interface=lo', '--interface='+IFACE,
            '--no-resolv', '--no-hosts', '--address=/#/'+IP,
            '--dhcp-range=10.42.73.10,10.42.73.80,255.255.255.0,5m',
            '--dhcp-leasefile=/run/lsf-wifi/leases', '--dhcp-option=3,'+IP, '--dhcp-option=6,'+IP])
        try:
            deadline = time.monotonic()+300
            while time.monotonic() < deadline and net.prop(net.device, '.Device', 'ActiveConnection') == active:
                if dns.poll() is not None:
                    raise RuntimeError('dnsmasq failed')
                server.handle_request()
                if server.choice:
                    time.sleep(1)
                    return server.choice
        finally:
            dns.terminate()
            dns.wait()


def stop(*_):
    raise SystemExit


def main():
    signal.signal(signal.SIGTERM, stop)
    net = Network()
    # Recover a temporary AP left by a previous interrupted process.
    for path in net.settings.ListConnections():
        conn = net.interface(path, '.Settings.Connection')
        if (conn.GetSettings()['connection']['uuid'] == AP_UUID
                and net.prop(path, '.Settings.Connection', 'Unsaved')):
            conn.Delete()
    password = KEY.read_text().strip()
    if not 12 <= len(password) <= 63:
        raise ValueError('Invalid setup key')
    while True:
        while not net.disconnected():
            time.sleep(5)
        time.sleep(35)  # Give saved profiles priority, including after an AP timeout.
        if not net.disconnected():
            continue
        networks = net.scan()
        if not net.disconnected():
            continue
        with net.connect(AP_NAME, password, hotspot=True) as active:
            choice = serve(net, active, networks)
        if choice:
            try:
                with net.connect(*choice):
                    print('Wi-Fi connected', flush=True)
            except (dbus.DBusException, TimeoutError):
                print('Connection failed, returning to setup', flush=True)
            finally:
                del choice


if __name__ == '__main__':
    main()
