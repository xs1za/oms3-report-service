import base64
import json
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException

from app.auth import (
    AuthKeysUnavailable,
    authenticate_user_token,
    get_operator_context,
    reset_jwks_cache,
    validate_ops_auth_configuration,
    verify_user_token,
)
from app.settings import settings

ISSUER = "urn:it-spectr:oms1"
AUDIENCE = "oms-api"


def b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def public_jwk(private_key: rsa.RSAPrivateKey, kid: str) -> dict:
    numbers = private_key.public_key().public_numbers()
    return {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }


def make_token(
    private_key: rsa.RSAPrivateKey,
    *,
    kid: str = "key-1",
    headers: dict | None = None,
    **claims,
) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "typ": "user",
        "sub": "qa.user",
        "uid": "user-1",
        "roles": ["manager"],
        "scopes": ["reports:read"],
        "iat": now,
        "exp": now + 3600,
        "jti": "jti-1",
    }
    payload.update(claims)
    for key, value in list(payload.items()):
        if value is None:
            del payload[key]
    header = {"alg": "RS256", "kid": kid, "typ": "JWT"}
    header.update(headers or {})
    header_segment = b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    claims_segment = b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_segment}.{claims_segment}".encode("ascii")
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header_segment}.{claims_segment}.{b64url(signature)}"


class JwtTestCase(unittest.TestCase):
    def setUp(self):
        reset_jwks_cache()
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwks = {"keys": [public_jwk(self.private_key, "key-1")]}
        self.app_env = patch.object(settings, "app_env", "production")
        self.ops_auth_mode = patch.object(settings, "ops_auth_mode", "oms1_jwt")
        self.jwks_url = patch.object(settings, "oms1_jwks_url", "http://oms1.test/.well-known/jwks.json")
        self.cache_ttl = patch.object(settings, "jwks_cache_ttl_seconds", 300)
        self.app_env.start()
        self.ops_auth_mode.start()
        self.jwks_url.start()
        self.cache_ttl.start()

    def tearDown(self):
        self.cache_ttl.stop()
        self.jwks_url.stop()
        self.ops_auth_mode.stop()
        self.app_env.stop()
        reset_jwks_cache()

    def prime_jwks(self):
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            authenticate_user_token(f"Bearer {make_token(self.private_key)}")

    def assert_auth_error(self, token, status_code=401, code="invalid_token"):
        with self.assertRaises(HTTPException) as context:
            authenticate_user_token(token)
        self.assertEqual(context.exception.status_code, status_code)
        self.assertEqual(context.exception.detail["code"], code)


class UserTokenTest(JwtTestCase):
    def test_missing_token_is_rejected(self):
        self.assert_auth_error(None)

    def test_malformed_authorization_is_rejected(self):
        self.assert_auth_error("Token abc")

    def test_malformed_jwt_is_rejected(self):
        self.assert_auth_error("Bearer not-a-jwt")

    def test_valid_user_token_is_accepted(self):
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            principal = verify_user_token(f"Bearer {make_token(self.private_key)}")

        self.assertEqual(principal["sub"], "qa.user")
        self.assertEqual(principal["uid"], "user-1")
        self.assertEqual(principal["typ"], "user")

    def test_service_token_is_rejected(self):
        token = make_token(self.private_key, typ="service", aud="OMS2")
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_expired_token_is_rejected(self):
        token = make_token(self.private_key, exp=int(time.time()) - 120)
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_wrong_issuer_is_rejected(self):
        token = make_token(self.private_key, iss="urn:other")
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_wrong_audience_is_rejected(self):
        token = make_token(self.private_key, aud="other-api")
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_missing_uid_is_rejected(self):
        token = make_token(self.private_key, uid=None)
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_bad_signature_is_rejected(self):
        token = make_token(self.other_key)
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_non_rs256_algorithm_is_rejected(self):
        token = make_token(self.private_key, headers={"alg": "HS256"})
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_cold_cache_with_jwks_outage_returns_503(self):
        with patch("app.auth._fetch_jwks_keys", side_effect=AuthKeysUnavailable("down")):
            self.assert_auth_error(
                f"Bearer {make_token(self.private_key)}",
                status_code=503,
                code="auth_keys_unavailable",
            )

    def test_cached_key_works_when_jwks_source_is_down(self):
        self.prime_jwks()
        token = make_token(self.private_key)
        with patch("app.auth._fetch_jwks_keys", side_effect=AssertionError("network call is not expected")):
            principal = authenticate_user_token(f"Bearer {token}")
        self.assertEqual(principal["uid"], "user-1")

    def test_stale_cached_key_is_used_when_jwks_source_is_down(self):
        self.prime_jwks()
        token = make_token(self.private_key)
        with patch.object(settings, "jwks_cache_ttl_seconds", 0), patch(
            "app.auth._fetch_jwks_keys", side_effect=AuthKeysUnavailable("down")
        ):
            principal = authenticate_user_token(f"Bearer {token}")
        self.assertEqual(principal["uid"], "user-1")

    def test_key_rotation_refreshes_unknown_kid(self):
        self.prime_jwks()
        rotated_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rotated_jwks = {"key-2": rotated_key.public_key()}
        token = make_token(rotated_key, kid="key-2")
        with patch("app.auth._fetch_jwks_keys", return_value=rotated_jwks) as fetch:
            principal = authenticate_user_token(f"Bearer {token}")
        self.assertEqual(principal["uid"], "user-1")
        fetch.assert_called_once()

    def test_unknown_kid_after_successful_refresh_is_rejected(self):
        self.prime_jwks()
        token = make_token(self.other_key, kid="key-2")
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            self.assert_auth_error(f"Bearer {token}")

    def test_unknown_kid_with_jwks_outage_is_fail_closed(self):
        self.prime_jwks()
        token = make_token(self.other_key, kid="key-2")
        with patch("app.auth._fetch_jwks_keys", side_effect=AuthKeysUnavailable("down")):
            self.assert_auth_error(
                f"Bearer {token}",
                status_code=503,
                code="auth_keys_unavailable",
            )


