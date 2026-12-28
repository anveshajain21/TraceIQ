"""Controlled HTTP API inspector restricted to predefined local endpoints."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlparse

import requests

from config import load_settings, redact_mapping
from tools.base import EvidenceItem, ToolResult

_CUSTOMER_ID_RE = re.compile(r"^/api/customers/(\d+)$")

ALLOWED_ENDPOINTS: dict[str, dict[str, Any]] = {
    "health": {"method": "GET", "path": "/health", "description": "Service & DB health check"},
    "safe_config": {"method": "GET", "path": "/api/config/safe", "description": "Redacted runtime config"},
    "customers": {"method": "GET", "path": "/api/customers", "description": "List customers"},
    "customer_detail": {
        "method": "GET",
        "path": "/api/customers/{id}",
        "description": "Fetch a customer by numeric ID",
    },
    "create_customer": {"method": "POST", "path": "/api/customers", "description": "Create customer record"},
    "products": {"method": "GET", "path": "/api/products", "description": "List products"},
    "orders": {"method": "GET", "path": "/api/orders", "description": "List orders"},
    "create_order": {"method": "POST", "path": "/api/orders", "description": "Create order record"},
    "admin_audit_logs": {
        "method": "GET",
        "path": "/api/admin/audit-logs",
        "description": "Protected admin audit logs",
    },
    "slow_sync": {
        "method": "GET",
        "path": "/api/reports/slow-sync",
        "description": "Simulated slow upstream sync endpoint",
    },
    "billing_preview": {
        "method": "GET",
        "path": "/api/billing/preview",
        "description": "Billing configuration preview endpoint",
    },
}


def _validate_local_base_url(base_url: str) -> tuple[bool, str]:
    parsed = urlparse(base_url.strip())
    if parsed.scheme != "http":
        return False, "Only local http:// endpoints are permitted."
    if parsed.hostname not in {"127.0.0.1", "localhost"}:
        return False, f"External host blocked: {parsed.hostname}"
    if parsed.path not in {"", "/"}:
        return False, "base_url must not include a subpath."
    return True, base_url.strip().rstrip("/")


def _is_path_allowed(method: str, path: str) -> bool:
    method_upper = method.upper()
    for spec in ALLOWED_ENDPOINTS.values():
        if spec["method"] != method_upper:
            continue
        spec_path = spec["path"]
        if spec_path == path:
            return True
        if spec_path == "/api/customers/{id}" and _CUSTOMER_ID_RE.match(path):
            return True
    return False


def inspect_api(
    endpoint_key: str | None = None,
    *,
    method: str | None = None,
    path: str | None = None,
    path_params: dict[str, Any] | None = None,
    query_params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
) -> ToolResult:
    """Call an explicitly allowlisted local sample API endpoint and record structured evidence."""
    settings = load_settings()
    resolved_base = base_url or settings.sample_app_base_url
    valid_base, base_or_err = _validate_local_base_url(resolved_base)
    if not valid_base:
        return ToolResult(
            tool_name="api_inspector",
            execution_status="blocked",
            summary="API inspection blocked: target base URL is not an approved local address.",
            errors=[base_or_err],
        )

    if endpoint_key is not None:
        spec = ALLOWED_ENDPOINTS.get(endpoint_key)
        if spec is None:
            return ToolResult(
                tool_name="api_inspector",
                execution_status="blocked",
                summary=f"Endpoint key '{endpoint_key}' is not in the allowlist.",
                errors=[f"Unapproved endpoint_key: {endpoint_key}"],
            )
        resolved_method = spec["method"]
        resolved_path = spec["path"]
        if "{id}" in resolved_path:
            raw_id = (path_params or {}).get("id")
            if raw_id is None or not str(raw_id).isdigit():
                return ToolResult(
                    tool_name="api_inspector",
                    execution_status="error",
                    summary="customer_detail requires a numeric path_params['id'].",
                    errors=["Missing or non-numeric customer ID."],
                )
            resolved_path = resolved_path.format(id=int(raw_id))
    elif method and path:
        resolved_method = method.strip().upper()
        resolved_path = path.strip()
        if not resolved_path.startswith("/"):
            return ToolResult(
                tool_name="api_inspector",
                execution_status="blocked",
                summary="API path must be relative and start with '/'.",
                errors=[f"Rejected non-relative path: {resolved_path}"],
            )
    else:
        return ToolResult(
            tool_name="api_inspector",
            execution_status="error",
            summary="Provide either endpoint_key or both method and path.",
            errors=["Missing endpoint specification."],
        )

    if not _is_path_allowed(resolved_method, resolved_path):
        return ToolResult(
            tool_name="api_inspector",
            execution_status="blocked",
            summary=f"Endpoint '{resolved_method} {resolved_path}' is not in the allowlist.",
            errors=[f"Blocked endpoint: {resolved_method} {resolved_path}"],
        )

    safe_query: dict[str, Any] = {}
    if query_params:
        for key, value in query_params.items():
            if resolved_path == "/api/reports/slow-sync" and key == "delay":
                try:
                    numeric = float(value)
                except (TypeError, ValueError):
                    return ToolResult(
                        tool_name="api_inspector",
                        execution_status="error",
                        summary="Invalid numeric delay query parameter.",
                        errors=[f"Non-numeric delay: {value}"],
                    )
                safe_query["delay"] = max(0.0, min(numeric, 10.0))
            else:
                return ToolResult(
                    tool_name="api_inspector",
                    execution_status="blocked",
                    summary=f"Query parameter '{key}' is not permitted on {resolved_path}.",
                    errors=[f"Blocked query parameter: {key}"],
                )

    timeout = float(
        timeout_seconds
        if timeout_seconds is not None
        else settings.sample_app_request_timeout_seconds
    )
    timeout = max(0.1, min(timeout, 30.0))
    full_url = f"{base_or_err}{resolved_path}"
    source_ref = f"{resolved_method} {full_url}"
    req_headers = dict(headers) if headers else {}
    safe_req_headers = redact_mapping(req_headers)

    start = time.perf_counter()
    try:
        response = requests.request(
            method=resolved_method,
            url=full_url,
            params=safe_query or None,
            json=json_body if resolved_method == "POST" else None,
            headers=req_headers or None,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.exceptions.Timeout as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return ToolResult(
            tool_name="api_inspector",
            execution_status="timeout",
            summary=f"Request timed out after {elapsed_ms} ms calling {source_ref}.",
            observations=[
                {
                    "method": resolved_method,
                    "url": full_url,
                    "query_params": safe_query,
                    "request_headers": safe_req_headers,
                    "duration_ms": elapsed_ms,
                    "timeout_seconds": timeout,
                    "error_type": type(exc).__name__,
                }
            ],
            evidence=[
                EvidenceItem(
                    evidence_id="ev-api-timeout",
                    source_type="api",
                    source_ref=source_ref,
                    summary=f"Client timeout ({timeout}s exceeded; elapsed {elapsed_ms} ms).",
                    excerpt={"error_type": type(exc).__name__, "duration_ms": elapsed_ms},
                    severity="ERROR",
                )
            ],
            errors=[str(exc)],
        )
    except requests.exceptions.ConnectionError as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return ToolResult(
            tool_name="api_inspector",
            execution_status="error",
            summary=f"Connection failed while calling {source_ref}.",
            observations=[
                {
                    "method": resolved_method,
                    "url": full_url,
                    "duration_ms": elapsed_ms,
                    "error_type": type(exc).__name__,
                }
            ],
            evidence=[
                EvidenceItem(
                    evidence_id="ev-api-conn-error",
                    source_type="api",
                    source_ref=source_ref,
                    summary=f"Connection error calling local endpoint: {type(exc).__name__}.",
                    excerpt={"error_type": type(exc).__name__, "duration_ms": elapsed_ms},
                    severity="ERROR",
                )
            ],
            errors=[str(exc)],
        )

    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    safe_resp_headers = redact_mapping(dict(response.headers))
    try:
        parsed_body: Any = response.json()
    except ValueError:
        parsed_body = response.text[:1000]

    severity = "INFO"
    if response.status_code >= 500:
        severity = "ERROR"
    elif response.status_code >= 400:
        severity = "WARNING"

    safe_req_payload = redact_mapping(json_body) if isinstance(json_body, dict) else None
    observation = {
        "method": resolved_method,
        "url": full_url,
        "status_code": response.status_code,
        "duration_ms": elapsed_ms,
        "query_params": safe_query,
        "request_headers": safe_req_headers,
        "request_body": safe_req_payload,
        "response_headers": safe_resp_headers,
        "response_body": parsed_body,
    }
    return ToolResult(
        tool_name="api_inspector",
        execution_status="ok",
        summary=f"{source_ref} responded HTTP {response.status_code} in {elapsed_ms} ms.",
        observations=[observation],
        evidence=[
            EvidenceItem(
                evidence_id=f"ev-api-{response.status_code}",
                source_type="api",
                source_ref=source_ref,
                summary=f"HTTP {response.status_code} in {elapsed_ms} ms.",
                excerpt={
               "method": resolved_method,
               "path": resolved_path,
               "status_code": response.status_code,
               "duration_ms": elapsed_ms,
               "request_body": safe_req_payload,
               "response_body": parsed_body,
                },
                severity=severity,  # type: ignore[arg-type]
            )
        ],
    )
