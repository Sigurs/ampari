"""Builders for S3 success-response XML documents, plus the one parser we need
(the CompleteMultipartUpload request body)."""

from __future__ import annotations

from datetime import datetime
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from ampari.s3.errors import S3Error

S3_NS = "http://s3.amazonaws.com/doc/2006-03-01/"

# The CompleteMultipartUpload body is a flat list of up to 10000 parts; cap the
# parse so a hostile or runaway body cannot exhaust memory.
MAX_COMPLETE_XML_BYTES = 8 * 1024 * 1024


def _iso(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y-%m-%dT%H:%M:%S.000Z")


def list_buckets(owner_id: str, owner_name: str, buckets: list[tuple[str, datetime]]) -> str:
    entries = "".join(
        f"<Bucket><Name>{escape(name)}</Name><CreationDate>{_iso(created)}</CreationDate></Bucket>"
        for name, created in buckets
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<ListAllMyBucketsResult xmlns="{S3_NS}">'
        f"<Owner><ID>{escape(owner_id)}</ID><DisplayName>{escape(owner_name)}</DisplayName></Owner>"
        f"<Buckets>{entries}</Buckets>"
        "</ListAllMyBucketsResult>"
    )


def bucket_location(region: str) -> str:
    # S3 reports the empty body for us-east-1; otherwise the region constraint.
    constraint = "" if region == "us-east-1" else escape(region)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<LocationConstraint xmlns="{S3_NS}">{constraint}</LocationConstraint>'
    )


def copy_object_result(etag: str, last_modified: datetime) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<CopyObjectResult xmlns="{S3_NS}">'
        f"<LastModified>{_iso(last_modified)}</LastModified>"
        f"<ETag>&quot;{escape(etag)}&quot;</ETag>"
        "</CopyObjectResult>"
    )


def list_objects_v2(
    *,
    bucket: str,
    prefix: str,
    delimiter: str,
    max_keys: int,
    is_truncated: bool,
    next_token: str | None,
    contents: list[dict],
    common_prefixes: list[str],
    key_count: int,
    continuation_token: str | None,
    start_after: str | None,
) -> str:
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<ListBucketResult xmlns="{S3_NS}">',
        f"<Name>{escape(bucket)}</Name>",
        f"<Prefix>{escape(prefix)}</Prefix>",
        f"<MaxKeys>{max_keys}</MaxKeys>",
        f"<KeyCount>{key_count}</KeyCount>",
        f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>",
    ]
    if delimiter:
        parts.append(f"<Delimiter>{escape(delimiter)}</Delimiter>")
    if continuation_token:
        parts.append(f"<ContinuationToken>{escape(continuation_token)}</ContinuationToken>")
    if start_after:
        parts.append(f"<StartAfter>{escape(start_after)}</StartAfter>")
    if is_truncated and next_token:
        parts.append(f"<NextContinuationToken>{escape(next_token)}</NextContinuationToken>")
    for item in contents:
        parts.append(
            "<Contents>"
            f"<Key>{escape(item['key'])}</Key>"
            f"<LastModified>{_iso(item['last_modified'])}</LastModified>"
            f"<ETag>&quot;{escape(item['etag'])}&quot;</ETag>"
            f"<Size>{item['size']}</Size>"
            "<StorageClass>STANDARD</StorageClass>"
            "</Contents>"
        )
    for cp in common_prefixes:
        parts.append(f"<CommonPrefixes><Prefix>{escape(cp)}</Prefix></CommonPrefixes>")
    parts.append("</ListBucketResult>")
    return "".join(parts)


# -- multipart upload -------------------------------------------------------


def initiate_multipart_upload_result(bucket: str, key: str, upload_id: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<InitiateMultipartUploadResult xmlns="{S3_NS}">'
        f"<Bucket>{escape(bucket)}</Bucket>"
        f"<Key>{escape(key)}</Key>"
        f"<UploadId>{escape(upload_id)}</UploadId>"
        "</InitiateMultipartUploadResult>"
    )


def complete_multipart_upload_result(location: str, bucket: str, key: str, etag: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<CompleteMultipartUploadResult xmlns="{S3_NS}">'
        f"<Location>{escape(location)}</Location>"
        f"<Bucket>{escape(bucket)}</Bucket>"
        f"<Key>{escape(key)}</Key>"
        f"<ETag>&quot;{escape(etag)}&quot;</ETag>"
        "</CompleteMultipartUploadResult>"
    )


