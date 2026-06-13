"""End-to-end multipart upload tests driving the real server with boto3."""

from __future__ import annotations

import hashlib
import urllib.request

import pytest
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import ClientError
from tests.conftest import make_s3_client

MIB = 1024 * 1024


def client_for(server, bucket: str):
    return make_s3_client(server.base_url, bucket, bucket)


def _seq_bytes(n: int, seed: int = 0) -> bytes:
    return bytes((i + seed) % 256 for i in range(n))


def _multipart_etag(parts: list[bytes]) -> str:
    digest = hashlib.md5(b"".join(hashlib.md5(p).digest() for p in parts)).hexdigest()
    return f"{digest}-{len(parts)}"


def _make_multipart(
    c, bucket, key, parts, *, content_type="application/octet-stream", metadata=None
):
    cmu = c.create_multipart_upload(
        Bucket=bucket, Key=key, ContentType=content_type, Metadata=metadata or {}
    )
    uid = cmu["UploadId"]
    manifest = []
    for i, pb in enumerate(parts, start=1):
        etag = c.upload_part(Bucket=bucket, Key=key, PartNumber=i, UploadId=uid, Body=pb)["ETag"]
        manifest.append({"ETag": etag, "PartNumber": i})
    res = c.complete_multipart_upload(
        Bucket=bucket, Key=key, UploadId=uid, MultipartUpload={"Parts": manifest}
    )
    return uid, res


# -- 6.1 happy path ---------------------------------------------------------


def test_transfer_manager_upload_roundtrip(dev_server, tmp_path):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    data = _seq_bytes(12 * MIB)
    path = tmp_path / "big.bin"
    path.write_bytes(data)

    cfg = TransferConfig(multipart_threshold=5 * MIB, multipart_chunksize=5 * MIB)
    c.upload_file(
        str(path),
        "projectx",
        "big",
        Config=cfg,
        ExtraArgs={"ContentType": "application/x-custom", "Metadata": {"author": "alice"}},
    )

    chunks = [data[i : i + 5 * MIB] for i in range(0, len(data), 5 * MIB)]
    expected_etag = _multipart_etag(chunks)

    got = c.get_object(Bucket="projectx", Key="big")
    assert got["Body"].read() == data
    assert got["ContentType"] == "application/x-custom"
    assert got["Metadata"]["author"] == "alice"
    assert got["ETag"].strip('"') == expected_etag
    assert got["ETag"].strip('"').endswith("-3")

    head = c.head_object(Bucket="projectx", Key="big")
    assert head["ETag"].strip('"') == expected_etag
    assert head["ContentLength"] == len(data)


# -- 6.2 segment reads ------------------------------------------------------


