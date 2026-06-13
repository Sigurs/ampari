"""AWS Signature Version 4 verification (header and presigned query forms).

This reconstructs the canonical request the client signed, derives the signing
key from a candidate secret, and compares signatures in constant time. It is
pure: no database, no logging of secrets or signatures. Credential resolution
lives in ``auth.py``.

Addressing is path-style and the signing service is ``s3``; the canonical URI
is the raw (already percent-encoded) request path, matching botocore's
``S3SigV4Auth`` which does not re-normalize the path.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, quote

ALGORITHM = "AWS4-HMAC-SHA256"
STREAMING_SHA256 = "STREAMING-AWS4-HMAC-SHA256-PAYLOAD"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"


class SignatureError(Exception):
    """Raised when a request cannot be parsed or verified.

    ``code`` is the S3 error code to surface (e.g. ``SignatureDoesNotMatch``).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ParsedSignature:
    access_key_id: str
    date: str  # YYYYMMDD (credential scope date)
    region: str
    service: str
    signed_headers: list[str]
    provided_signature: str
    amz_date: str  # full timestamp YYYYMMDDTHHMMSSZ
    payload_hash: str
    is_presigned: bool
    expires: int | None


def _uri_encode_query_component(value: str) -> str:
    # AWS UriEncode: unreserved = A-Za-z0-9-_.~ (Python keeps these always-safe).
    return quote(value, safe="")


def canonical_query_string(raw_query: str, *, drop_signature: bool) -> str:
    if not raw_query:
        return ""
    pairs = parse_qsl(raw_query, keep_blank_values=True)
    encoded: list[tuple[str, str]] = []
    for key, value in pairs:
        if drop_signature and key == "X-Amz-Signature":
            continue
        encoded.append((_uri_encode_query_component(key), _uri_encode_query_component(value)))
    encoded.sort()
    return "&".join(f"{k}={v}" for k, v in encoded)


def canonical_headers(signed_headers: list[str], header_lookup) -> str:
    """Build the canonical headers block from the signed header names."""
    lines = []
    for name in signed_headers:
        value = header_lookup(name)
        if value is None:
            raise SignatureError(
                "SignatureDoesNotMatch", f"signed header {name} missing from request"
            )
        # Trim and collapse runs of whitespace per the SigV4 spec.
        collapsed = " ".join(value.split())
        lines.append(f"{name}:{collapsed}\n")
    return "".join(lines)


def build_canonical_request(
    method: str,
    canonical_uri: str,
    raw_query: str,
    parsed: ParsedSignature,
    header_lookup,
) -> str:
    signed_headers_str = ";".join(parsed.signed_headers)
    return "\n".join(
        [
            method.upper(),
            canonical_uri or "/",
            canonical_query_string(raw_query, drop_signature=parsed.is_presigned),
            canonical_headers(parsed.signed_headers, header_lookup),
            signed_headers_str,
            parsed.payload_hash,
        ]
    )


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def derive_signing_key(secret: str, date: str, region: str, service: str) -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), date)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


def compute_signature(
    secret: str,
    parsed: ParsedSignature,
    method: str,
    canonical_uri: str,
    raw_query: str,
    header_lookup,
) -> str:
    canonical_request = build_canonical_request(
        method, canonical_uri, raw_query, parsed, header_lookup
    )
    hashed_request = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    scope = f"{parsed.date}/{parsed.region}/{parsed.service}/aws4_request"
    string_to_sign = "\n".join([ALGORITHM, parsed.amz_date, scope, hashed_request])
    signing_key = derive_signing_key(secret, parsed.date, parsed.region, parsed.service)
    return hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()


def verify(
    secret: str,
    parsed: ParsedSignature,
    method: str,
    canonical_uri: str,
    raw_query: str,
    header_lookup,
) -> bool:
    expected = compute_signature(secret, parsed, method, canonical_uri, raw_query, header_lookup)
    return hmac.compare_digest(expected, parsed.provided_signature)


def _parse_credential(credential: str) -> tuple[str, str, str, str]:
    # ACCESSKEY/YYYYMMDD/region/service/aws4_request
    parts = credential.split("/")
    if len(parts) != 5 or parts[4] != "aws4_request":
        raise SignatureError("AuthorizationHeaderMalformed", "malformed credential scope")
    access_key_id, date, region, service, _ = parts
    return access_key_id, date, region, service


def parse_authorization_header(auth_header: str, header_lookup) -> ParsedSignature:
    if not auth_header.startswith(ALGORITHM):
        raise SignatureError("AccessDenied", "unsupported authorization algorithm")
    body = auth_header[len(ALGORITHM) :].strip()
    fields: dict[str, str] = {}
    for part in body.split(","):
        part = part.strip()
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        fields[k.strip()] = v.strip()

    if not {"Credential", "SignedHeaders", "Signature"} <= fields.keys():
        raise SignatureError("AuthorizationHeaderMalformed", "incomplete Authorization header")

    access_key_id, date, region, service = _parse_credential(fields["Credential"])
    signed_headers = [h for h in fields["SignedHeaders"].split(";") if h]

    amz_date = header_lookup("x-amz-date")
    if amz_date is None:
        raise SignatureError("AccessDenied", "missing X-Amz-Date")

    payload_hash = header_lookup("x-amz-content-sha256") or UNSIGNED_PAYLOAD
    if payload_hash == STREAMING_SHA256:
        raise SignatureError(
            "XAmzContentSHA256Mismatch",
            "aws-chunked streaming payloads are not supported; send a plain payload",
        )

    return ParsedSignature(
        access_key_id=access_key_id,
        date=date,
        region=region,
        service=service,
        signed_headers=signed_headers,
        provided_signature=fields["Signature"],
        amz_date=amz_date,
        payload_hash=payload_hash,
        is_presigned=False,
        expires=None,
    )


def parse_presigned(query_params: dict[str, str]) -> ParsedSignature:
    algorithm = query_params.get("X-Amz-Algorithm")
    if algorithm != ALGORITHM:
        raise SignatureError("AccessDenied", "unsupported presigned algorithm")
    required = {
        "X-Amz-Credential",
        "X-Amz-Date",
        "X-Amz-SignedHeaders",
        "X-Amz-Signature",
    }
    if not required <= query_params.keys():
        raise SignatureError("AccessDenied", "incomplete presigned query parameters")

    access_key_id, date, region, service = _parse_credential(query_params["X-Amz-Credential"])
    signed_headers = [h for h in query_params["X-Amz-SignedHeaders"].split(";") if h]
    amz_date = query_params["X-Amz-Date"]
    expires_raw = query_params.get("X-Amz-Expires")
    expires = int(expires_raw) if expires_raw and expires_raw.isdigit() else None

    return ParsedSignature(
        access_key_id=access_key_id,
        date=date,
        region=region,
        service=service,
        signed_headers=signed_headers,
        provided_signature=query_params["X-Amz-Signature"],
        amz_date=amz_date,
        payload_hash=UNSIGNED_PAYLOAD,
        is_presigned=True,
        expires=expires,
    )


def is_presigned_expired(parsed: ParsedSignature, now: datetime | None = None) -> bool:
    if not parsed.is_presigned or parsed.expires is None:
        return False
    now = now or datetime.now(UTC)
    try:
        signed_at = datetime.strptime(parsed.amz_date, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return True
    age = (now - signed_at).total_seconds()
    return age > parsed.expires
