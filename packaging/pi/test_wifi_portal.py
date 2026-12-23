from contextlib import closing
import threading
import unittest
from http.client import HTTPConnection
from http.server import HTTPServer
from unittest.mock import Mock
from urllib.parse import urlencode

import dbus
import wifi_portal as wifi


class TestPortal(unittest.TestCase):
    def test_requests(self):
        with HTTPServer(('127.0.0.1', 0), wifi.Portal) as server:
            server.networks = [('<lab>', True)]
            server.token = 'test'
            server.choice = None

            def request(method, host, data=None):
                with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                    worker = threading.Thread(target=server.handle_request)
                    worker.start()
                    client.request(method, '/connect' if data else '/', data,
                                   {'Host': host, 'Content-Type': 'application/x-www-form-urlencoded'})
                    response = client.getresponse()
                    worker.join()
                    return response.status, response.getheader('Location'), response.read()

            self.assertEqual(request('GET', 'probe.test')[:2], (302, wifi.URL))
            self.assertIn(b'&lt;lab&gt;', request('GET', wifi.IP)[2])
            for token, index, pwd in [('bad', 0, 'abcdefgh'), ('test', -1, 'abcdefgh'), ('test', 0, 'short')]:
                data = urlencode(dict(token=token, network=index, password=pwd))
                self.assertEqual(request('POST', wifi.IP, data)[0], 400)
                self.assertIsNone(server.choice)
            data = urlencode(dict(token='test', network=0, password='a+b&cdef'))
            self.assertEqual(request('POST', wifi.IP, data)[0], 200)
            self.assertEqual(server.choice, ('<lab>', 'a+b&cdef'))

    def test_profile_lifetime(self):
        for state, hotspot in [(2, True), (2, False), (4, False)]:
            net = Mock()
            net.prop.return_value = state
            profile = net.interface.return_value
            try:
                with wifi.Network.connect(net, 'Lab', 'testpassword', hotspot):
                    self.assertEqual(state, 2)
            except TimeoutError:
                self.assertEqual(state, 4)
            msg = dbus.lowlevel.SignalMessage('/test', 'local.test', 'Example')
            msg.append(net.settings.AddConnectionUnsaved.call_args.args[0], signature='a{sa{sv}}')
            self.assertEqual(profile.Save.called, state == 2 and not hotspot)
            self.assertEqual(profile.Delete.called, state != 2 or hotspot)
