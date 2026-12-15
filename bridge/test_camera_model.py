"""Local synthetic HTTP fixtures. No live oMLX, model token, camera or Hermes."""
import base64
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

import camera_text as camera


class CameraModelTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.message = {'content': '  红色圆形。\n   还有文字。'}
        self.reason = 'stop'
        self.mode = 'normal'

        async def model(request):
            self.calls.append((request.path, request.headers.get('Authorization'), await request.json()))
            if self.mode == 'redirect':
                raise web.HTTPTemporaryRedirect(location='/other')
            if self.mode == 'large':
                return web.Response(body=b' ' * 65537)
            return web.json_response({'choices': [{'message': self.message, 'finish_reason': self.reason}]})

        app = web.Application()
        app.router.add_post('/{path:.*}', model)
        local = TestServer(app)
        await local.start_server()
        self.addAsyncCleanup(local.close)
        self.assertEqual(camera.MODEL_URL, 'http://127.0.0.1:8000/v1/chat/completions')
        self.enterContext(patch.object(camera, 'MODEL_URL', str(local.make_url('/v1/chat/completions'))))
        self.enterContext(patch.object(camera, 'LOCAL_TOKEN', Mock(read_text=lambda: 'fixture')))
        self.rotate = self.enterContext(patch.object(camera, '_upright', return_value=b'rotated'))

    async def test_sends_corrected_pixels_only_once(self):
        self.assertEqual(await camera.analyze(b'raw', lambda: True), '红色圆形。 还有文字。')
        self.rotate.assert_called_once_with(b'raw')
        (path, auth, body), = self.calls
        self.assertEqual((path, auth), ('/v1/chat/completions', 'Bearer fixture'))
        self.assertNotIn('tools', body)
        self.assertEqual(body['model'], camera.MODEL)
        self.assertFalse(body['stream'])
        system, user = body['messages']
        self.assertEqual(system['role'], 'system')
        image, prompt = user['content']
        self.assertEqual(prompt['type'], 'text')
        self.assertEqual(image['image_url']['url'], 'data:image/jpeg;base64,' +
                         base64.b64encode(b'rotated').decode())

    async def test_no_request_after_lock_or_bad_photo(self):
        with self.assertRaises(PermissionError):
            await camera.analyze(b'raw', lambda: False)
        self.rotate.side_effect = ValueError
        with self.assertRaises(ValueError):
            await camera.analyze(b'bad', lambda: True)
        self.assertFalse(self.calls)

    async def test_redirect_and_oversize_rejected_once(self):
        for mode in ('redirect', 'large'):
            self.mode = mode
            with self.assertRaises(RuntimeError):
                await camera.analyze(b'raw', lambda: True)
        self.assertEqual([x[0] for x in self.calls], ['/v1/chat/completions'] * 2)

    async def test_only_complete_plain_text(self):
        for self.message, self.reason in [
            ({'content': '文字', 'tool_calls': [{'type': 'function'}]}, 'stop'),
            ({'content': '<think>abc</think>文字'}, 'stop'),
            ({'content': '文字'}, 'length'), ({'content': ' '}, 'stop'),
            ({'content': '字' * 1025}, 'stop'), ({}, 'stop'),
        ]:
            with self.assertRaises(RuntimeError):
                await camera.analyze(b'raw', lambda: True)
