import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from authlib.jose import JsonWebKey, JsonWebToken
from aliyun_control.oidc import OIDC


class OIDCTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = Path(self.tmp.name) / 'config.json'
        p.write_text(json.dumps({'issuer': 'https://id.example', 'redirect_uri': 'https://app.example/auth/oidc/callback',
                                 'client_id': 'ecs', 'client_secret': 'secret', 'subject': 'authorized-subject'}))
        self.oidc = OIDC(str(p))
        self.key = JsonWebKey.generate_key('RSA', 2048, is_private=True, options={'kid': 'test'})
        self.meta = {'issuer': 'https://id.example', 'authorization_endpoint': 'https://id.example/authorize',
                     'token_endpoint': 'https://id.example/token', 'jwks_uri': 'https://id.example/jwks'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_signin_rejects_wrong_subject_and_replay(self):
        self.run_case(subject='unauthorized', expected=False)

    def test_signin_checks_valid_identity_and_replay(self):
        self.run_case(subject='authorized-subject', expected=True)

    def test_signin_rejects_wrong_nonce(self):
        self.run_case(subject='authorized-subject', expected=False, wrong_nonce=True)

    def run_case(self, subject, expected, wrong_nonce=False, invalid_claims=None):
        jwks = {'keys': [self.key.as_dict(is_private=False)]}
        def get_json(url):
            return jwks if url.endswith('/jwks') else self.meta
        with patch.object(self.oidc, '_get_json', side_effect=get_json):
            state, url = self.oidc.start()
            self.assertIn('code_challenge=', url)
            self.assertIn('code_challenge_method=S256', url)
            nonce = self.oidc.pending[state]['nonce']
            now = int(time.time())
            claims = {'iss': self.meta['issuer'], 'aud': 'ecs', 'sub': subject, 'iat': now, 'exp': now + 60,
                      'nonce': 'bad' if wrong_nonce else nonce}
            if invalid_claims: claims.update(invalid_claims)
            token = JsonWebToken(['RS256']).encode({'alg': 'RS256', 'kid': 'test'}, claims, self.key).decode()
            with patch('aliyun_control.oidc.OAuth2Session.fetch_token', return_value={'id_token': token}):
                if wrong_nonce or invalid_claims:
                    with self.assertRaises(Exception): self.oidc.finish(state, state, 'test-code')
                else:
                    self.assertEqual(self.oidc.finish(state, state, 'test-code'), expected)
                self.assertFalse(self.oidc.finish(state, state, 'test-code'))

    def test_wrong_state_cookie_never_exchanges_code(self):
        with patch.object(self.oidc, '_metadata', return_value=self.meta):
            state, _ = self.oidc.start()
            with patch('aliyun_control.oidc.OAuth2Session.fetch_token') as exchange:
                self.assertFalse(self.oidc.finish('other', state, 'code'))
                exchange.assert_not_called()

    def test_expired_state_cannot_be_used(self):
        with patch.object(self.oidc, '_metadata', return_value=self.meta):
            state, _ = self.oidc.start()
            self.oidc.pending[state]['expires'] = 0
            with patch('aliyun_control.oidc.OAuth2Session.fetch_token') as exchange:
                self.assertFalse(self.oidc.finish(state, state, 'code'))
                exchange.assert_not_called()

    def test_rejects_provider_endpoint_on_other_origin(self):
        metadata = {**self.meta, 'token_endpoint': 'https://other.example/token'}
        with patch.object(self.oidc, '_get_json', return_value=metadata):
            with self.assertRaises(ValueError): self.oidc._metadata()

    def test_session_sso_marker_expires_and_revokes(self):
        from aliyun_control.server import SessionStore
        store = SessionStore(60)
        local = store.create()
        remote = store.create(method="sso")
        self.assertFalse(store.is_sso(local))
        self.assertTrue(store.is_sso(remote))
        store.revoke(remote)
        self.assertFalse(store.is_sso(remote))

    def test_rejects_wrong_audience(self):
        self.run_case(subject='authorized-subject', expected=False, invalid_claims={'aud': 'other'})

    def test_rejects_wrong_issuer(self):
        self.run_case(subject='authorized-subject', expected=False, invalid_claims={'iss': 'https://wrong.example'})

    def test_rejects_expired_id_token(self):
        self.run_case(subject='authorized-subject', expected=False, invalid_claims={'exp': int(time.time()) - 120})
