"""S3-compatible error model and XML serialization."""

from __future__ import annotations

from xml.sax.saxutils import escape

from fastapi.responses import Response

# Default HTTP status for each S3 error code we emit.
ERROR_STATUS: dict[str, int] = {
    "AccessDenied": 403,
    "SignatureDoesNotMatch": 403,
    "InvalidAccessKeyId": 403,
    "AuthorizationHeaderMalformed": 400,
    "MissingSecurityHeader": 400,
    "XAmzContentSHA256Mismatch": 400,
    "NoSuchBucket": 404,
    "NoSuchKey": 404,
    "NoSuchUpload": 404,
    "InvalidPart": 400,
    "InvalidPartOrder": 400,
    "EntityTooSmall": 400,
    "MalformedXML": 400,
    "BucketNotEmpty": 409,
    "BucketAlreadyOwnedByYou": 409,
    "BucketAlreadyExists": 409,
    "InvalidBucketName": 400,
    "InvalidArgument": 400,
    "InvalidRange": 416,
    "MethodNotAllowed": 405,
    "NotImplemented": 501,
    "InternalError": 500,
}


class S3Error(Exception):
    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        resource: str = "",
        status: int | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.resource = resource
        self.status = status if status is not None else ERROR_STATUS.get(code, 500)

    def to_response(self, request_id: str = "") -> Response:
        return error_response(
            self.code,
            self.message,
            resource=self.resource,
            status=self.status,
            request_id=request_id,
        )


def error_response(
    code: str,
    message: str,
    *,
    resource: str = "",
    status: int | None = None,
    request_id: str = "",
) -> Response:
    status = status if status is not None else ERROR_STATUS.get(code, 500)
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Error>"
        f"<Code>{escape(code)}</Code>"
        f"<Message>{escape(message)}</Message>"
        f"<Resource>{escape(resource)}</Resource>"
        f"<RequestId>{escape(request_id)}</RequestId>"
        "</Error>"
    )
    return Response(content=body, status_code=status, media_type="application/xml")
