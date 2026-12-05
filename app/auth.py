import base64
import binascii
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import Header, HTTPException, status

from app.settings import settings

logger = logging.getLogger(__name__)

OPERATOR_ROLES = frozenset({"manager", "supervisor", "administrator"})
LOCAL_OPERATIONAL_ROLE = "operations"
OPS_AUTH_MODES = frozenset({"local_header", "oms1_jwt"})

_jwks_lock = threading.Lock()
_jwks_keys: dict[str, rsa.RSAPublicKey] = {}
_jwks_loaded_at = 0.0


class AuthKeysUnavailable(RuntimeError):
    """Raised when JWKS keys cannot be obtained to verify a token."""


@dataclass(frozen=True)
class OperatorContext:
    actor_id: str
    actor_name: str | None


def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("empty base64url value")
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError("invalid base64url value") from exc


def _jwk_to_public_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey | None:
    if jwk.get("kty") != "RSA":
        return None
    modulus = jwk.get("n")
    exponent = jwk.get("e")
    if not isinstance(modulus, str) or not isinstance(exponent, str):
        return None
    try:
        numbers = rsa.RSAPublicNumbers(
            int.from_bytes(_b64url_decode(exponent), "big"),
            int.from_bytes(_b64url_decode(modulus), "big"),
        )
        return numbers.public_key()
    except (ValueError, TypeError):
        return None


def _fetch_jwks_keys() -> dict[str, rsa.RSAPublicKey]:
    jwks_url = settings.oms1_jwks_url.strip() or f"{settings.oms1_auth_base_url.rstrip('/')}/.well-known/jwks.json"
    request = Request(jwks_url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urlopen(request, timeout=settings.jwks_fetch_timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load OMS1 JWKS")
        raise AuthKeysUnavailable("JWKS source is unavailable") from exc

    keys: dict[str, rsa.RSAPublicKey] = {}
    for jwk in payload.get("keys", []) if isinstance(payload, dict) else []:
        if not isinstance(jwk, dict):
            continue
        kid = jwk.get("kid")
        if not isinstance(kid, str) or not kid:
            continue
        public_key = _jwk_to_public_key(jwk)
        if public_key is not None:
            keys[kid] = public_key
    if not keys:
        logger.warning("OMS1 JWKS response contains no usable RSA keys")
        raise AuthKeysUnavailable("JWKS source has no usable keys")
    return keys


def _cache_jwks(keys: dict[str, rsa.RSAPublicKey], loaded_at: float) -> None:
    global _jwks_keys, _jwks_loaded_at
    with _jwks_lock:
        _jwks_keys = dict(keys)
        _jwks_loaded_at = loaded_at


def reset_jwks_cache() -> None:
    """Clear the in-process JWKS cache. Used by tests and local reconfiguration."""
    global _jwks_keys, _jwks_loaded_at
    with _jwks_lock:
        _jwks_keys = {}
        _jwks_loaded_at = 0.0


def _cached_jwks() -> tuple[dict[str, rsa.RSAPublicKey], float]:
    with _jwks_lock:
        return dict(_jwks_keys), _jwks_loaded_at


def _current_keys() -> dict[str, rsa.RSAPublicKey]:
    cached, loaded_at = _cached_jwks()
    now = time.monotonic()
    if cached and now - loaded_at < settings.jwks_cache_ttl_seconds:
        return cached
    try:
        keys = _fetch_jwks_keys()
    except AuthKeysUnavailable:
        if cached:
            logger.warning("Using stale JWKS cache because the source is unavailable")
            return cached
        raise
    _cache_jwks(keys, now)
    return keys


def _refresh_keys() -> dict[str, rsa.RSAPublicKey]:
    keys = _fetch_jwks_keys()
    _cache_jwks(keys, time.monotonic())
    return keys


def _unauthorized(message: str = "Token is invalid") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "invalid_token", "message": message},
    )


def _keys_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"code": "auth_keys_unavailable", "message": "Authorization keys are unavailable"},
    )


def _decode_json_segment(segment: str) -> dict[str, Any]:
    decoded = json.loads(_b64url_decode(segment).decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("JWT segment must contain a JSON object")
    return decoded


def _claim_audiences(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set)):
        return {item for item in value if isinstance(item, str)}
    return set()


def _claim_roles(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set)):
        return {item for item in value if isinstance(item, str)}
    return set()