class OperatorAuthTest(JwtTestCase):
    def test_valid_local_header_configuration_passes(self):
        with patch.object(settings, "app_env", "local"), patch.object(settings, "ops_auth_mode", "local_header"):
            validate_ops_auth_configuration()

    def test_valid_jwt_configuration_passes(self):
        with patch.object(settings, "app_env", "production"), patch.object(settings, "ops_auth_mode", "oms1_jwt"):
            validate_ops_auth_configuration()

    def test_local_environment_allows_jwt_configuration(self):
        with patch.object(settings, "app_env", "local"), patch.object(settings, "ops_auth_mode", "oms1_jwt"):
            validate_ops_auth_configuration()

    def test_local_header_mode_accepts_operations_role(self):
        with patch.object(settings, "app_env", "local"), patch.object(settings, "ops_auth_mode", "local_header"):
            operator = get_operator_context(None, "operations")
        self.assertEqual(operator.actor_id, "operations")
        self.assertIsNone(operator.actor_name)

    def test_local_header_mode_rejects_missing_role(self):
        with patch.object(settings, "app_env", "local"), patch.object(settings, "ops_auth_mode", "local_header"):
            with self.assertRaises(HTTPException) as context:
                get_operator_context(None, None)
        self.assertEqual(context.exception.status_code, 403)

    def test_local_header_mode_is_rejected_in_non_local_environment(self):
        with patch.object(settings, "app_env", "staging"), patch.object(settings, "ops_auth_mode", "local_header"):
            with self.assertRaises(RuntimeError):
                validate_ops_auth_configuration()

    def test_production_environment_rejects_local_header(self):
        with patch.object(settings, "app_env", "production"), patch.object(settings, "ops_auth_mode", "local_header"):
            with self.assertRaises(RuntimeError):
                validate_ops_auth_configuration()

    def test_unknown_ops_auth_mode_is_rejected(self):
        with patch.object(settings, "ops_auth_mode", "header"):
            with self.assertRaises(RuntimeError):
                validate_ops_auth_configuration()

    def test_jwt_mode_accepts_operator_roles(self):
        for role in ("manager", "supervisor", "administrator"):
            with self.subTest(role=role):
                reset_jwks_cache()
                token = make_token(self.private_key, roles=[role])
                with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
                    operator = get_operator_context(f"Bearer {token}", None)
                self.assertEqual(operator.actor_id, "user-1")
                self.assertEqual(operator.actor_name, "qa.user")

    def test_jwt_mode_rejects_user_without_operator_role(self):
        token = make_token(self.private_key, roles=["performer"])
        with patch("app.auth._fetch_jwks_keys", return_value={"key-1": self.private_key.public_key()}):
            with self.assertRaises(HTTPException) as context:
                get_operator_context(f"Bearer {token}", None)
        self.assertEqual(context.exception.status_code, 403)
        self.assertEqual(context.exception.detail["code"], "operator_role_required")

    def test_jwt_mode_rejects_missing_token(self):
        with self.assertRaises(HTTPException) as context:
            get_operator_context(None, None)
        self.assertEqual(context.exception.status_code, 401)

    def test_jwt_mode_does_not_accept_local_operational_header(self):
        with self.assertRaises(HTTPException) as context:
            get_operator_context(None, "operations")
        self.assertEqual(context.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
