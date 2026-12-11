"""Verify the authenticated web boundary while simulating the board selector."""
import json
import unittest
from unittest import mock

from studio import controller_mode
from studio.updates import Updates
from tests import test_http as http


class ControllerModeHttp(unittest.IsolatedAsyncioTestCase):
    make_pad = http.HttpTest.make_pad
    call = http.HttpTest.call
    login = http.HttpTest.login
    asyncTearDown = http.HttpTest.asyncTearDown

    async def asyncSetUp(self):
        await http.HttpTest.asyncSetUp(self)
        self.enterContext(mock.patch.object(Updates, 'installing', return_value=False))
        token, _ = await self.login()
        cookie = {'Cookie': f'{http.COOKIE}={token}'}
        _, _, raw = await self.call('GET', '/api/session', headers=cookie)
        self.headers = {**cookie, 'Origin': self.origin, 'X-CSRF': json.loads(raw)['csrf']}

    async def test_report_active_and_requested_modes_separately(self):
        path = '/api/controller-mode'
        state = {**controller_mode.UNAVAILABLE, 'available': True}
        with mock.patch.object(controller_mode, 'request', side_effect=[
                state, {**state, 'pending': 'wii'}]) as mode:
            status, headers, raw = await self.call('GET', path, headers=self.headers)
            self.assertEqual(status, 200)
            self.assertEqual(headers['cache-control'], 'no-store')
            self.assertEqual(json.loads(raw)['data'], state)
            status, _, raw = await self.call('POST', path, {'mode': 'wii'}, self.headers)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)['data'], {**state, 'pending': 'wii'})
            self.assertEqual(mode.call_args_list, [mock.call(None), mock.call('wii')])

    async def test_unavailable_adapter_does_not_claim_to_have_saved_selection(self):
        path = '/api/controller-mode'
        with mock.patch.object(controller_mode, 'request', return_value=controller_mode.UNAVAILABLE):
            status, _, raw = await self.call('GET', path, headers=self.headers)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)['data'], controller_mode.UNAVAILABLE)
            status, _, _ = await self.call('POST', path, {'mode': 'wii'}, self.headers)
            self.assertEqual(status, 409)

    async def test_bad_requests_never_reach_the_board(self):
        path = '/api/controller-mode'
        with mock.patch.object(controller_mode, 'request') as mode:
            status, _, _ = await self.call('GET', path)
            self.assertEqual(status, 401)
            for headers in ({**self.headers, 'Origin': 'http://other.example'},
                            {**self.headers, 'X-CSRF': ''}):
                status, _, _ = await self.call('POST', path, {'mode': 'wii'}, headers)
                self.assertEqual(status, 403)
            for body, expected in (({'mode': '--root'}, 400), ({'mode': []}, 400),
                                   ({'mode': 'wii', 'force': True}, 400), (b'{' * 2048, 413)):
                status, _, _ = await self.call('POST', path, body, self.headers)
                self.assertEqual(status, expected)
            with mock.patch.object(Updates, 'installing', return_value=True):
                status, _, _ = await self.call('POST', path, {'mode': 'wii'}, self.headers)
                self.assertEqual(status, 409)
            mode.assert_not_called()
