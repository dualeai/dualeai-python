"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from enum import StrEnum

from pydantic import GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

__all__: list[str] = ["PublicErrorCode"]


class PublicErrorCode(StrEnum):
    """Error codes that a public API response or Task event can carry."""

    analytics_result_too_large = "ANALYTICS_RESULT_TOO_LARGE"
    authentication_failed = "AUTHENTICATION_FAILED"
    authorization_failed = "AUTHORIZATION_FAILED"
    bad_request = "BAD_REQUEST"
    billing_limit_exceeded = "BILLING_LIMIT_EXCEEDED"
    conflict = "CONFLICT"
    content_filtered = "CONTENT_FILTERED"
    continuation_unavailable = "CONTINUATION_UNAVAILABLE"
    corrupt_document = "CORRUPT_DOCUMENT"
    coupon_not_valid = "COUPON_NOT_VALID"
    document_processing_failed = "DOCUMENT_PROCESSING_FAILED"
    document_purged = "DOCUMENT_PURGED"
    document_tags_too_large = "DOCUMENT_TAGS_TOO_LARGE"
    document_too_large = "DOCUMENT_TOO_LARGE"
    document_upload_cancelled = "DOCUMENT_UPLOAD_CANCELLED"
    document_upload_too_large = "DOCUMENT_UPLOAD_TOO_LARGE"
    encrypted_document = "ENCRYPTED_DOCUMENT"
    expired_upload = "EXPIRED_UPLOAD"
    extraction_failed = "EXTRACTION_FAILED"
    format_unsupported = "FORMAT_UNSUPPORTED"
    gone = "GONE"
    hash_mismatch = "HASH_MISMATCH"
    internal_error = "INTERNAL_ERROR"
    library_access_revoked = "LIBRARY_ACCESS_REVOKED"
    library_deleted = "LIBRARY_DELETED"
    llm_config_context_too_small = "LLM_CONFIG_CONTEXT_TOO_SMALL"
    llm_config_unavailable = "LLM_CONFIG_UNAVAILABLE"
    llm_no_progress = "LLM_NO_PROGRESS"
    llm_providers_unavailable = "LLM_PROVIDERS_UNAVAILABLE"
    malware_detected = "MALWARE_DETECTED"
    method_not_allowed = "METHOD_NOT_ALLOWED"
    not_acceptable = "NOT_ACCEPTABLE"
    not_found = "NOT_FOUND"
    no_readable_content = "NO_READABLE_CONTENT"
    parent_task_not_found = "PARENT_TASK_NOT_FOUND"
    parent_task_unavailable = "PARENT_TASK_UNAVAILABLE"
    processing_timeout = "PROCESSING_TIMEOUT"
    rate_limit_exceeded = "RATE_LIMIT_EXCEEDED"
    request_blocked = "REQUEST_BLOCKED"
    request_body_too_large = "REQUEST_BODY_TOO_LARGE"
    reserved_tool_name = "RESERVED_TOOL_NAME"
    result_unavailable = "RESULT_UNAVAILABLE"
    service_unavailable = "SERVICE_UNAVAILABLE"
    size_mismatch = "SIZE_MISMATCH"
    tags_too_large = "TAGS_TOO_LARGE"
    task_deadline_exceeded = "TASK_DEADLINE_EXCEEDED"
    task_expired = "TASK_EXPIRED"
    task_stopped = "TASK_STOPPED"
    tool_schema_too_large = "TOOL_SCHEMA_TOO_LARGE"
    too_many_tools = "TOO_MANY_TOOLS"
    unsupported_media_type = "UNSUPPORTED_MEDIA_TYPE"
    upload_session_expired = "UPLOAD_SESSION_EXPIRED"
    validation_error = "VALIDATION_ERROR"

    @property
    def display_title(self) -> str:
        return {
            PublicErrorCode.analytics_result_too_large: "Analytics Result Too Large",
            PublicErrorCode.authentication_failed: "Authentication Failed",
            PublicErrorCode.authorization_failed: "Authorization Failed",
            PublicErrorCode.bad_request: "Bad Request",
            PublicErrorCode.billing_limit_exceeded: "Insufficient Balance",
            PublicErrorCode.conflict: "Conflict",
            PublicErrorCode.content_filtered: "No Acceptable Model Response",
            PublicErrorCode.continuation_unavailable: "Continuation Unavailable",
            PublicErrorCode.corrupt_document: "Corrupt Document",
            PublicErrorCode.coupon_not_valid: "Coupon Not Valid",
            PublicErrorCode.document_processing_failed: "Document Processing Failed",
            PublicErrorCode.document_purged: "Document Purged",
            PublicErrorCode.document_tags_too_large: "Document Tags Too Large",
            PublicErrorCode.document_too_large: "Document Too Large",
            PublicErrorCode.document_upload_cancelled: "Upload Cancelled",
            PublicErrorCode.document_upload_too_large: "Document Upload Too Large",
            PublicErrorCode.encrypted_document: "Encrypted Document",
            PublicErrorCode.expired_upload: "Upload Expired",
            PublicErrorCode.extraction_failed: "Extraction Failed",
            PublicErrorCode.format_unsupported: "Format Unsupported",
            PublicErrorCode.gone: "Gone",
            PublicErrorCode.hash_mismatch: "Hash Mismatch",
            PublicErrorCode.internal_error: "Internal Error",
            PublicErrorCode.library_access_revoked: "Library Access Revoked",
            PublicErrorCode.library_deleted: "Library Deleted",
            PublicErrorCode.llm_config_context_too_small: "Model Context Window Too Small",
            PublicErrorCode.llm_config_unavailable: "LLM Configuration Unavailable",
            PublicErrorCode.llm_no_progress: "Model Made No Progress",
            PublicErrorCode.llm_providers_unavailable: "Model Providers Unavailable",
            PublicErrorCode.malware_detected: "Malware Detected",
            PublicErrorCode.method_not_allowed: "Method Not Allowed",
            PublicErrorCode.not_acceptable: "Not Acceptable",
            PublicErrorCode.not_found: "Not Found",
            PublicErrorCode.no_readable_content: "No Readable Content",
            PublicErrorCode.parent_task_not_found: "Parent Task Not Found",
            PublicErrorCode.parent_task_unavailable: "Parent Task Unavailable",
            PublicErrorCode.processing_timeout: "Processing Timeout",
            PublicErrorCode.rate_limit_exceeded: "Rate Limit Exceeded",
            PublicErrorCode.request_blocked: "Request Blocked",
            PublicErrorCode.request_body_too_large: "Request Body Too Large",
            PublicErrorCode.reserved_tool_name: "Reserved Tool Name",
            PublicErrorCode.result_unavailable: "Result Unavailable",
            PublicErrorCode.service_unavailable: "Service Unavailable",
            PublicErrorCode.size_mismatch: "Size Mismatch",
            PublicErrorCode.tags_too_large: "Validation Error",
            PublicErrorCode.task_deadline_exceeded: "Task Deadline Exceeded",
            PublicErrorCode.task_expired: "Task Expired",
            PublicErrorCode.task_stopped: "Task Stopped",
            PublicErrorCode.tool_schema_too_large: "Tool Schema Too Large",
            PublicErrorCode.too_many_tools: "Too Many Tools",
            PublicErrorCode.unsupported_media_type: "Unsupported Media Type",
            PublicErrorCode.upload_session_expired: "Upload Session Expired",
            PublicErrorCode.validation_error: "Validation Error",
        }[self]

    @property
    def description(self) -> str | None:
        return {
            PublicErrorCode.analytics_result_too_large: "The requested Analytics result exceeds its response limit. Select a smaller time window or content range.",
            PublicErrorCode.authentication_failed: None,
            PublicErrorCode.authorization_failed: None,
            PublicErrorCode.bad_request: None,
            PublicErrorCode.billing_limit_exceeded: "Duale AI did not start the Task because the prepaid wallet had an insufficient balance. Reload the wallet, and a new Task with the same request can start.",
            PublicErrorCode.conflict: None,
            PublicErrorCode.content_filtered: "No model in your pool produced an acceptable response: each declined the request, or its provider filtered the output. Change the request or check your providers' content filters.",
            PublicErrorCode.continuation_unavailable: "This Task can no longer be continued.",
            PublicErrorCode.corrupt_document: "The file is damaged, so Duale AI cannot read it. Save or export the file again from the application that created it, then upload the new copy.",
            PublicErrorCode.coupon_not_valid: "This code is not valid.",
            PublicErrorCode.document_processing_failed: "A fault in Duale AI, not in the file, caused the failure.",
            PublicErrorCode.document_purged: None,
            PublicErrorCode.document_tags_too_large: None,
            PublicErrorCode.document_too_large: "The file is too large or too complex to read. Upload a smaller or simpler version, or split it into several files.",
            PublicErrorCode.document_upload_cancelled: "The document was deleted while it was still queued, so it was not added.",
            PublicErrorCode.document_upload_too_large: None,
            PublicErrorCode.encrypted_document: "The file is protected by a password, so Duale AI cannot read it. Remove the protection.",
            PublicErrorCode.expired_upload: "The document had not started processing 24 hours after its upload started, so it was not added.",
            PublicErrorCode.extraction_failed: "Duale AI failed to read any content in this file. Check that the file opens in the application that created it, then fix or convert the file and upload the result.",
            PublicErrorCode.format_unsupported: "Duale AI does not read this type of file. Convert the file to a supported type, then upload the result.",
            PublicErrorCode.gone: None,
            PublicErrorCode.hash_mismatch: "The uploaded bytes do not match the SHA-256 hash declared for the file. Upload the file again from an unchanged copy.",
            PublicErrorCode.internal_error: "A fault in Duale AI, not in the request, caused the failure.",
            PublicErrorCode.library_access_revoked: "The identity that uploaded the file lost write access to the Library while the document was being added. Ask an administrator to restore that access.",
            PublicErrorCode.library_deleted: "The Library was deleted. A document that was still being added to it was not added. Upload that document's file, or send the request, to an active Library.",
            PublicErrorCode.llm_config_context_too_small: "No model configured for this tenant has a context window that fits the request, or the Tool Results that its work gathered. A Tool Result is what the Tool returns to the Task. Add a model with a larger context window to the configuration, or send a smaller request.",
            PublicErrorCode.llm_config_unavailable: "No configured model can process this request.",
            PublicErrorCode.llm_no_progress: "The model did not reach an answer. Continue the Task with a narrower objective or a more capable model.",
            PublicErrorCode.llm_providers_unavailable: "The configured model providers were unavailable.",
            PublicErrorCode.malware_detected: "Duale AI found malware in this file, so it will not read it. Check the file at its source, then upload a clean copy.",
            PublicErrorCode.method_not_allowed: None,
            PublicErrorCode.not_acceptable: None,
            PublicErrorCode.not_found: None,
            PublicErrorCode.no_readable_content: "Duale AI found no text or picture to read in this file, for example because its pages are blank. Upload a version of the file that holds text or pictures.",
            PublicErrorCode.parent_task_not_found: "The Task to continue is older than 30 days, so it can no longer be continued.",
            PublicErrorCode.parent_task_unavailable: "The Task to continue is not available. Either it has not produced usable work yet, or no Task with this identifier exists for this Agent Identity.",
            PublicErrorCode.processing_timeout: "Duale AI ran out of time while it read the requested data or the file. For requested data, select a smaller time window or content range. For a file, upload a smaller or simpler version.",
            PublicErrorCode.rate_limit_exceeded: None,
            PublicErrorCode.request_blocked: "A safety check blocked the request. Continue the Task with a changed request.",
            PublicErrorCode.request_body_too_large: None,
            PublicErrorCode.reserved_tool_name: None,
            PublicErrorCode.result_unavailable: "The Task did not produce its result. To get it, continue the Task within 30 days after it was submitted.",
            PublicErrorCode.service_unavailable: None,
            PublicErrorCode.size_mismatch: "The uploaded bytes do not match the size declared for the file. Upload the file again from an unchanged copy.",
            PublicErrorCode.tags_too_large: None,
            PublicErrorCode.task_deadline_exceeded: "The Task did not answer in time for its deadline. Continue it, or submit a new Task, with a later deadline.",
            PublicErrorCode.task_expired: "Tasks expire 30 days after they are submitted.",
            PublicErrorCode.task_stopped: "The Task was stopped. If the prepaid wallet ran out while the Task ran, reload the wallet. Continuing the Task starts a new Task from the stopped Task's history.",
            PublicErrorCode.tool_schema_too_large: None,
            PublicErrorCode.too_many_tools: None,
            PublicErrorCode.unsupported_media_type: None,
            PublicErrorCode.upload_session_expired: None,
            PublicErrorCode.validation_error: None,
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "PublicErrorCode",
            "type": "string",
            "oneOf": [
                {
                    "const": "ANALYTICS_RESULT_TOO_LARGE",
                    "title": "Analytics Result Too Large",
                    "description": "The requested Analytics result exceeds its response limit. Select a smaller time window or content range.",
                },
                {"const": "AUTHENTICATION_FAILED", "title": "Authentication Failed"},
                {"const": "AUTHORIZATION_FAILED", "title": "Authorization Failed"},
                {"const": "BAD_REQUEST", "title": "Bad Request"},
                {
                    "const": "BILLING_LIMIT_EXCEEDED",
                    "title": "Insufficient Balance",
                    "description": "Duale AI did not start the Task because the prepaid wallet had an insufficient balance. Reload the wallet, and a new Task with the same request can start.",
                },
                {"const": "CONFLICT", "title": "Conflict"},
                {
                    "const": "CONTENT_FILTERED",
                    "title": "No Acceptable Model Response",
                    "description": "No model in your pool produced an acceptable response: each declined the request, or its provider filtered the output. Change the request or check your providers' content filters.",
                },
                {
                    "const": "CONTINUATION_UNAVAILABLE",
                    "title": "Continuation Unavailable",
                    "description": "This Task can no longer be continued.",
                },
                {
                    "const": "CORRUPT_DOCUMENT",
                    "title": "Corrupt Document",
                    "description": "The file is damaged, so Duale AI cannot read it. Save or export the file again from the application that created it, then upload the new copy.",
                },
                {"const": "COUPON_NOT_VALID", "title": "Coupon Not Valid", "description": "This code is not valid."},
                {
                    "const": "DOCUMENT_PROCESSING_FAILED",
                    "title": "Document Processing Failed",
                    "description": "A fault in Duale AI, not in the file, caused the failure.",
                },
                {"const": "DOCUMENT_PURGED", "title": "Document Purged"},
                {"const": "DOCUMENT_TAGS_TOO_LARGE", "title": "Document Tags Too Large"},
                {
                    "const": "DOCUMENT_TOO_LARGE",
                    "title": "Document Too Large",
                    "description": "The file is too large or too complex to read. Upload a smaller or simpler version, or split it into several files.",
                },
                {
                    "const": "DOCUMENT_UPLOAD_CANCELLED",
                    "title": "Upload Cancelled",
                    "description": "The document was deleted while it was still queued, so it was not added.",
                },
                {"const": "DOCUMENT_UPLOAD_TOO_LARGE", "title": "Document Upload Too Large"},
                {
                    "const": "ENCRYPTED_DOCUMENT",
                    "title": "Encrypted Document",
                    "description": "The file is protected by a password, so Duale AI cannot read it. Remove the protection.",
                },
                {
                    "const": "EXPIRED_UPLOAD",
                    "title": "Upload Expired",
                    "description": "The document had not started processing 24 hours after its upload started, so it was not added.",
                },
                {
                    "const": "EXTRACTION_FAILED",
                    "title": "Extraction Failed",
                    "description": "Duale AI failed to read any content in this file. Check that the file opens in the application that created it, then fix or convert the file and upload the result.",
                },
                {
                    "const": "FORMAT_UNSUPPORTED",
                    "title": "Format Unsupported",
                    "description": "Duale AI does not read this type of file. Convert the file to a supported type, then upload the result.",
                },
                {"const": "GONE", "title": "Gone"},
                {
                    "const": "HASH_MISMATCH",
                    "title": "Hash Mismatch",
                    "description": "The uploaded bytes do not match the SHA-256 hash declared for the file. Upload the file again from an unchanged copy.",
                },
                {
                    "const": "INTERNAL_ERROR",
                    "title": "Internal Error",
                    "description": "A fault in Duale AI, not in the request, caused the failure.",
                },
                {
                    "const": "LIBRARY_ACCESS_REVOKED",
                    "title": "Library Access Revoked",
                    "description": "The identity that uploaded the file lost write access to the Library while the document was being added. Ask an administrator to restore that access.",
                },
                {
                    "const": "LIBRARY_DELETED",
                    "title": "Library Deleted",
                    "description": "The Library was deleted. A document that was still being added to it was not added. Upload that document's file, or send the request, to an active Library.",
                },
                {
                    "const": "LLM_CONFIG_CONTEXT_TOO_SMALL",
                    "title": "Model Context Window Too Small",
                    "description": "No model configured for this tenant has a context window that fits the request, or the Tool Results that its work gathered. A Tool Result is what the Tool returns to the Task. Add a model with a larger context window to the configuration, or send a smaller request.",
                },
                {
                    "const": "LLM_CONFIG_UNAVAILABLE",
                    "title": "LLM Configuration Unavailable",
                    "description": "No configured model can process this request.",
                },
                {
                    "const": "LLM_NO_PROGRESS",
                    "title": "Model Made No Progress",
                    "description": "The model did not reach an answer. Continue the Task with a narrower objective or a more capable model.",
                },
                {
                    "const": "LLM_PROVIDERS_UNAVAILABLE",
                    "title": "Model Providers Unavailable",
                    "description": "The configured model providers were unavailable.",
                },
                {
                    "const": "MALWARE_DETECTED",
                    "title": "Malware Detected",
                    "description": "Duale AI found malware in this file, so it will not read it. Check the file at its source, then upload a clean copy.",
                },
                {"const": "METHOD_NOT_ALLOWED", "title": "Method Not Allowed"},
                {"const": "NOT_ACCEPTABLE", "title": "Not Acceptable"},
                {"const": "NOT_FOUND", "title": "Not Found"},
                {
                    "const": "NO_READABLE_CONTENT",
                    "title": "No Readable Content",
                    "description": "Duale AI found no text or picture to read in this file, for example because its pages are blank. Upload a version of the file that holds text or pictures.",
                },
                {
                    "const": "PARENT_TASK_NOT_FOUND",
                    "title": "Parent Task Not Found",
                    "description": "The Task to continue is older than 30 days, so it can no longer be continued.",
                },
                {
                    "const": "PARENT_TASK_UNAVAILABLE",
                    "title": "Parent Task Unavailable",
                    "description": "The Task to continue is not available. Either it has not produced usable work yet, or no Task with this identifier exists for this Agent Identity.",
                },
                {
                    "const": "PROCESSING_TIMEOUT",
                    "title": "Processing Timeout",
                    "description": "Duale AI ran out of time while it read the requested data or the file. For requested data, select a smaller time window or content range. For a file, upload a smaller or simpler version.",
                },
                {"const": "RATE_LIMIT_EXCEEDED", "title": "Rate Limit Exceeded"},
                {
                    "const": "REQUEST_BLOCKED",
                    "title": "Request Blocked",
                    "description": "A safety check blocked the request. Continue the Task with a changed request.",
                },
                {"const": "REQUEST_BODY_TOO_LARGE", "title": "Request Body Too Large"},
                {"const": "RESERVED_TOOL_NAME", "title": "Reserved Tool Name"},
                {
                    "const": "RESULT_UNAVAILABLE",
                    "title": "Result Unavailable",
                    "description": "The Task did not produce its result. To get it, continue the Task within 30 days after it was submitted.",
                },
                {"const": "SERVICE_UNAVAILABLE", "title": "Service Unavailable"},
                {
                    "const": "SIZE_MISMATCH",
                    "title": "Size Mismatch",
                    "description": "The uploaded bytes do not match the size declared for the file. Upload the file again from an unchanged copy.",
                },
                {"const": "TAGS_TOO_LARGE", "title": "Validation Error"},
                {
                    "const": "TASK_DEADLINE_EXCEEDED",
                    "title": "Task Deadline Exceeded",
                    "description": "The Task did not answer in time for its deadline. Continue it, or submit a new Task, with a later deadline.",
                },
                {
                    "const": "TASK_EXPIRED",
                    "title": "Task Expired",
                    "description": "Tasks expire 30 days after they are submitted.",
                },
                {
                    "const": "TASK_STOPPED",
                    "title": "Task Stopped",
                    "description": "The Task was stopped. If the prepaid wallet ran out while the Task ran, reload the wallet. Continuing the Task starts a new Task from the stopped Task's history.",
                },
                {"const": "TOOL_SCHEMA_TOO_LARGE", "title": "Tool Schema Too Large"},
                {"const": "TOO_MANY_TOOLS", "title": "Too Many Tools"},
                {"const": "UNSUPPORTED_MEDIA_TYPE", "title": "Unsupported Media Type"},
                {"const": "UPLOAD_SESSION_EXPIRED", "title": "Upload Session Expired"},
                {"const": "VALIDATION_ERROR", "title": "Validation Error"},
            ],
            "description": "Error codes that a public API response or Task event can carry.",
        }
