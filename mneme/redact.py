"""Local D16 redaction using the patterns in docs/research/redaction.md."""
import math
import re
from collections import Counter

# Specific formats run before contextual rules to preserve the rule ID.
_RULES = [
    ("private_key_pem", "private_key",
     r"-----BEGIN (?P<pem>(?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED|PGP) )?PRIVATE KEY(?: BLOCK)?)-----"
     r"(?P<body>[\s\S]*?)(?:-----END (?P=pem)-----|\Z)"),
    ("anthropic_key", "api_key", r"\bsk-ant-(?:api03|admin01)-[A-Za-z0-9_-]{20,}"),
    ("openai_key", "api_key", r"\bsk-(?:(?:proj|svcacct)-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})"),
    ("github_token", "token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    ("aws_access_key", "api_key", r"\b(?:A3T[A-Z0-9]|AKIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASIA)[A-Z0-9]{16}\b"),
    ("gcp_api_key", "api_key", r"\bAIza[0-9A-Za-z_-]{35}(?![\w-])"),
    ("slack_token", "token", r"\bxox[baprs]-[0-9A-Za-z-]{10,}"),
    ("slack_webhook", "token", r"https://hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]+"),
    ("stripe_key", "api_key", r"\b(?:sk|rk)_live_[0-9A-Za-z]{24,}"),
    ("huggingface_token", "token", r"\bhf_[A-Za-z0-9]{30,}"),
    ("pypi_npm_token", "token", r"\b(?:pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}|npm_[A-Za-z0-9]{36})"),
    ("jwt_token", "token", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("db_conn_password", "password",
     r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:(?P<secret>[^@\s]{4,})@"),
    ("auth_header", "token",
     r"(?i)\bauthorization['\"]?\s*[:=]\s*['\"]?(?:bearer|basic)\s+(?P<secret>[A-Za-z0-9._~+/=-]{16,})"),
    ("aws_secret_key", "api_key",
     r"(?i)\b(?:aws_secret(?:_access_key)?|secret_access_key)['\"]?\s*[:=]\s*['\"]?"
     r"(?P<secret>[A-Za-z0-9/+=]{40})(?![A-Za-z0-9/+=])"),
    # Space-separated CLI option values (`--token VALUE`); only named options and values of 16+ chars.
    ("cli_flag_secret", None,
     r"(?<![\w-])(?P<key>--(?:with-)?token|--api-key|--password|--passwd|--secret|-p)[ \t]+['\"]?"
     r"(?P<secret>[^\s\"'&;|<>()]{16,})"),
    ("generic_kv_secret", None,
     r"(?i)(?<![\w-])(?P<key>[\w-]*?(?:api[_-]?key|secret(?:[_-]key)?|password|passwd|token))"
     r"['\"]?\s*[:=]\s*['\"]?(?P<secret>\$\{[^}\s]+\}|[^\s\"'&;,|)}\]<>]+)"),
]
RULES = [(rule, kind, re.compile(pattern)) for rule, kind, pattern in _RULES]


def _placeholder(value: str) -> bool:
    lower = value.lower().strip("<>{}[]")
    return (
        lower.startswith(("your_", "example", "placeholder", "changeme", "replace_me"))
        or re.fullmatch(r"\$(?:[A-Za-z_]\w*|\{[^{}\s]+\})", value) is not None
        or len(set(lower.rstrip("="))) <= 1
        or re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", lower) is not None
    )


def _high_entropy(value: str) -> bool:
    if _placeholder(value) or value.isdecimal():
        return False
    if re.fullmatch(r"[0-9a-fA-F]{32,}", value):
        threshold = 3.0
    elif re.fullmatch(r"[A-Za-z0-9+/=_-]{16,}", value):
        threshold = min(4.5, math.log2(len(value)) - 0.5)
    else:
        return False
    return -sum((n / len(value)) * math.log2(n / len(value))
                for n in Counter(value).values()) >= threshold


def redact_text(text: str, counts: Counter) -> str:
    for rule, kind, pattern in RULES:
        def replace(match):
            if rule == "private_key_pem" and not match["body"].strip():
                return match[0]
            secret = match.groupdict().get("secret") or match[0]
            trailing = ""
            if rule == "generic_kv_secret":
                stripped = secret.rstrip(".")
                trailing = secret[len(stripped):]
                secret = stripped
            if rule != "private_key_pem" and _placeholder(secret):
                return match[0]
            if rule == "cli_flag_secret" and match["key"] == "-p" and "/" in secret:
                return match[0]  # `mkdir -p <path>`
            category = kind
            if category is None:
                key = match["key"].lower()
                if key.endswith(("apikey", "api_key", "api-key")):
                    category = "api_key"
                elif key.endswith("token"):
                    category = "token"
                else:
                    category = "password"
            password_field = (rule in ("generic_kv_secret", "cli_flag_secret")
                              and key.endswith(("password", "passwd")))
            if (rule in ("aws_secret_key", "generic_kv_secret", "cli_flag_secret") and not password_field
                    and not _high_entropy(secret)):
                return match[0]
            counts[category] += 1
            if rule != "private_key_pem" and "secret" in match.groupdict():
                start, end = match.span("secret")
                return match[0][:start - match.start()] + f"[REDACTED:{rule}]{trailing}" + match[0][end - match.start():]
            return f"[REDACTED:{rule}]"
        text = pattern.sub(replace, text)

    return text


def redact_envelope(envelope: dict) -> dict:
    meta = envelope.get("meta_json", {"version": 1})
    counts = Counter(meta.get("redacted", {}))

    def walk(value):
        if isinstance(value, str):
            return redact_text(value, counts)
        if isinstance(value, dict):
            result = {}
            for key, child in value.items():
                safe_key = redact_text(key, counts)
                if safe_key in result:
                    raise ValueError("metadata keys collide after redaction")
                # Preserve key/value context for metadata such as {"token": "..."}.
                if isinstance(child, str) and safe_key == key:
                    framed = f"{key}={child}"
                    safe = redact_text(framed, counts)
                    if safe.startswith(safe_key + "="):
                        result[safe_key] = safe[len(safe_key) + 1:]
                        continue
                result[safe_key] = walk(child)
            return result
        if isinstance(value, list):
            return [walk(child) for child in value]
        return value

    redacted_meta = walk({key: val for key, val in meta.items() if key != "redacted"})
    if "tags" in redacted_meta:
        redacted_meta["tags"] = list(dict.fromkeys(redacted_meta["tags"]))
    result = {**envelope, "content": redact_text(envelope["content"], counts),
              "session_id": redact_text(envelope["session_id"], counts), "meta_json": redacted_meta}
    if counts:
        redacted_meta["redacted"] = dict(counts)
    return result
