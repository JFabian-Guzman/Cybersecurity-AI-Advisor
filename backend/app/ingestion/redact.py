from __future__ import annotations

import math
import re
from collections import Counter

REDACTED = "[REDACTED]"

# Broader than the scanner's SECRET_KEY_PATTERN: redaction may over-match, a finding may not.
_SECRET_HINT = re.compile(r"(KEY|SECRET|PASS|PWD|TOKEN|CRED|AUTH|BEARER|PRIVATE)", re.IGNORECASE)

# Key names that match _SECRET_HINT but only point at a secret (Kubernetes secretKeyRef etc.).
_REFERENCE_NAMES = frozenset({"key", "keyref", "secretname", "secretref", "secretkeyref"})
_SAFE_VALUES = frozenset({"", "true", "false", "yes", "no", "on", "off", "null", "~"})
_KEY_NAME = r"[A-Za-z_][A-Za-z0-9_.-]*"
_TRAILING_COMMENT = r"(?P<comment>\s+#.*)?$"

# YAML `key: value` (also a list item `- key: value`).
_MAPPING = re.compile(
    rf"^(?P<prefix>\s*(?:-\s+)?[\"']?(?P<name>{_KEY_NAME})[\"']?\s*:\s+)(?P<value>.*?){_TRAILING_COMMENT}"
)
# YAML key that opens a nested block: `data:` or a block scalar `password: |`.
_BLOCK_OPENER = re.compile(
    rf"^(?P<indent>\s*)(?:-\s+)?[\"']?(?P<name>{_KEY_NAME})[\"']?\s*:\s*(?P<block>[|>][-+]?\d*)?\s*(#.*)?$"
)
# `NAME=value`: Dockerfile ENV/ARG, compose environment lists, command-line flags, URLs.
_ASSIGNMENT = re.compile(rf"(?P<name>{_KEY_NAME})=(?P<value>\"[^\"]*\"|'[^']*'|[^\s\"']+)")
# Legacy Dockerfile form without `=`: `ENV NAME value`.
_DOCKER_SPACE_FORM = re.compile(
    rf"^(?P<prefix>\s*(?:ENV|ARG)\s+(?P<name>{_KEY_NAME})\s+)(?P<value>[^=\s].*?){_TRAILING_COMMENT}", re.I
)
# Kubernetes env entry: `- name: DB_PASSWORD` followed by `value: ...`.
_ENV_NAME = re.compile(r"^\s*-?\s*name:\s*[\"']?(?P<name>[^\s\"']+)[\"']?\s*$")
_ENV_VALUE = re.compile(rf"^(?P<prefix>\s*value:\s+)(?P<value>.*?){_TRAILING_COMMENT}")
# Matches `kind: Secret`, `- kind: Secret` and JSON `"kind":"Secret"`; not `SecretProviderClass`.
_SECRET_KIND = re.compile(r"[\"']?\bkind[\"']?\s*:\s*[\"']?Secret\b(?![-.])")
_DOCUMENT_SEPARATOR = re.compile(r"^---")
# Keys whose value describes a Secret rather than holding its data.
_SECRET_DOC_KEPT_KEYS = frozenset({"apiVersion", "kind", "type"})
_BLOCK_SCALAR = re.compile(r"^[|>][-+]?\d*$")

_PEM_BEGIN_TEXT = r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
_PEM_END_TEXT = r"-----END [A-Z ]*PRIVATE KEY-----"
_PEM_BEGIN = re.compile(_PEM_BEGIN_TEXT)
_PEM_END = re.compile(_PEM_END_TEXT)
_INLINE_PEM = re.compile(rf"({_PEM_BEGIN_TEXT}).*?({_PEM_END_TEXT})")
_URL_PASSWORD = re.compile(r"(?P<prefix>\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)(?P<value>[^@\s/]+)(?=@)")
# Credential shapes recognisable without a key name.
_KNOWN_CREDENTIALS = (
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"\bsk[-_](?:live_|test_)?[A-Za-z0-9_-]{16,}"),  # OpenAI / Stripe style keys
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),  # Slack tokens
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),  # JWT
)
# Line net: a candidate is a run of credential characters; `=`, `:`, quotes, commas and brackets
# split it, so `--token X`, `Bearer X` and `password = X` each isolate X.
_CANDIDATE_TOKEN = re.compile(r"[A-Za-z0-9+/_\-.~!@#$%^&*]{8,}")
# Generated credentials carry digits or symbols; identifiers like `automountServiceAccountToken` do not.
_STRONG_CHARS = re.compile(r"[0-9+/!@#%^&*~]")
_MIN_TOKEN_ENTROPY = 3.0  # bits per character


def redact_secrets(text: str) -> str:
    """Return *text* with secret values replaced by ``[REDACTED]``; line count is unchanged."""
    lines = text.splitlines(keepends=True)
    redactor = _LineRedactor()
    return "".join(
        redactor.redact(line, in_secret_doc)
        for line, in_secret_doc in zip(lines, _secret_document_flags(lines), strict=True)
    )


def _secret_document_flags(lines: list[str]) -> list[bool]:
    """For each line, whether it belongs to a YAML document declaring ``kind: Secret``."""
    flags = [False] * len(lines)
    separators = [index for index, line in enumerate(lines) if _DOCUMENT_SEPARATOR.match(line)]
    start = 0
    for end in [*separators, len(lines)]:
        if any(_SECRET_KIND.search(line) for line in lines[start:end]):
            flags[start:end] = [True] * (end - start)
        start = end
    return flags


