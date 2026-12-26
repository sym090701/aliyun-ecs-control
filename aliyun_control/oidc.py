"""Optional OIDC sign-in for a single explicitly authorized subject."""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from authlib.integrations.requests_client import OAuth2Session
from authlib.jose import JsonWebToken
from authlib.oidc.core import CodeIDToken


def _https_url(url: str) -> bool:
    parsed = urlsplit(url)
    return parsed.scheme == 'https' and bool(parsed.hostname) and not parsed.username and not parsed.password and not parsed.fragment


class OIDC:
    def __init__(self, path: str):
        cfg = json.loads(Path(path).read_text())
        self.issuer = cfg['issuer'].rstrip('/')
        self.redirect_uri = cfg['redirect_uri']
        self.client_id = cfg['client_id']
        self.client_secret = cfg['client_secret']
        self.subject = cfg['subject']
        if not all([_https_url(self.issuer), _https_url(self.redirect_uri), self.client_id, self.client_secret, self.subject]):
            raise ValueError('Invalid OIDC configuration')
        self.lock = threading.Lock()
        self.pending = {}

    def _get_json(self, url):
        if not _https_url(url):
            raise ValueError('Insecure OIDC endpoint')
        response = requests.get(url, timeout=5, allow_redirects=False)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError('Invalid OIDC response')
        return data

    def _metadata(self):
        metadata = self._get_json(self.issuer + '/.well-known/openid-configuration')
        if metadata.get('issuer') != self.issuer:
            raise ValueError('Invalid issuer')
        issuer_parts = urlsplit(self.issuer)
        for name in ('authorization_endpoint', 'token_endpoint', 'jwks_uri'):
            endpoint = metadata.get(name, '')
            parts = urlsplit(endpoint)
            if not _https_url(endpoint) or (parts.scheme, parts.netloc) != (issuer_parts.scheme, issuer_parts.netloc):
                raise ValueError('Invalid provider endpoint')
        return metadata

    def start(self):
        metadata = self._metadata()
        state, nonce, verifier = (secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48))
        client = OAuth2Session(self.client_id, self.client_secret, redirect_uri=self.redirect_uri,
                               scope='openid', code_challenge_method='S256')
        url, _ = client.create_authorization_url(metadata['authorization_endpoint'], state=state,
                                                  nonce=nonce, code_verifier=verifier)
        with self.lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v['expires'] > now}
            if len(self.pending) >= 256:
                raise ValueError('Too many pending logins')
            self.pending[state] = {'nonce': nonce, 'verifier': verifier, 'expires': now + 120}
        return state, url

    def finish(self, cookie: str, state: str, code: str):
        if not cookie or not state or not code or not hmac.compare_digest(cookie, state):
            return False
        with self.lock:
            pending = self.pending.pop(state, None)
        if not pending or pending['expires'] <= time.monotonic():
            return False
        metadata = self._metadata()
        client = OAuth2Session(self.client_id, self.client_secret, redirect_uri=self.redirect_uri)
        token = client.fetch_token(metadata['token_endpoint'], code=code, code_verifier=pending['verifier'], timeout=5, allow_redirects=False)
        keys = self._get_json(metadata['jwks_uri'])
        claims = JsonWebToken(['RS256']).decode(token['id_token'], keys,
            claims_cls=CodeIDToken,
            claims_options={'iss': {'essential': True, 'value': self.issuer}, 'sub': {'essential': True},
                            'aud': {'essential': True}, 'exp': {'essential': True}, 'iat': {'essential': True}},
            claims_params={'nonce': pending['nonce'], 'client_id': self.client_id})
        claims.validate(leeway=30)
        return isinstance(claims.get('sub'), str) and hmac.compare_digest(claims['sub'], self.subject)
