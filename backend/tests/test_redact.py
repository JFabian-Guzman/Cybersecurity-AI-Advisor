from __future__ import annotations

from pathlib import Path

import pytest

from app.ingestion.redact import REDACTED, redact_secrets

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def test_hardcoded_secrets_fixture_keeps_names_and_lines_but_drops_values() -> None:
    original = (FIXTURES / "Docker" / "repo-hardcoded-secrets" / "Dockerfile").read_text()

    redacted = redact_secrets(original)

    assert "sk-1234567890abcdef" not in redacted
    assert "SuperSecretPassw0rd!" not in redacted
    assert f"ARG API_KEY={REDACTED}" in redacted
    assert f"ENV DATABASE_PASSWORD={REDACTED}" in redacted
    assert redacted.count("\n") == original.count("\n")


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("ENV DB_PASSWORD=hunter2", f"ENV DB_PASSWORD={REDACTED}"),
        ('ENV A=1 API_TOKEN="abc def"', f"ENV A=1 API_TOKEN={REDACTED}"),
        ("ENV DB_PASSWORD hunter2 # old form", f"ENV DB_PASSWORD {REDACTED} # old form"),
        ("      - POSTGRES_PASSWORD=hunter2", f"      - POSTGRES_PASSWORD={REDACTED}"),
        ("  POSTGRES_PASSWORD: hunter2", f"  POSTGRES_PASSWORD: {REDACTED}"),
        ("  password: 'pass#word'", f"  password: {REDACTED}"),
        ("url: postgres://app:hunter2@db:5432/app", f"url: postgres://app:{REDACTED}@db:5432/app"),
        ("aws: AKIAABCDEFGHIJKLMNOP", f"aws: {REDACTED}"),  # gitleaks:allow
        ("RUN curl -H 'x: ghp_abcdefghijklmnopqrstuvwxyz0123'", f"RUN curl -H 'x: {REDACTED}'"),  # gitleaks:allow
        ("  PGPASS: hunter2", f"  PGPASS: {REDACTED}"),
        ("ENV DB_PASS=hunter2", f"ENV DB_PASS={REDACTED}"),
        # Line net: credential keyword plus a random-looking token
        (
            "RUN curl -H 'Authorization: Bearer abcDEF123ghiJKL456' https://api",  # gitleaks:allow
            f"RUN curl -H 'Authorization: Bearer {REDACTED}' https://api",
        ),
        ('args: ["--token", "tok12345xyz"]', f'args: ["--token", "{REDACTED}"]'),  # gitleaks:allow
        ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG", f"aws_secret_access_key = {REDACTED}"),  # gitleaks:allow
        ("RUN mysql -u root -pS3cr3tPassw0rd!", f"RUN mysql -u root {REDACTED}"),  # gitleaks:allow
    ],
)
def test_secret_values_are_redacted(line: str, expected: str) -> None:
    assert redact_secrets(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "ARG API_KEY",
        "ENV API_KEY=$API_KEY",
        "ENV API_KEY=${API_KEY}",
        "  password: {{ .Values.password }}",
        "automountServiceAccountToken: false",
        "            key: password",
        "    secretName: db-credentials",
        "FROM python:3.14-slim",
        "RUN pip install requests==2.32.0",
        "image: nginx:1.27",
        "COPY --chown=app auth/ /app/auth/",
        "# rotate the API key in v1.2.3",
        "ENV PATH=/usr/local/bin:$PATH",
        "RUN curl -fsSL https://download.docker.com/linux/gpg | apt-key add -",
        "            secretKeyRef:",
    ],
)
def test_references_and_benign_lines_are_unchanged(line: str) -> None:
    assert redact_secrets(line) == line


def test_kubernetes_secret_data_is_redacted_in_its_document_only() -> None:
    manifest = """\
apiVersion: v1
kind: ConfigMap
data:
  LOG_LEVEL: debug
---
apiVersion: v1
kind: Secret
metadata:
  name: db
stringData:
  username: admin
  config.yaml: |
    host: db
    port: 5432
data:
  tls.crt: LS0tLS1CRUdJTg==
type: Opaque
"""

    redacted = redact_secrets(manifest)

    assert "LOG_LEVEL: debug" in redacted
    for value in ("admin", "host: db", "5432", "LS0tLS1CRUdJTg=="):
        assert value not in redacted
    assert f"  name: {REDACTED}" in redacted
    assert f"  username: {REDACTED}" in redacted
    assert "kind: Secret" in redacted and "type: Opaque" in redacted and "stringData:" in redacted
    assert redacted.count("\n") == manifest.count("\n")


@pytest.mark.parametrize(
    "manifest",
    [
        # Secret item inside a List
        "kind: List\nitems:\n  - apiVersion: v1\n    kind: Secret\n    stringData: {pw: hunter2}\n",
        "  - kind: Secret\n    stringData:\n      pw: hunter2\n",
        # JSON on one line
        '{"apiVersion":"v1","kind":"Secret","data":{"pw":"hunter2"}}\n',
        # Comment at column 0 inside data, and kind after data
        "apiVersion: v1\ndata:\n# rotated monthly\n  pw: hunter2\nkind: Secret\n",
    ],
)
def test_every_value_of_a_secret_document_is_redacted(manifest: str) -> None:
    assert "hunter2" not in redact_secrets(manifest)


def test_other_kinds_starting_with_secret_are_not_treated_as_secrets() -> None:
    manifest = "kind: SecretProviderClass\nspec:\n  provider: vault\n"

    assert redact_secrets(manifest) == manifest


def test_kubernetes_env_value_is_redacted_when_its_name_is_secret() -> None:
    manifest = """\
env:
  - name: DB_PASSWORD
    value: hunter2
  - name: LOG_LEVEL
    value: debug
  - name: API_TOKEN
    valueFrom:
      secretKeyRef:
        name: api
        key: token
"""

    redacted = redact_secrets(manifest)

    assert "hunter2" not in redacted
    assert f"    value: {REDACTED}" in redacted
    assert "value: debug" in redacted
    assert "key: token" in redacted


def test_block_scalar_under_a_secret_name_is_redacted() -> None:
    text = "config:\n  password: |\n    line one\n    line two\n  user: app\n"

    redacted = redact_secrets(text)

    assert "line one" not in redacted and "line two" not in redacted
    assert "  user: app" in redacted


def test_private_key_body_is_redacted() -> None:
    text = (
        "COPY <<EOF /key.pem\n"
        "-----BEGIN RSA PRIVATE KEY-----\n"  # gitleaks:allow
        "MIIEowIBAAKCAQEA\n"
        "-----END RSA PRIVATE KEY-----\n"
        "EOF\n"
        'inline: "-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----"\n'  # gitleaks:allow
    )

    redacted = redact_secrets(text)

    assert "MIIEowIBAAKCAQEA" not in redacted
    assert "abc" not in redacted
    assert "-----BEGIN RSA PRIVATE KEY-----" in redacted
    assert redacted.count("\n") == text.count("\n")


def test_line_endings_are_preserved() -> None:
    assert redact_secrets("ENV DB_PASSWORD=x\r\nUSER 1000\r\n") == f"ENV DB_PASSWORD={REDACTED}\r\nUSER 1000\r\n"
