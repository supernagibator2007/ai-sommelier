import unittest
from unittest.mock import patch, Mock
import requests
from pipeline import parser


class PaceTests(unittest.TestCase):
    def setUp(self):
        self.clock = 10.0
        self.session = Mock()
        for change in (patch.object(parser, 'pace', parser.Pace()),
                       patch.object(parser._local, 'session', self.session, create=True),
                       patch.object(parser.time, 'monotonic', lambda: self.clock),
                       patch.object(parser.time, 'sleep', self.sleep)):
            change.start()
            self.addCleanup(change.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def response(self, code, headers=None):
        response = requests.Response()
        response.status_code = code
        response.headers.update(headers or {})
        response._content = b'ok'
        return response

    def test_limit_and_recovery(self):
        self.session.get.side_effect = [self.response(429, {'Retry-After':'7'}), self.response(200)]
        self.assertEqual(parser.get(parser.BASE, str), 'ok')
        self.assertGreaterEqual(self.clock, 17)
        self.assertEqual(parser.pace.delay, .1)
        for _ in range(19):
            parser.pace.success()
        self.assertLess(parser.pace.delay, .1)

    def test_timeout_and_503(self):
        self.session.get.side_effect = [requests.Timeout(), self.response(503), self.response(200)]
        parser.get(parser.BASE, str)
        self.assertGreaterEqual(self.clock, 13)
        self.assertEqual(parser.pace.delay, .2)

    def test_not_found(self):
        self.session.get.return_value = self.response(404)
        with self.assertRaises(requests.HTTPError):
            parser.get(parser.BASE, str)
        self.assertEqual(self.session.get.call_count, 1)
