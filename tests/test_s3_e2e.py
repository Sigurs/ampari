"""End-to-end S3 API tests driving the real server with boto3 (devAuth mode)."""

from __future__ import annotations

import urllib.request

import pytest
from botocore.exceptions import ClientError
from tests.conftest import make_s3_client


def client_for(server, bucket: str):
    # devAuth: access key id == secret == bucket name.
    return make_s3_client(server.base_url, bucket, bucket)


def test_put_get_roundtrip_with_metadata(dev_server):
    c = client_for(dev_server, "projectx")
    body = b"hello ampari"
    put = c.put_object(
        Bucket="projectx",
        Key="dir/file.txt",
        Body=body,
        ContentType="text/plain",
        Metadata={"author": "alice", "purpose": "test"},
    )
    etag = put["ETag"]

    got = c.get_object(Bucket="projectx", Key="dir/file.txt")
    assert got["Body"].read() == body
    assert got["ContentType"] == "text/plain"
    assert got["ETag"] == etag
    assert got["Metadata"]["author"] == "alice"
    assert got["Metadata"]["purpose"] == "test"


def test_get_missing_key_raises_nosuchkey(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    with pytest.raises(ClientError) as ei:
        c.get_object(Bucket="projectx", Key="nope")
    assert ei.value.response["Error"]["Code"] == "NoSuchKey"
    assert ei.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


def test_head_missing_bucket_404(dev_server):
    c = client_for(dev_server, "ghostbucket")
    with pytest.raises(ClientError) as ei:
        c.head_bucket(Bucket="ghostbucket")
    assert ei.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


def test_create_and_list_buckets(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    listing = c.list_buckets()
    names = [b["Name"] for b in listing["Buckets"]]
    assert names == ["projectx"]  # devAuth credential only sees its own bucket


def test_delete_non_empty_bucket_conflict(dev_server):
    c = client_for(dev_server, "projectx")
    c.put_object(Bucket="projectx", Key="k", Body=b"x")
    with pytest.raises(ClientError) as ei:
        c.delete_bucket(Bucket="projectx")
    assert ei.value.response["Error"]["Code"] == "BucketNotEmpty"
    assert ei.value.response["ResponseMetadata"]["HTTPStatusCode"] == 409


def test_delete_object_then_bucket(dev_server):
    c = client_for(dev_server, "projectx")
    c.put_object(Bucket="projectx", Key="k", Body=b"x")
    c.delete_object(Bucket="projectx", Key="k")
    c.delete_bucket(Bucket="projectx")
    with pytest.raises(ClientError):
        c.head_bucket(Bucket="projectx")


def test_range_read(dev_server):
    c = client_for(dev_server, "projectx")
    c.put_object(Bucket="projectx", Key="r", Body=b"0123456789")
    got = c.get_object(Bucket="projectx", Key="r", Range="bytes=0-4")
    assert got["Body"].read() == b"01234"
    assert got["ResponseMetadata"]["HTTPStatusCode"] == 206
    assert got["ContentRange"] == "bytes 0-4/10"


def test_list_with_prefix_and_delimiter(dev_server):
    c = client_for(dev_server, "projectx")
    for key in ["a/1.txt", "a/2.txt", "b/1.txt", "top.txt"]:
        c.put_object(Bucket="projectx", Key=key, Body=b"x")
    resp = c.list_objects_v2(Bucket="projectx", Delimiter="/")
    prefixes = sorted(p["Prefix"] for p in resp.get("CommonPrefixes", []))
    contents = sorted(o["Key"] for o in resp.get("Contents", []))
    assert prefixes == ["a/", "b/"]
    assert contents == ["top.txt"]


def test_list_pagination(dev_server):
    c = client_for(dev_server, "projectx")
    keys = [f"k{i:03d}" for i in range(10)]
    for k in keys:
        c.put_object(Bucket="projectx", Key=k, Body=b"x")

    seen = []
    token = None
    while True:
        kwargs = {"Bucket": "projectx", "MaxKeys": 3}
        if token:
            kwargs["ContinuationToken"] = token
        resp = c.list_objects_v2(**kwargs)
        seen.extend(o["Key"] for o in resp.get("Contents", []))
        if resp.get("IsTruncated"):
            token = resp["NextContinuationToken"]
        else:
            break
    assert seen == sorted(keys)
    assert len(seen) == len(set(seen))  # each key exactly once


def test_copy_object(dev_server):
    c = client_for(dev_server, "projectx")
    c.put_object(Bucket="projectx", Key="src", Body=b"copy me", ContentType="text/plain")
    c.copy_object(Bucket="projectx", Key="dst", CopySource="projectx/src")
    got = c.get_object(Bucket="projectx", Key="dst")
    assert got["Body"].read() == b"copy me"


def test_get_bucket_location(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    loc = c.get_bucket_location(Bucket="projectx")
    assert loc["LocationConstraint"] == "local"


def test_presigned_get(dev_server):
    c = client_for(dev_server, "projectx")
    c.put_object(Bucket="projectx", Key="pre", Body=b"presigned-body")
    url = c.generate_presigned_url(
        "get_object", Params={"Bucket": "projectx", "Key": "pre"}, ExpiresIn=300
    )
    with urllib.request.urlopen(url) as resp:
        assert resp.status == 200
        assert resp.read() == b"presigned-body"


def test_presigned_put(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    url = c.generate_presigned_url(
        "put_object", Params={"Bucket": "projectx", "Key": "up"}, ExpiresIn=300
    )
    req = urllib.request.Request(url, data=b"uploaded", method="PUT")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
    got = c.get_object(Bucket="projectx", Key="up")
    assert got["Body"].read() == b"uploaded"


def test_devauth_cross_bucket_denied(dev_server):
    c = client_for(dev_server, "projectx")
    with pytest.raises(ClientError) as ei:
        c.get_object(Bucket="projecty", Key="k")
    assert ei.value.response["Error"]["Code"] == "AccessDenied"
    assert ei.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403


def test_devauth_first_use_creates_bucket(dev_server):
    c = client_for(dev_server, "freshbucket")
    c.put_object(Bucket="freshbucket", Key="k", Body=b"auto")
    got = c.get_object(Bucket="freshbucket", Key="k")
    assert got["Body"].read() == b"auto"