def list_parts_result(
    *,
    bucket: str,
    key: str,
    upload_id: str,
    max_parts: int,
    part_number_marker: int,
    next_part_number_marker: int | None,
    is_truncated: bool,
    parts: list[dict],
) -> str:
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<ListPartsResult xmlns="{S3_NS}">',
        f"<Bucket>{escape(bucket)}</Bucket>",
        f"<Key>{escape(key)}</Key>",
        f"<UploadId>{escape(upload_id)}</UploadId>",
        f"<PartNumberMarker>{part_number_marker}</PartNumberMarker>",
    ]
    if is_truncated and next_part_number_marker is not None:
        out.append(f"<NextPartNumberMarker>{next_part_number_marker}</NextPartNumberMarker>")
    out.append(f"<MaxParts>{max_parts}</MaxParts>")
    out.append(f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>")
    out.append("<StorageClass>STANDARD</StorageClass>")
    for p in parts:
        out.append(
            "<Part>"
            f"<PartNumber>{p['part_number']}</PartNumber>"
            f"<LastModified>{_iso(p['last_modified'])}</LastModified>"
            f"<ETag>&quot;{escape(p['etag'])}&quot;</ETag>"
            f"<Size>{p['size']}</Size>"
            "</Part>"
        )
    out.append("</ListPartsResult>")
    return "".join(out)


def list_multipart_uploads_result(
    *,
    bucket: str,
    prefix: str,
    key_marker: str,
    upload_id_marker: str,
    next_key_marker: str | None,
    next_upload_id_marker: str | None,
    max_uploads: int,
    is_truncated: bool,
    uploads: list[dict],
) -> str:
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<ListMultipartUploadsResult xmlns="{S3_NS}">',
        f"<Bucket>{escape(bucket)}</Bucket>",
        f"<KeyMarker>{escape(key_marker)}</KeyMarker>",
        f"<UploadIdMarker>{escape(upload_id_marker)}</UploadIdMarker>",
    ]
    if is_truncated and next_key_marker is not None:
        out.append(f"<NextKeyMarker>{escape(next_key_marker)}</NextKeyMarker>")
        out.append(
            f"<NextUploadIdMarker>{escape(next_upload_id_marker or '')}</NextUploadIdMarker>"
        )
    out.append(f"<Prefix>{escape(prefix)}</Prefix>")
    out.append(f"<MaxUploads>{max_uploads}</MaxUploads>")
    out.append(f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>")
    for u in uploads:
        out.append(
            "<Upload>"
            f"<Key>{escape(u['key'])}</Key>"
            f"<UploadId>{escape(u['upload_id'])}</UploadId>"
            f"<Initiated>{_iso(u['initiated'])}</Initiated>"
            "<StorageClass>STANDARD</StorageClass>"
            "</Upload>"
        )
    out.append("</ListMultipartUploadsResult>")
    return "".join(out)


def _local(tag: str) -> str:
    """Local element name, dropping any ``{namespace}`` prefix."""
    return tag.rsplit("}", 1)[-1]


def parse_complete_multipart_upload(body: bytes) -> list[tuple[int, str]]:
    """Parse a CompleteMultipartUpload body into ``[(part_number, etag), ...]``.

    Tolerates namespaced or bare elements. Raises ``MalformedXML`` on an
    oversized body, a parse failure, or a malformed Part entry.
    """
    if len(body) > MAX_COMPLETE_XML_BYTES:
        raise S3Error("MalformedXML", "the completion request body is too large")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise S3Error("MalformedXML", "the completion request body was not valid XML") from exc

    parts: list[tuple[int, str]] = []
    for el in root:
        if _local(el.tag) != "Part":
            continue
        part_number_text: str | None = None
        etag_text: str | None = None
        for child in el:
            name = _local(child.tag)
            if name == "PartNumber":
                part_number_text = child.text
            elif name == "ETag":
                etag_text = child.text
        if part_number_text is None or etag_text is None:
            raise S3Error("MalformedXML", "a Part is missing PartNumber or ETag")
        try:
            part_number = int(part_number_text.strip())
        except ValueError:
            raise S3Error("MalformedXML", "a Part had a non-integer PartNumber") from None
        parts.append((part_number, etag_text.strip()))
    return parts
