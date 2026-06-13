"""Admin UI: login, 404-when-unconfigured, bucket/user CRUD, secret-shown-once."""

from __future__ import annotations

import re

import httpx
import pytest
from botocore.exceptions import ClientError
from tests.conftest import make_s3_client

ADMIN_ENV = {"AMPARI_ADMIN_USER": "root", "AMPARI_ADMIN_PASSWORD": "s3cr3t"}


def _login(base_url: str) -> httpx.Client:
    client = httpx.Client(base_url=base_url, follow_redirects=False)
    resp = client.post("/admin/login", data={"username": "root", "password": "s3cr3t"})
    assert resp.status_code == 303
    assert client.cookies.get("ampari_admin")
    return client


def test_admin_disabled_returns_404(server_factory):
    server = server_factory()  # no admin env
    resp = httpx.get(server.base_url + "/admin", follow_redirects=False)
    assert resp.status_code == 404
    resp = httpx.get(server.base_url + "/admin/login", follow_redirects=False)
    assert resp.status_code == 404


def test_login_required_redirects(server_factory):
    server = server_factory(**ADMIN_ENV)
    resp = httpx.get(server.base_url + "/admin/buckets", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"


def test_login_wrong_password(server_factory):
    server = server_factory(**ADMIN_ENV)
    resp = httpx.post(
        server.base_url + "/admin/login",
        data={"username": "root", "password": "nope"},
        follow_redirects=False,
    )
    assert resp.status_code == 401


def test_login_success_and_dashboard(server_factory):
    server = server_factory(**ADMIN_ENV)
    client = _login(server.base_url)
    resp = client.get("/admin/buckets", follow_redirects=True)
    assert resp.status_code == 200
    assert "Buckets" in resp.text


def test_bucket_create_and_delete_refuses_non_empty(server_factory):
    server = server_factory(**ADMIN_ENV)
    client = _login(server.base_url)

    # Create a bucket and a user granted to it.
    client.post("/admin/buckets/create", data={"name": "data"})
    listing = client.get("/admin/buckets").text
    assert "data" in listing

    create_resp = client.post("/admin/users/create", data={"grants": "data"})
    key = re.search(r"Access key id: <code>([^<]+)</code>", create_resp.text).group(1)
    secret = re.search(r"Secret access key: <code>([^<]+)</code>", create_resp.text).group(1)

    # Put an object with that user so the bucket is non-empty.
    s3 = make_s3_client(server.base_url, key, secret)
    s3.put_object(Bucket="data", Key="k", Body=b"x")

    # Admin delete of non-empty bucket is refused.
    resp = client.post("/admin/buckets/data/delete", follow_redirects=False)
    assert resp.status_code == 409
    assert "not empty" in resp.text


def test_secret_shown_once(server_factory):
    server = server_factory(**ADMIN_ENV)
    client = _login(server.base_url)
    create_resp = client.post("/admin/users/create", data={"grants": ""})
    secret = re.search(r"Secret access key: <code>([^<]+)</code>", create_resp.text).group(1)
    assert secret

    # Find the user detail link and confirm the secret is not retrievable there.
    user_path = re.search(r'href="(/admin/users/[0-9a-f]+)"', create_resp.text).group(1)
    detail = client.get(user_path).text
    assert secret not in detail
    assert "not retrievable" in detail


def test_created_user_can_access_granted_bucket(server_factory):
    server = server_factory(**ADMIN_ENV)
    client = _login(server.base_url)
    client.post("/admin/buckets/create", data={"name": "mybucket"})
    create_resp = client.post("/admin/users/create", data={"grants": "mybucket"})
    key = re.search(r"Access key id: <code>([^<]+)</code>", create_resp.text).group(1)
    secret = re.search(r"Secret access key: <code>([^<]+)</code>", create_resp.text).group(1)

    s3 = make_s3_client(server.base_url, key, secret)
    s3.put_object(Bucket="mybucket", Key="hello", Body=b"world")
    assert s3.get_object(Bucket="mybucket", Key="hello")["Body"].read() == b"world"

    # Cannot touch an ungranted bucket.
    client.post("/admin/buckets/create", data={"name": "other"})
    with pytest.raises(ClientError) as ei:
        s3.get_object(Bucket="other", Key="hello")
    assert ei.value.response["Error"]["Code"] == "AccessDenied"


def test_deleted_user_key_is_invalid(server_factory):
    server = server_factory(**ADMIN_ENV)  # devAuth off
    client = _login(server.base_url)
    client.post("/admin/buckets/create", data={"name": "bucket1"})
    create_resp = client.post("/admin/users/create", data={"grants": "bucket1"})
    key = re.search(r"Access key id: <code>([^<]+)</code>", create_resp.text).group(1)
    secret = re.search(r"Secret access key: <code>([^<]+)</code>", create_resp.text).group(1)
    user_path = re.search(r'href="(/admin/users/[0-9a-f]+)"', create_resp.text).group(1)

    s3 = make_s3_client(server.base_url, key, secret)
    s3.put_object(Bucket="bucket1", Key="k", Body=b"x")  # works while user exists

    user_id = user_path.rsplit("/", 1)[-1]
    client.post(f"/admin/users/{user_id}/delete")

    s3b = make_s3_client(server.base_url, key, secret)
    with pytest.raises(ClientError) as ei:
        s3b.put_object(Bucket="bucket1", Key="k2", Body=b"x")
    assert ei.value.response["Error"]["Code"] == "InvalidAccessKeyId"
