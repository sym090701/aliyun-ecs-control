# Optional OIDC login

The web console can accept an additional OpenID Connect login while retaining its existing Passkey and TOTP login. It uses authorization code + PKCE, validates the issuer, RS256 signature, audience, expiry and nonce, and authorizes one explicitly configured issuer + subject. OIDC is disabled by default.

Set `ECS_OIDC_CONFIG` to a protected JSON file readable only by the service account. Provide `issuer`, `redirect_uri`, `client_id`, `client_secret`, and the explicitly authorized `subject`. Use HTTPS, register the exact callback `/auth/oidc/callback`, configure a confidential client requiring PKCE S256 and two-factor authentication, and provision the authorized subject out of band. Never commit real values or secrets. The provider's discovery, token, and JWKS endpoints must use the same HTTPS origin as the issuer.

The SSO session is local to this app and expires after at most 15 minutes. Logging out revokes the app session but does not sign out of the identity provider; revocation at the provider cannot immediately revoke an already-issued app session. Retain and verify an independent recovery login. Do not enable this integration until enrollment, recovery, and access controls have been tested.

A session established with a verified Passkey can manage accounts, instances, and Passkeys without an additional TOTP. Other sessions still require ECS TOTP for those operations. Sessions created through OIDC also require a fresh ECS TOTP for each target action. These are independent of the IdP's own two-factor authentication. The frontend requests a code for target actions only in SSO sessions. The server enforces these rules. The TOTP checks share the application login rate limiter.

Reverse proxies must not record the callback query string, which can contain authorization codes or state; similarly, do not log credentials, tokens or raw OIDC request parameters from the IdP. Do not trust identity headers supplied by browsers. Limit the proxy to known hosts and preserve host, scheme and client-address handling without trusting spoofed forwarded headers.

Verify the provider and console over TLS, invalid and replayed state, invalid signature, issuer, audience, nonce and expiry, unauthorized subjects, disabled accounts, session expiry and logout, operation step-up, local login fallback, health checks and unrelated reporting. For operational tests, use fake infrastructure or a nonexistent target; never send a valid control request to a real instance merely to test authentication.
