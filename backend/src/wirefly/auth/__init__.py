"""Sign-in: accounts, sessions, access tokens, two-factor codes (TOTP) and passkeys.

See docs/superpowers/specs/2026-12-09-login-design.md. `service.Auth` holds the logic, `middleware` guards the
API, `routes` declares /api/auth/…, /api/account/… and /api/users/….
"""

from .service import Auth, AuthConfig, AuthError

__all__ = ["Auth", "AuthConfig", "AuthError"]
