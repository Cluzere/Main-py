import hashlib
import hmac
import os
import tempfile
import time
import unittest
from pathlib import Path

_tmp = tempfile.TemporaryDirectory()
os.environ['OAUTH_DB_PATH'] = os.path.join(_tmp.name, 'oauth.sqlite3')
os.environ['OAUTH_SHARED_SECRET'] = 'test-secret-' + ('x' * 48)
os.environ['BOX_CLIENT_ID'] = 'test-box-client-id'
os.environ['BOX_REDIRECT_URI'] = 'https://clouzer-auth.xsystemsdomains.xyz/callback'

from app import app, _load_private_config


class OAuthWebsiteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.headers = {'X-Clouzer-OAuth-Secret': os.environ['OAUTH_SHARED_SECRET']}

    def test_health(self):
        response = self.client.get('/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['status'], 'ok')

    def test_private_config_loads_secret_when_environment_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'oauth.env'
            secret = 'file-secret-' + ('z' * 40)
            config.write_text(
                'OAUTH_SHARED_SECRET=' + secret + chr(10) +
                'BOX_CLIENT_ID=file-client-id' + chr(10),
                encoding='utf-8',
            )
            previous = os.environ.pop('OAUTH_SHARED_SECRET', None)
            previous_box = os.environ.pop('BOX_CLIENT_ID', None)
            try:
                _load_private_config(config)
                self.assertEqual(os.environ['OAUTH_SHARED_SECRET'], secret)
                self.assertEqual(os.environ['BOX_CLIENT_ID'], 'file-client-id')
                self.assertTrue(self.client.get('/health').json['broker_secret_configured'])
            finally:
                os.environ.pop('OAUTH_SHARED_SECRET', None)
                os.environ.pop('BOX_CLIENT_ID', None)
                if previous_box is not None:
                    os.environ['BOX_CLIENT_ID'] = previous_box
                if previous is not None:
                    os.environ['OAUTH_SHARED_SECRET'] = previous

    def test_private_config_does_not_override_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'oauth.env'
            config.write_text('OAUTH_SHARED_SECRET=file-value', encoding='utf-8')
            os.environ['OAUTH_SHARED_SECRET'] = 'panel-value'
            try:
                _load_private_config(config)
                self.assertEqual(os.environ['OAUTH_SHARED_SECRET'], 'panel-value')
            finally:
                os.environ['OAUTH_SHARED_SECRET'] = 'test-secret-' + ('x' * 48)

    def _box_state(self, user_id='123456789'):
        issued = str(int(time.time()))
        nonce = 'test-nonce'
        message = (issued + '.' + user_id + '.' + nonce).encode('ascii')
        signature = hmac.new(os.environ['OAUTH_SHARED_SECRET'].encode(), message, hashlib.sha256).hexdigest()
        return issued + '.' + user_id + '.' + nonce + '.' + signature

    def test_diagnostics_endpoint_requires_shared_secret(self):
        response = self.client.get("/api/diagnostics/logs")
        self.assertEqual(response.status_code, 401)

    def test_diagnostics_endpoint_returns_bounded_safe_payload(self):
        response = self.client.get(
            "/api/diagnostics/logs?limit=5",
            headers={"X-Clouzer-OAuth-Secret": os.environ["OAUTH_SHARED_SECRET"]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("log_lines", response.json)
        self.assertLessEqual(len(response.json["log_lines"]), 5)
        self.assertIn("queue_depth", response.json)

    def test_box_login_redirect(self):
        response = self.client.get('/login?state=' + self._box_state())
        self.assertEqual(response.status_code, 302)
        self.assertIn('account.box.com/api/oauth2/authorize', response.headers['Location'])
        self.assertIn('redirect_uri=', response.headers['Location'])
        from urllib.parse import parse_qs, urlparse
        authorize_params = parse_qs(urlparse(response.headers['Location']).query)
        self.assertEqual(authorize_params.get('access_type'), ['offline'])

    def test_box_callback_poll_and_ack(self):
        state = self._box_state('123456789')
        response = self.client.get('/callback?code=box-code&state=' + state)
        self.assertEqual(response.status_code, 202)
        poll = self.client.get('/api/oauth/poll', headers=self.headers)
        self.assertEqual(poll.status_code, 200)
        event = poll.json['events'][0]
        self.assertEqual(event['provider'], 'box')
        self.assertEqual(event['payload']['code'], 'box-code')
        self.assertEqual(event['payload']['state'], state)
        ack = self.client.post('/api/oauth/ack', json={'id': event['id']}, headers=self.headers)
        self.assertEqual(ack.status_code, 204)
        self.assertEqual(self.client.get('/api/oauth/poll', headers=self.headers).status_code, 204)

    def test_box_login_rejects_missing_or_invalid_discord_state(self):
        self.assertEqual(self.client.get('/login').status_code, 400)
        self.assertEqual(self.client.get('/login?state=forged').status_code, 400)

    def test_box_callback_rejects_invalid_state(self):
        response = self.client.get('/callback?code=box-code&state=forged')
        self.assertEqual(response.status_code, 400)

    def test_github_callback_queue(self):
        response = self.client.get('/github/callback?state=gh-state&installation_id=12345&setup_action=install')
        self.assertEqual(response.status_code, 202)
        poll = self.client.get('/api/oauth/poll', headers=self.headers)
        self.assertEqual(poll.status_code, 200)
        self.assertEqual(poll.json['events'][0]['provider'], 'github')

    def test_poll_requires_shared_secret(self):
        response = self.client.get('/api/oauth/poll')
        self.assertEqual(response.status_code, 401)

    def test_clipboard_upload_and_read(self):
        created = self.client.post('/api/clipboard/create', json={'payload': 'clipboard test'}, headers=self.headers)
        self.assertEqual(created.status_code, 201)
        token = created.json['token']
        page = self.client.get('/clipboard/' + token)
        self.assertEqual(page.status_code, 200)
        self.assertIn('clipboard test', page.get_data(as_text=True))
        self.assertIn('Salin Semua', page.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()