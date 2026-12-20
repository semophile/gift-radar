"""Finite safe diagnostics; exception bodies and Telegram payloads never persist."""

STAGES = frozenset({"identity", "owner", "attributes", "native_asks", "canonical"})
CATEGORIES = frozenset(
    {
        "malformed_payload",
        "missing_optional_field",
        "missing_required_field",
        "unsupported_shape",
        "temporary_unavailable",
        "identity_unresolved",
        "canonicalization_failure",
        "provider_error",
        "transport_error",
        "rate_limited",
    }
)


def failure_metadata(exc, *, owner_succeeded: bool, value_succeeded: bool) -> dict:
    stage = getattr(exc, "parse_stage", None)
    category = getattr(exc, "error_category", None)
    if category not in CATEGORIES:
        messages = {
            "Telegram rate limited": "rate_limited",
            "Telegram rate-limit cooldown": "rate_limited",
            "Telegram request timed out or disconnected": "transport_error",
            "Malformed Telegram value info": "malformed_payload",
            "Malformed Telegram unique gift evidence": "malformed_payload",
        }
        category = messages.get(str(exc), "provider_error")
    return {
        "parser_stage": stage if stage in STAGES else "pre_parser",
        "error_category": category,
        "retryable": category
        in {"temporary_unavailable", "transport_error", "rate_limited", "provider_error"},
        "owner_succeeded": owner_succeeded,
        "value_succeeded": value_succeeded,
        "response_component": "value" if owner_succeeded else "owner",
    }