def _numeric_claim(claims: dict[str, Any], name: str) -> float | None:
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _validate_user_claims(claims: dict[str, Any]) -> dict[str, Any]:
    if claims.get("iss") != settings.jwt_issuer:
        raise _unauthorized("Token issuer is invalid")
    if settings.jwt_audience not in _claim_audiences(claims.get("aud")):
        raise _unauthorized("Token audience is invalid")
    if claims.get("typ") != "user":
        raise _unauthorized("A human user token is required")

    expires_at = _numeric_claim(claims, "exp")
    if expires_at is None:
        raise _unauthorized("Token expiry is missing")
    now = time.time()
    leeway = max(settings.jwt_leeway_seconds, 0)
    if now > expires_at + leeway:
        raise _unauthorized("Token has expired")

    not_before = _numeric_claim(claims, "nbf")
    if not_before is not None and now + leeway < not_before:
        raise _unauthorized("Token is not valid yet")

    issued_at = _numeric_claim(claims, "iat")
    if issued_at is not None and issued_at > now + leeway:
        raise _unauthorized("Token issue time is invalid")

    uid = claims.get("uid")
    if uid is None or not str(uid).strip():
        raise _unauthorized("Token user identifier is missing")
    return claims


def authenticate_user_token(authorization: str | None) -> dict[str, Any]:
    if not authorization or not authorization.strip():
        raise _unauthorized("Missing bearer token")
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized("Missing or malformed bearer token")

    parts = token.strip().split(".")
    if len(parts) != 3:
        raise _unauthorized("Malformed bearer token")
    header_segment, claims_segment, signature_segment = parts

    try:
        header = _decode_json_segment(header_segment)
        claims = _decode_json_segment(claims_segment)
        signature = _b64url_decode(signature_segment)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        raise _unauthorized("Malformed bearer token") from None

    if header.get("alg") != "RS256":
        raise _unauthorized("Token algorithm is not allowed")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise _unauthorized("Token key identifier is missing")

    try:
        keys = _current_keys()
    except AuthKeysUnavailable:
        raise _keys_unavailable() from None
    public_key = keys.get(kid)
    if public_key is None:
        try:
            keys = _refresh_keys()
        except AuthKeysUnavailable:
            raise _keys_unavailable() from None
        public_key = keys.get(kid)
        if public_key is None:
            raise _unauthorized("Token key identifier is unknown")

    signing_input = f"{header_segment}.{claims_segment}".encode("ascii")
    try:
        public_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise _unauthorized("Token signature is invalid") from None

    return _validate_user_claims(claims)


def verify_user_token(authorization: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    return authenticate_user_token(authorization)


def validate_ops_auth_configuration() -> None:
    mode = (settings.ops_auth_mode or "").strip().lower()
    app_env = (settings.app_env or "").strip().lower()
    if mode not in OPS_AUTH_MODES:
        raise RuntimeError(f"Invalid OPS_AUTH_MODE: {settings.ops_auth_mode!r}")
    if mode == "local_header" and app_env != "local":
        raise RuntimeError("OPS_AUTH_MODE=local_header is allowed only when APP_ENV=local")


def get_operator_context(
    authorization: Annotated[str | None, Header()] = None,
    x_operational_role: Annotated[str | None, Header()] = None,
) -> OperatorContext:
    mode = (settings.ops_auth_mode or "").strip().lower()
    app_env = (settings.app_env or "").strip().lower()
    if mode == "local_header":
        if app_env != "local":
            raise RuntimeError("OPS_AUTH_MODE=local_header is allowed only when APP_ENV=local")
        if x_operational_role != LOCAL_OPERATIONAL_ROLE:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "operations_role_required", "message": "Operations role is required"},
            )
        return OperatorContext(actor_id=LOCAL_OPERATIONAL_ROLE, actor_name=None)

    if mode == "oms1_jwt":
        principal = authenticate_user_token(authorization)
        if not _claim_roles(principal.get("roles")) & OPERATOR_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "operator_role_required", "message": "Operator role is required"},
            )
        return OperatorContext(
            actor_id=str(principal["uid"]).strip(),
            actor_name=principal.get("sub"),
        )

    raise RuntimeError(f"Invalid OPS_AUTH_MODE: {settings.ops_auth_mode!r}")
