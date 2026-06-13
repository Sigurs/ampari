"""SigV4 verification against real botocore-produced signatures."""

from __future__ import annotations

from urllib.parse import urlsplit

from ampari import sigv4
from botocore.auth import S3SigV4Auth, S3SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials


def _header_lookup(headers: dict):
    lowered = {k.lower(): v for k, v in headers.items()}
    return lambda name: lowered.get(name.lower())


def _sign_header(method, url, secret, key="AKIDEXAMPLE", region="local", body=b""):
    creds = Credentials(key, secret)
    request = AWSRequest(method=method, url=url, data=body)
    request.headers["x-amz-content-sha256"] = __import__("hashlib").sha256(body).hexdigest()
    S3SigV4Auth(creds, "s3", region).add_auth(request)
    headers = dict(request.headers)
    # The Host header is a wire header the server receives; botocore signs it
    # from the URL netloc but does not always store it on the request.
    headers.setdefault("host", urlsplit(url).netloc)
    return headers


def test_valid_header_signature_verifies():
    url = "http://localhost:9000/my-bucket/path/to%20file.txt"
    headers = _sign_header("GET", url, "secret123")
    parsed = sigv4.parse_authorization_header(headers["Authorization"], _header_lookup(headers))
    assert parsed.access_key_id == "AKIDEXAMPLE"

    split = urlsplit(url)
    ok = sigv4.verify("secret123", parsed, "GET", split.path, split.query, _header_lookup(headers))
    assert ok is True


def test_wrong_secret_fails():
    url = "http://localhost:9000/my-bucket/key"
    headers = _sign_header("GET", url, "right-secret")
    parsed = sigv4.parse_authorization_header(headers["Authorization"], _header_lookup(headers))
    split = urlsplit(url)
    ok = sigv4.verify(
        "wrong-secret", parsed, "GET", split.path, split.query, _header_lookup(headers)
    )
    assert ok is False


def test_signature_with_query_params_verifies():
    url = "http://localhost:9000/my-bucket?list-type=2&prefix=a%2Fb&max-keys=10"
    headers = _sign_header("GET", url, "sekret")
    parsed = sigv4.parse_authorization_header(headers["Authorization"], _header_lookup(headers))
    split = urlsplit(url)
    ok = sigv4.verify("sekret", parsed, "GET", split.path, split.query, _header_lookup(headers))
    assert ok is True


def test_presigned_signature_verifies():
    creds = Credentials("AKIDEXAMPLE", "presign-secret")
    url = "http://localhost:9000/my-bucket/object.bin"
    request = AWSRequest(method="GET", url=url)
    auth = S3SigV4QueryAuth(creds, "s3", "local", expires=3600)
    auth.add_auth(request)
    signed_url = request.url

    split = urlsplit(signed_url)
    from urllib.parse import parse_qs

    query_params = {k: v[0] for k, v in parse_qs(split.query).items()}
    parsed = sigv4.parse_presigned(query_params)
    assert parsed.is_presigned
    ok = sigv4.verify(
        "presign-secret",
        parsed,
        "GET",
        split.path,
        split.query,
        _header_lookup({"host": "localhost:9000"}),
    )
    assert ok is True
    assert sigv4.is_presigned_expired(parsed) is False


def test_streaming_payload_rejected():
    headers = {
        "Authorization": "AWS4-HMAC-SHA256 Credential=AK/20260101/local/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=deadbeef",
        "x-amz-date": "20260101T000000Z",
        "x-amz-content-sha256": sigv4.STREAMING_SHA256,
        "host": "localhost",
    }
    try:
        sigv4.parse_authorization_header(headers["Authorization"], _header_lookup(headers))
    except sigv4.SignatureError as exc:
        assert exc.code == "XAmzContentSHA256Mismatch"
    else:
        raise AssertionError("expected streaming payload to be rejected")


def test_expired_presigned_detected():
    creds = Credentials("AKIDEXAMPLE", "s")
    request = AWSRequest(method="GET", url="http://localhost:9000/b/k")
    auth = S3SigV4QueryAuth(creds, "s3", "local", expires=1)
    auth.add_auth(request)
    from urllib.parse import parse_qs

    split = urlsplit(request.url)
    query_params = {k: v[0] for k, v in parse_qs(split.query).items()}
    parsed = sigv4.parse_presigned(query_params)

    import datetime

    future = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=120)
    assert sigv4.is_presigned_expired(parsed, now=future) is True