class _LineRedactor:
    """Redacts one line at a time, carrying the multi-line context YAML and PEM blocks need.

    Each ``_redact_*`` / ``_track_*`` handler returns the finished line when it owns it, or None to
    let the next one try.
    """

    def __init__(self) -> None:
        self._in_pem = False
        self._block_indent: int | None = None
        self._env_value_is_secret = False

    def redact(self, raw: str, in_secret_doc: bool) -> str:
        line = raw.rstrip("\r\n")
        redacted = _redact_secret_doc_line(line) if in_secret_doc else self._redact_line(line)
        return redacted + raw[len(line) :]

    def _redact_line(self, line: str) -> str:
        line = self._redact_values(line)
        return _redact_random_tokens(line) if _SECRET_HINT.search(line) else line

    def _redact_values(self, line: str) -> str:
        for handler in (
            self._redact_pem_line,
            self._redact_secret_block_line,
            self._redact_env_value,
            self._track_block_opener,
        ):
            handled = handler(line)
            if handled is not None:
                return handled
        self._track_env_name(line)
        return _redact_single_line(line)

    def _redact_pem_line(self, line: str) -> str | None:
        if self._in_pem:
            self._in_pem = not _PEM_END.search(line)
            return _replace_content(line) if self._in_pem else line
        if _PEM_BEGIN.search(line) and not _PEM_END.search(line):
            self._in_pem = True
            return line
        return None

    def _redact_secret_block_line(self, line: str) -> str | None:
        if self._block_indent is None:
            return None
        if not line.strip() or _indent(line) > self._block_indent:
            return _redact_nested(line)
        self._block_indent = None
        return None

    def _redact_env_value(self, line: str) -> str | None:
        env_value_is_secret, self._env_value_is_secret = self._env_value_is_secret, False
        value = _ENV_VALUE.match(line)
        if env_value_is_secret and value and not _is_safe_value(value["value"]):
            return _replace_value(value)
        return None

    def _track_block_opener(self, line: str) -> str | None:
        opener = _BLOCK_OPENER.match(line)
        if opener is None:
            return None
        if opener["block"] and _is_secret_name(opener["name"]):
            self._block_indent = len(opener["indent"])
        return line

    def _track_env_name(self, line: str) -> None:
        env_name = _ENV_NAME.match(line)
        if env_name:
            self._env_value_is_secret = _is_secret_name(env_name["name"])


def _redact_single_line(line: str) -> str:
    line = _redact_mapping(line)
    line = _redact_assignments(line)
    return _redact_known_credentials(line)


def _redact_secret_doc_line(line: str) -> str:
    """A line of a ``kind: Secret`` document: keep its structure, drop every value."""
    if not line.strip() or _DOCUMENT_SEPARATOR.match(line) or _BLOCK_OPENER.match(line):
        return line
    mapping = _MAPPING.match(line)
    if mapping and mapping["name"] in _SECRET_DOC_KEPT_KEYS:
        return line
    return _redact_nested(line)


def _redact_random_tokens(line: str) -> str:
    return _CANDIDATE_TOKEN.sub(lambda m: REDACTED if _looks_random(m[0]) else m[0], line)


def _looks_random(token: str) -> bool:
    """Whether *token* looks like a generated credential rather than a word, identifier or path."""
    if token.startswith(("/", "./", "~/", "$")) or not any(char.isalpha() for char in token):
        return False
    if not _STRONG_CHARS.search(token):
        return False
    counts = Counter(token).values()
    entropy = -sum(count / len(token) * math.log2(count / len(token)) for count in counts)
    return entropy >= _MIN_TOKEN_ENTROPY


def _redact_nested(line: str) -> str:
    """A line inside a secret block: keep a nested key, drop its value or the whole text."""
    mapping = _MAPPING.match(line)
    if mapping:
        return _replace_value(mapping)
    return _replace_content(line)


def _redact_mapping(line: str) -> str:
    mapping = _MAPPING.match(line)
    return _replace_value(mapping) if mapping and _holds_secret(mapping) else line


def _redact_assignments(line: str) -> str:
    docker = _DOCKER_SPACE_FORM.match(line)
    if docker and _holds_secret(docker):
        return _replace_value(docker)
    return _ASSIGNMENT.sub(lambda m: f"{m['name']}={REDACTED}" if _holds_secret(m) else m[0], line)


def _redact_known_credentials(line: str) -> str:
    line = _INLINE_PEM.sub(rf"\1{REDACTED}\2", line)
    line = _URL_PASSWORD.sub(
        lambda m: m[0] if _is_safe_value(m["value"]) else f"{m['prefix']}{REDACTED}",
        line,
    )
    for pattern in _KNOWN_CREDENTIALS:
        line = pattern.sub(REDACTED, line)
    return line


def _holds_secret(match: re.Match[str]) -> bool:
    """Whether a matched key/value pair has a secret-looking name and a value that is not a reference."""
    return _is_secret_name(match["name"]) and not _is_safe_value(match["value"])


def _is_secret_name(name: str) -> bool:
    return name.lower() not in _REFERENCE_NAMES and _SECRET_HINT.search(name) is not None


def _is_safe_value(value: str) -> bool:
    """Values that carry no secret: empty, booleans, and references such as ``$VAR`` or ``{{ }}``."""
    unquoted = value.strip().strip("\"'")
    return unquoted.lower() in _SAFE_VALUES or unquoted.startswith(("$", "{{"))


def _replace_value(match: re.Match[str]) -> str:
    # A block-scalar indicator (`|`, `>`) is not the value: the value is on the lines below, which
    # the block rule redacts. Replacing the indicator would turn the block into broken YAML.
    if _BLOCK_SCALAR.match(match["value"]):
        return match[0]
    return f"{match['prefix']}{REDACTED}{match['comment'] or ''}"


def _replace_content(line: str) -> str:
    return f"{line[: _indent(line)]}{REDACTED}" if line.strip() else line


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())
