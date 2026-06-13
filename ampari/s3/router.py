"""S3-compatible HTTP routes (path-style addressing, single region)."""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.responses import Response, StreamingResponse
from starlette.requests import Request

from ampari import buckets as bucket_ops
from ampari.auth import AuthContext, authenticate
from ampari.config import Settings
from ampari.models import Bucket, Object
from ampari.s3 import xml
from ampari.s3.errors import S3Error

MAX_KEY_BYTES = 1024


def register_s3(app: FastAPI) -> None:
    router = S3Router()
    router.register(app)


class S3Router:
    def register(self, app: FastAPI) -> None:
        app.add_api_route("/", self.list_buckets, methods=["GET"], include_in_schema=False)
        app.add_api_route(
            "/{bucket}",
            self.bucket_dispatch,
            methods=["GET", "PUT", "DELETE", "HEAD"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/{bucket}/{key:path}",
            self.object_dispatch,
            methods=["GET", "PUT", "POST", "DELETE", "HEAD"],
            include_in_schema=False,
        )

    # -- shared helpers -------------------------------------------------------

    def _settings(self, request: Request) -> Settings:
        return request.app.state.settings

    async def _logged(
        self,
        request: Request,
        operation: str,
        bucket_name: str | None,
        object_key: str | None,
        fn: Callable[[], Awaitable[Response]],
    ) -> Response:
        """Run a handler and emit a per-bucket access log entry if enabled."""
        status = 500
        try:
            resp = await fn()
            status = resp.status_code
            return resp
        except S3Error as exc:
            resp = exc.to_response()
            status = resp.status_code
            return resp
        finally:
            await self._maybe_log_access(request, operation, bucket_name, object_key, status)

    async def _maybe_log_access(
        self,
        request: Request,
        operation: str,
        bucket_name: str | None,
        object_key: str | None,
        status: int,
    ) -> None:
        if not bucket_name:
            return
        sm = request.app.state.sessionmaker
        async with sm() as session:
            bucket = await bucket_ops.get_bucket(session, bucket_name)
            if bucket is None or not bucket.access_logging:
                return
        request.app.state.audit.access(
            access_key_id=getattr(request.state, "access_key_id", None),
            operation=operation,
            bucket=bucket_name,
            object_key=object_key,
            status=status,
        )

    async def _authorize(
        self,
        request: Request,
        session,
        bucket_name: str | None,
    ) -> AuthContext:
        settings = self._settings(request)
        auth = await authenticate(request, session, settings)
        if bucket_name is not None and not auth.can_access(bucket_name):
            raise S3Error(
                "AccessDenied", "access to this bucket is denied", resource=f"/{bucket_name}"
            )
        return auth

    async def _require_bucket(self, session, name: str) -> Bucket:
        bucket = await bucket_ops.get_bucket(session, name)
        if bucket is None:
            raise S3Error(
                "NoSuchBucket", "the specified bucket does not exist", resource=f"/{name}"
            )
        return bucket

    # -- bucket-level dispatch ------------------------------------------------

    async def list_buckets(self, request: Request) -> Response:
        sm = request.app.state.sessionmaker
        async with sm() as session:
            try:
                auth = await self._authorize(request, session, None)
                all_buckets = await bucket_ops.list_buckets(session)
                visible = [b for b in all_buckets if auth.can_access(b.name)]
                body = xml.list_buckets(
                    owner_id=auth.access_key_id,
                    owner_name=auth.access_key_id,
                    buckets=[(b.name, b.created_at) for b in visible],
                )
                return Response(content=body, media_type="application/xml")
            except S3Error as exc:
                return exc.to_response()

    async def bucket_dispatch(self, request: Request, bucket: str) -> Response:
        method = request.method
        if method == "GET" and "location" in request.query_params:
            return await self._logged(
                request,
                "GetBucketLocation",
                bucket,
                None,
                lambda: self._get_bucket_location(request, bucket),
            )
        if method == "GET" and "uploads" in request.query_params:
            return await self._logged(
                request,
                "ListMultipartUploads",
                bucket,
                None,
                lambda: self._list_multipart_uploads(request, bucket),
            )
        if method == "GET":
            return await self._logged(
                request, "ListObjectsV2", bucket, None, lambda: self._list_objects(request, bucket)
            )
        if method == "PUT":
            return await self._logged(
                request, "CreateBucket", bucket, None, lambda: self._create_bucket(request, bucket)
            )
        if method == "DELETE":
            return await self._logged(
                request, "DeleteBucket", bucket, None, lambda: self._delete_bucket(request, bucket)
            )
        if method == "HEAD":
            return await self._logged(
                request, "HeadBucket", bucket, None, lambda: self._head_bucket(request, bucket)
            )
        raise S3Error("MethodNotAllowed", "method not allowed")

    async def _create_bucket(self, request: Request, bucket: str) -> Response:
        sm = request.app.state.sessionmaker
        if not bucket_ops.is_valid_bucket_name(bucket):
            raise S3Error(
                "InvalidBucketName", "the specified bucket name is invalid", resource=f"/{bucket}"
            )
        async with sm() as session:
            auth = await self._authorize(request, session, bucket)
            existing = await bucket_ops.get_bucket(session, bucket)
            if existing is not None:
                # Idempotent for the owner in this single-tenant model.
                return Response(status_code=200, headers={"Location": f"/{bucket}"})
            if not auth.can_access(bucket):
                raise S3Error("AccessDenied", "access denied", resource=f"/{bucket}")
            await bucket_ops.create_bucket(session, bucket)
            return Response(status_code=200, headers={"Location": f"/{bucket}"})

    async def _delete_bucket(self, request: Request, bucket: str) -> Response:
        sm = request.app.state.sessionmaker
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            count = await bucket_ops.count_objects(session, b.id)
            if count > 0:
                raise S3Error(
                    "BucketNotEmpty",
                    "the bucket you tried to delete is not empty",
                    resource=f"/{bucket}",
                )
            await bucket_ops.delete_bucket(session, b)
            return Response(status_code=204)

    async def _head_bucket(self, request: Request, bucket: str) -> Response:
        sm = request.app.state.sessionmaker
        async with sm() as session:
            await self._authorize(request, session, bucket)
            await self._require_bucket(session, bucket)
            return Response(status_code=200)

    async def _get_bucket_location(self, request: Request, bucket: str) -> Response:
        sm = request.app.state.sessionmaker
        async with sm() as session:
            await self._authorize(request, session, bucket)
            await self._require_bucket(session, bucket)
        body = xml.bucket_location(self._settings(request).region)
        return Response(content=body, media_type="application/xml")

    # -- object-level dispatch ------------------------------------------------

    async def object_dispatch(self, request: Request, bucket: str, key: str) -> Response:
        method = request.method
        if len(key.encode("utf-8")) > MAX_KEY_BYTES:
            return S3Error(
                "InvalidArgument", "key too long", resource=f"/{bucket}/{key}"
            ).to_response()
        qp = request.query_params
        if method == "POST" and "uploads" in qp:
            return await self._logged(
                request,
                "CreateMultipartUpload",
                bucket,
                key,
                lambda: self._create_multipart_upload(request, bucket, key),
            )
        if method == "POST" and "uploadId" in qp:
            return await self._logged(
                request,
                "CompleteMultipartUpload",
                bucket,
                key,
                lambda: self._complete_multipart_upload(request, bucket, key),
            )
        if method == "PUT" and "partNumber" in qp and "uploadId" in qp:
            return await self._logged(
                request, "UploadPart", bucket, key, lambda: self._upload_part(request, bucket, key)
            )
        if method == "GET" and "uploadId" in qp:
            return await self._logged(
                request, "ListParts", bucket, key, lambda: self._list_parts(request, bucket, key)
            )
        if method == "DELETE" and "uploadId" in qp:
            return await self._logged(
                request,
                "AbortMultipartUpload",
                bucket,
                key,
                lambda: self._abort_multipart_upload(request, bucket, key),
            )
        if method == "PUT":
            if request.headers.get("x-amz-copy-source"):
                return await self._logged(
                    request,
                    "CopyObject",
                    bucket,
                    key,
                    lambda: self._copy_object(request, bucket, key),
                )
            return await self._logged(
                request, "PutObject", bucket, key, lambda: self._put_object(request, bucket, key)
            )
        if method == "GET":
            return await self._logged(
                request,
                "GetObject",
                bucket,
                key,
                lambda: self._get_object(request, bucket, key, head=False),
            )
        if method == "HEAD":
            return await self._logged(
                request,
                "HeadObject",
                bucket,
                key,
                lambda: self._get_object(request, bucket, key, head=True),
            )
        if method == "DELETE":
            return await self._logged(
                request,
                "DeleteObject",
                bucket,
                key,
                lambda: self._delete_object(request, bucket, key),
            )
        raise S3Error("MethodNotAllowed", "method not allowed")

    async def _resolve_bucket_for_write(
        self, session, request: Request, auth: AuthContext, name: str
    ) -> Bucket:
        bucket = await bucket_ops.get_bucket(session, name)
        if bucket is not None:
            return bucket
        # devAuth: auto-create the bucket on first use.
        if auth.dev_synthetic and name == auth.access_key_id:
            return await bucket_ops.create_bucket(session, name)
        raise S3Error("NoSuchBucket", "the specified bucket does not exist", resource=f"/{name}")

    def _extract_metadata(self, request: Request) -> dict[str, str]:
        meta = {}
        for name, value in request.headers.items():
            lname = name.lower()
            if lname.startswith("x-amz-meta-"):
                meta[lname[len("x-amz-meta-") :]] = value
        return meta

    async def _put_object(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        objects = request.app.state.objects
        async with sm() as session:
            auth = await self._authorize(request, session, bucket)
            b = await self._resolve_bucket_for_write(session, request, auth, bucket)
            content_type = request.headers.get("content-type", "application/octet-stream")
            metadata = self._extract_metadata(request)
            result = await objects.put(session, b, key, request.stream(), content_type, metadata)
        return Response(status_code=200, headers={"ETag": f'"{result.etag}"'})

    async def _copy_object(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        objects = request.app.state.objects
        source = request.headers.get("x-amz-copy-source", "")
        source = unquote(source.lstrip("/"))
        if "/" not in source:
            raise S3Error("InvalidArgument", "invalid x-amz-copy-source")
        src_bucket_name, src_key = source.split("/", 1)
        async with sm() as session:
            auth = await self._authorize(request, session, bucket)
            if not auth.can_access(src_bucket_name):
                raise S3Error("AccessDenied", "access to the source bucket is denied")
            src_bucket = await self._require_bucket(session, src_bucket_name)
            dst_bucket = await self._resolve_bucket_for_write(session, request, auth, bucket)
            directive = request.headers.get("x-amz-metadata-directive", "COPY").upper()
            content_type = None
            metadata = None
            if directive == "REPLACE":
                content_type = request.headers.get("content-type", "application/octet-stream")
                metadata = self._extract_metadata(request)
            result = await objects.copy(
                session,
                src_bucket,
                src_key,
                dst_bucket,
                key,
                content_type=content_type,
                user_metadata=metadata,
            )
            if result is None:
                raise S3Error(
                    "NoSuchKey",
                    "the specified source key does not exist",
                    resource=f"/{src_bucket_name}/{src_key}",
                )
            body = xml.copy_object_result(result.etag, result.object.updated_at)
        return Response(content=body, media_type="application/xml")

    async def _get_object(self, request: Request, bucket: str, key: str, *, head: bool) -> Response:
        sm = request.app.state.sessionmaker
        objects = request.app.state.objects
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            obj = await objects.get(session, b, key)
            if obj is None:
                raise S3Error(
                    "NoSuchKey", "the specified key does not exist", resource=f"/{bucket}/{key}"
                )
            return await self._object_response(request, b, obj, head=head)

    async def _object_response(
        self, request: Request, bucket: Bucket, obj: Object, *, head: bool
    ) -> Response:
        objects = request.app.state.objects
        headers = {
            "ETag": f'"{obj.etag}"',
            "Content-Type": obj.content_type,
            "Last-Modified": obj.updated_at.astimezone().strftime("%a, %d %b %Y %H:%M:%S GMT"),
            "Accept-Ranges": "bytes",
        }
        for mk, mv in (obj.user_metadata or {}).items():
            headers[f"x-amz-meta-{mk}"] = mv

        range_header = request.headers.get("range")
        start, length, status = 0, None, 200
        if range_header:
            start, length, status = self._parse_range(range_header, obj.size)
            headers["Content-Range"] = f"bytes {start}-{start + length - 1}/{obj.size}"
            headers["Content-Length"] = str(length)
        else:
            headers["Content-Length"] = str(obj.size)

        if head:
            return Response(status_code=200 if not range_header else status, headers=headers)

        stream = objects.stream(bucket, obj, start, length)
        return StreamingResponse(
            stream, status_code=status, headers=headers, media_type=obj.content_type
        )

    def _parse_range(self, range_header: str, size: int) -> tuple[int, int, int]:
        if not range_header.startswith("bytes="):
            raise S3Error("InvalidRange", "invalid range header")
        spec = range_header[len("bytes=") :].split(",")[0].strip()
        if "-" not in spec:
            raise S3Error("InvalidRange", "invalid range header")
        start_s, end_s = spec.split("-", 1)
        if start_s == "":
            # suffix range: last N bytes
            n = int(end_s)
            n = min(n, size)
            return size - n, n, 206
        start = int(start_s)
        if start >= size:
            raise S3Error("InvalidRange", "range not satisfiable")
        if end_s == "":
            length = size - start
        else:
            end = min(int(end_s), size - 1)
            length = end - start + 1
        return start, length, 206

    async def _delete_object(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        objects = request.app.state.objects
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            await objects.delete(session, b, key)
        # S3 returns 204 whether or not the key existed.
        return Response(status_code=204)

    # -- multipart upload -----------------------------------------------------

    async def _create_multipart_upload(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        mp = request.app.state.multipart
        async with sm() as session:
            auth = await self._authorize(request, session, bucket)
            b = await self._resolve_bucket_for_write(session, request, auth, bucket)
            content_type = request.headers.get("content-type", "application/octet-stream")
            metadata = self._extract_metadata(request)
            upload = await mp.create(session, b, key, content_type, metadata)
        body = xml.initiate_multipart_upload_result(bucket, key, upload.id)
        return Response(content=body, media_type="application/xml")

    async def _upload_part(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        mp = request.app.state.multipart
        try:
            part_number = int(request.query_params["partNumber"])
        except KeyError, ValueError:
            raise S3Error("InvalidArgument", "invalid partNumber") from None
        upload_id = request.query_params["uploadId"]
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            part = await mp.upload_part(session, b, upload_id, part_number, request.stream())
        return Response(status_code=200, headers={"ETag": f'"{part.etag}"'})

    async def _complete_multipart_upload(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        mp = request.app.state.multipart
        upload_id = request.query_params["uploadId"]
        raw = await request.body()
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            manifest = xml.parse_complete_multipart_upload(raw)
            result = await mp.complete(session, b, key, upload_id, manifest)
        body = xml.complete_multipart_upload_result(f"/{bucket}/{key}", bucket, key, result.etag)
        return Response(content=body, media_type="application/xml")

    async def _abort_multipart_upload(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        mp = request.app.state.multipart
        upload_id = request.query_params["uploadId"]
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            await mp.abort(session, b, upload_id)
        return Response(status_code=204)

    async def _list_parts(self, request: Request, bucket: str, key: str) -> Response:
        sm = request.app.state.sessionmaker
        mp = request.app.state.multipart
        qp = request.query_params
        upload_id = qp["uploadId"]
        max_parts = _int_param(qp, "max-parts", 1000, lo=0, hi=1000)
        part_number_marker = _int_param(qp, "part-number-marker", 0, lo=0)
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            listing = await mp.list_parts(session, b, upload_id, max_parts, part_number_marker)
        parts = [
            {
                "part_number": p.part_number,
                "last_modified": p.created_at,
                "etag": p.etag,
                "size": p.size,
            }
            for p in listing.parts
        ]
        body = xml.list_parts_result(
            bucket=bucket,
            key=key,
            upload_id=upload_id,
            max_parts=max_parts,
            part_number_marker=part_number_marker,
            next_part_number_marker=listing.next_part_number_marker,
            is_truncated=listing.is_truncated,
            parts=parts,
        )
        return Response(content=body, media_type="application/xml")

    async def _list_multipart_uploads(self, request: Request, bucket: str) -> Response:
        sm = request.app.state.sessionmaker
        mp = request.app.state.multipart
        qp = request.query_params
        prefix = qp.get("prefix", "")
        key_marker = qp.get("key-marker", "") or ""
        upload_id_marker = qp.get("upload-id-marker", "") or ""
        max_uploads = _int_param(qp, "max-uploads", 1000, lo=0, hi=1000)
        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)
            listing = await mp.list_uploads(
                session, b, prefix, max_uploads, key_marker, upload_id_marker
            )
        uploads = [
            {"key": u.key, "upload_id": u.id, "initiated": u.created_at} for u in listing.uploads
        ]
        body = xml.list_multipart_uploads_result(
            bucket=bucket,
            prefix=prefix,
            key_marker=key_marker,
            upload_id_marker=upload_id_marker,
            next_key_marker=listing.next_key_marker,
            next_upload_id_marker=listing.next_upload_id_marker,
            max_uploads=max_uploads,
            is_truncated=listing.is_truncated,
            uploads=uploads,
        )
        return Response(content=body, media_type="application/xml")

    # -- listing --------------------------------------------------------------

    async def _list_objects(self, request: Request, bucket: str) -> Response:
        from sqlalchemy import select

        sm = request.app.state.sessionmaker
        qp = request.query_params
        prefix = qp.get("prefix", "")
        delimiter = qp.get("delimiter", "")
        try:
            max_keys = int(qp.get("max-keys", "1000"))
        except ValueError:
            max_keys = 1000
        max_keys = max(0, min(max_keys, 1000))
        continuation_token = qp.get("continuation-token")
        start_after = qp.get("start-after")

        start_key = None
        if continuation_token:
            start_key = _decode_token(continuation_token)
        elif start_after:
            start_key = start_after

        async with sm() as session:
            await self._authorize(request, session, bucket)
            b = await self._require_bucket(session, bucket)

            stmt = select(Object).where(Object.bucket_id == b.id)
            if prefix:
                stmt = stmt.where(Object.key.startswith(prefix))
            if start_key is not None:
                stmt = stmt.where(Object.key > start_key)
            stmt = stmt.order_by(Object.key)
            rows = list((await session.execute(stmt)).scalars().all())

        contents: list[dict] = []
        common_prefixes: list[str] = []
        seen_prefixes: set[str] = set()
        count = 0
        truncated = False
        last_key = None

        for obj in rows:
            key = obj.key
            if delimiter:
                rest = key[len(prefix) :]
                idx = rest.find(delimiter)
                if idx != -1:
                    cp = prefix + rest[: idx + len(delimiter)]
                    if cp in seen_prefixes:
                        last_key = key
                        continue
                    if count >= max_keys:
                        truncated = True
                        break
                    seen_prefixes.add(cp)
                    common_prefixes.append(cp)
                    count += 1
                    last_key = key
                    continue
            if count >= max_keys:
                truncated = True
                break
            contents.append(
                {"key": key, "last_modified": obj.updated_at, "etag": obj.etag, "size": obj.size}
            )
            count += 1
            last_key = key

        next_token = _encode_token(last_key) if truncated and last_key is not None else None
        body = xml.list_objects_v2(
            bucket=bucket,
            prefix=prefix,
            delimiter=delimiter,
            max_keys=max_keys,
            is_truncated=truncated,
            next_token=next_token,
            contents=contents,
            common_prefixes=common_prefixes,
            key_count=len(contents) + len(common_prefixes),
            continuation_token=continuation_token,
            start_after=start_after,
        )
        return Response(content=body, media_type="application/xml")


def _int_param(qp, name: str, default: int, *, lo: int | None = None, hi: int | None = None) -> int:
    try:
        value = int(qp.get(name, default))
    except TypeError, ValueError:
        value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _encode_token(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii")


def _decode_token(token: str) -> str:
    try:
        return base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001 - tolerate junk tokens as "from start"
        return ""