def test_segment_range_reads(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    p1 = _seq_bytes(5 * MIB, seed=1)
    p2 = _seq_bytes(5 * MIB, seed=2)
    p3 = _seq_bytes(3 * MIB, seed=3)
    data = p1 + p2 + p3
    _make_multipart(c, "projectx", "seg", [p1, p2, p3])

    # Full GET.
    assert c.get_object(Bucket="projectx", Key="seg")["Body"].read() == data

    def rng(spec):
        return c.get_object(Bucket="projectx", Key="seg", Range=spec)["Body"].read()

    # Starts inside the first segment.
    assert rng("bytes=10-99") == data[10:100]
    # Ends inside the second segment, starts in the first (spans boundary 1->2).
    assert rng(f"bytes={5 * MIB - 4}-{5 * MIB + 3}") == data[5 * MIB - 4 : 5 * MIB + 4]
    # Spans the 2->3 boundary.
    assert rng(f"bytes={10 * MIB - 5}-{10 * MIB + 5}") == data[10 * MIB - 5 : 10 * MIB + 6]
    # Ends exactly at the last byte.
    assert rng(f"bytes={len(data) - 10}-{len(data) - 1}") == data[-10:]
    # Suffix range (last N bytes), crossing the final boundary.
    assert rng(f"bytes=-{3 * MIB + 50}") == data[-(3 * MIB + 50) :]


# -- 6.4 lifecycle ----------------------------------------------------------


def test_abort_releases_and_unknown_upload_errors(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="ab")
    uid = cmu["UploadId"]
    c.upload_part(Bucket="projectx", Key="ab", PartNumber=1, UploadId=uid, Body=_seq_bytes(6 * MIB))

    c.abort_multipart_upload(Bucket="projectx", Key="ab", UploadId=uid)

    listing = c.list_multipart_uploads(Bucket="projectx")
    assert listing.get("Uploads", []) == []

    for op in (
        lambda: c.list_parts(Bucket="projectx", Key="ab", UploadId=uid),
        lambda: c.upload_part(
            Bucket="projectx", Key="ab", PartNumber=1, UploadId=uid, Body=b"x" * (6 * MIB)
        ),
        lambda: c.abort_multipart_upload(Bucket="projectx", Key="ab", UploadId=uid),
        lambda: c.complete_multipart_upload(
            Bucket="projectx",
            Key="ab",
            UploadId=uid,
            MultipartUpload={"Parts": [{"ETag": "x", "PartNumber": 1}]},
        ),
    ):
        with pytest.raises(ClientError) as ei:
            op()
        assert ei.value.response["Error"]["Code"] == "NoSuchUpload"
        assert ei.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


def test_unknown_upload_id_from_the_start(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    with pytest.raises(ClientError) as ei:
        c.list_parts(Bucket="projectx", Key="k", UploadId="deadbeef")
    assert ei.value.response["Error"]["Code"] == "NoSuchUpload"


def test_complete_makes_upload_id_unusable(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    uid, _ = _make_multipart(c, "projectx", "done", [_seq_bytes(6 * MIB), _seq_bytes(1 * MIB)])
    with pytest.raises(ClientError) as ei:
        c.list_parts(Bucket="projectx", Key="done", UploadId=uid)
    assert ei.value.response["Error"]["Code"] == "NoSuchUpload"


def test_part_reupload_replaces_bytes(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="re")
    uid = cmu["UploadId"]
    first = _seq_bytes(6 * MIB, seed=1)
    second = _seq_bytes(6 * MIB, seed=9)
    c.upload_part(Bucket="projectx", Key="re", PartNumber=1, UploadId=uid, Body=first)
    etag2 = c.upload_part(Bucket="projectx", Key="re", PartNumber=1, UploadId=uid, Body=second)[
        "ETag"
    ]
    tail = _seq_bytes(1 * MIB, seed=5)
    etag_tail = c.upload_part(Bucket="projectx", Key="re", PartNumber=2, UploadId=uid, Body=tail)[
        "ETag"
    ]
    c.complete_multipart_upload(
        Bucket="projectx",
        Key="re",
        UploadId=uid,
        MultipartUpload={
            "Parts": [{"ETag": etag2, "PartNumber": 1}, {"ETag": etag_tail, "PartNumber": 2}]
        },
    )
    assert c.get_object(Bucket="projectx", Key="re")["Body"].read() == second + tail


def test_devauth_autocreates_bucket_on_create_multipart(dev_server):
    c = client_for(dev_server, "freshmp")
    cmu = c.create_multipart_upload(Bucket="freshmp", Key="k")
    assert cmu["UploadId"]
    # Bucket now exists and a full multipart round-trips.
    _make_multipart(c, "freshmp", "k", [_seq_bytes(6 * MIB), _seq_bytes(1 * MIB)])
    expected = _seq_bytes(6 * MIB) + _seq_bytes(1 * MIB)
    assert c.get_object(Bucket="freshmp", Key="k")["Body"].read() == expected


# -- 6.5 validation ---------------------------------------------------------


def test_invalid_part_wrong_etag_keeps_upload_open(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="v")
    uid = cmu["UploadId"]
    good = c.upload_part(
        Bucket="projectx", Key="v", PartNumber=1, UploadId=uid, Body=_seq_bytes(6 * MIB)
    )["ETag"]

    with pytest.raises(ClientError) as ei:
        c.complete_multipart_upload(
            Bucket="projectx",
            Key="v",
            UploadId=uid,
            MultipartUpload={"Parts": [{"ETag": "0" * 32, "PartNumber": 1}]},
        )
    assert ei.value.response["Error"]["Code"] == "InvalidPart"

    # Upload remained open: retry with the correct ETag succeeds.
    c.complete_multipart_upload(
        Bucket="projectx",
        Key="v",
        UploadId=uid,
        MultipartUpload={"Parts": [{"ETag": good, "PartNumber": 1}]},
    )
    assert len(c.get_object(Bucket="projectx", Key="v")["Body"].read()) == 6 * MIB


def test_invalid_part_order(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="o")
    uid = cmu["UploadId"]
    e1 = c.upload_part(
        Bucket="projectx", Key="o", PartNumber=1, UploadId=uid, Body=_seq_bytes(6 * MIB)
    )["ETag"]
    e2 = c.upload_part(
        Bucket="projectx", Key="o", PartNumber=2, UploadId=uid, Body=_seq_bytes(6 * MIB, seed=1)
    )["ETag"]
    with pytest.raises(ClientError) as ei:
        c.complete_multipart_upload(
            Bucket="projectx",
            Key="o",
            UploadId=uid,
            MultipartUpload={
                "Parts": [{"ETag": e2, "PartNumber": 2}, {"ETag": e1, "PartNumber": 1}]
            },
        )
    assert ei.value.response["Error"]["Code"] == "InvalidPartOrder"


def test_entity_too_small(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="s")
    uid = cmu["UploadId"]
    e1 = c.upload_part(
        Bucket="projectx", Key="s", PartNumber=1, UploadId=uid, Body=_seq_bytes(1 * MIB)
    )["ETag"]
    e2 = c.upload_part(
        Bucket="projectx", Key="s", PartNumber=2, UploadId=uid, Body=_seq_bytes(1 * MIB, seed=1)
    )["ETag"]
    with pytest.raises(ClientError) as ei:
        c.complete_multipart_upload(
            Bucket="projectx",
            Key="s",
            UploadId=uid,
            MultipartUpload={
                "Parts": [{"ETag": e1, "PartNumber": 1}, {"ETag": e2, "PartNumber": 2}]
            },
        )
    assert ei.value.response["Error"]["Code"] == "EntityTooSmall"


def test_malformed_xml_via_presigned_post(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="m")
    uid = cmu["UploadId"]
    c.upload_part(Bucket="projectx", Key="m", PartNumber=1, UploadId=uid, Body=_seq_bytes(6 * MIB))

    url = c.generate_presigned_url(
        "complete_multipart_upload",
        Params={"Bucket": "projectx", "Key": "m", "UploadId": uid},
        ExpiresIn=300,
    )
    req = urllib.request.Request(url, data=b"<not valid xml", method="POST")
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req)
    assert ei.value.code == 400
    assert b"MalformedXML" in ei.value.read()

    # Upload is still open afterwards.
    assert c.list_parts(Bucket="projectx", Key="m", UploadId=uid)["Parts"][0]["PartNumber"] == 1


# -- 6.6 listing ------------------------------------------------------------


def test_list_parts_pagination(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    cmu = c.create_multipart_upload(Bucket="projectx", Key="lp")
    uid = cmu["UploadId"]
    for i in range(1, 6):
        c.upload_part(
            Bucket="projectx",
            Key="lp",
            PartNumber=i,
            UploadId=uid,
            Body=_seq_bytes(6 * MIB, seed=i),
        )

    seen = []
    marker = 0
    while True:
        resp = c.list_parts(
            Bucket="projectx", Key="lp", UploadId=uid, MaxParts=2, PartNumberMarker=marker
        )
        seen.extend(p["PartNumber"] for p in resp.get("Parts", []))
        if resp.get("IsTruncated"):
            marker = resp["NextPartNumberMarker"]
        else:
            break
    assert seen == [1, 2, 3, 4, 5]


def test_list_multipart_uploads_prefix_and_markers(dev_server):
    c = client_for(dev_server, "projectx")
    c.create_bucket(Bucket="projectx")
    keys = ["a/1", "a/2", "b/1"]
    for k in keys:
        c.create_multipart_upload(Bucket="projectx", Key=k)

    resp = c.list_multipart_uploads(Bucket="projectx", Prefix="a/")
    assert sorted(u["Key"] for u in resp["Uploads"]) == ["a/1", "a/2"]

    # Pagination over all uploads with MaxUploads=1.
    seen = []
    key_marker = ""
    uid_marker = ""
    while True:
        kwargs = {"Bucket": "projectx", "MaxUploads": 1}
        if key_marker:
            kwargs["KeyMarker"] = key_marker
        if uid_marker:
            kwargs["UploadIdMarker"] = uid_marker
        resp = c.list_multipart_uploads(**kwargs)
        seen.extend(u["Key"] for u in resp.get("Uploads", []))
        if resp.get("IsTruncated"):
            key_marker = resp["NextKeyMarker"]
            uid_marker = resp.get("NextUploadIdMarker", "")
        else:
            break
    assert sorted(seen) == sorted(keys)
    assert len(seen) == len(set(seen))
