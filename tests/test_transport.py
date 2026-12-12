import os
import ssl
import unittest
from unittest.mock import MagicMock, patch

from bmstumail.mail import HOST, SocketIMAP, imap_client


@patch.dict(os.environ, {"IMAP_SOCKET": "/tmp/test.sock"})
class TransportTest(unittest.TestCase):
    def test_use_own_tls(self):
        with patch("bmstumail.mail.SocketIMAP") as client:
            imap_client(8)
            ctx = client.call_args.kwargs["ssl_context"]
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertEqual(client.call_args.args, (HOST, 993))

    def test_verify_university_hostname(self):
        client = object.__new__(SocketIMAP)
        client.ssl_context = MagicMock()
        with patch("bmstumail.mail.socket.socket") as factory:
            stream = factory.return_value
            client._create_socket(9)
            stream.settimeout.assert_called_once_with(9)
            stream.connect.assert_called_once_with("/tmp/test.sock")
            client.ssl_context.wrap_socket.assert_called_once_with(
                stream, server_hostname="student.bmstu.ru"
            )
            client.ssl_context.wrap_socket.side_effect = ssl.SSLCertVerificationError()
            with self.assertRaises(ssl.SSLCertVerificationError):
                client._create_socket(9)
            stream.close.assert_called_once()
