from collections import Counter
from string import ascii_letters, digits

import pytest

from mneme.envelope import make_envelope
from mneme.redact import redact_envelope, redact_text

MIXED = ascii_letters + digits


@pytest.mark.parametrize(("rule", "sample"), [
    ("openai_key", "sk-proj-" + MIXED[:40]),
    ("anthropic_key", "sk-ant-api03-" + MIXED[:40]),
    ("github_token", "ghp_" + MIXED[:36]),
    ("aws_access_key", "AKIA" + ascii_letters[26:38] + digits[:4]),
    ("aws_secret_key", "AWS_SECRET_ACCESS_KEY=" + MIXED[:40]),
    ("gcp_api_key", "AIza" + MIXED[:35]),
    ("slack_token", "xoxb-" + MIXED[:24]),
    ("slack_webhook", "https://hooks.slack.com/services/TFAKE/BFAKE/" + MIXED[:24]),
    ("stripe_key", "rk_live_" + MIXED[:24]),
    ("huggingface_token", "hf_" + MIXED[:31]),
    ("pypi_npm_token", "npm_" + MIXED[:36]),
    ("jwt_token", ".".join(("eyJ" + MIXED[:11], "eyJ" + MIXED[11:22], MIXED[22:34]))),
    ("private_key_pem", "-----BEGIN PRIVATE KEY-----\n" + MIXED * 2 + "\n-----END PRIVATE KEY-----"),
    ("db_conn_password", "postgresql://user:fake-password@localhost/db"),
    ("auth_header", "Authorization: Bearer " + MIXED[:36]),
    ("generic_kv_secret", "api_key=" + MIXED[:40]),
])
def test_rules(rule, sample):
    counts = Counter()
    assert f"[REDACTED:{rule}]" in redact_text(sample, counts)
    assert counts.total() == 1


@pytest.mark.parametrize("sample", [
    "api_key=your_api_key_placeholder",
    "Authorization: Bearer YOUR_TOKEN_PLACEHOLDER",
    "password=" + "x" * 40,
    "commit " + "0123456789abcdef" * 2 + "01234567",
    "token=019b76da-a800-7001-8000-000000000001",
    "api_key=" + "00000000000000000000",
    "-----BEGIN PRIVATE KEY-----",
])
def test_placeholders_and_unlabelled_hashes_are_preserved(sample):
    counts = Counter()
    assert redact_text(sample, counts) == sample
    assert not counts


def test_paths_are_preserved_and_nested_secrets_are_redacted():
    paths = r"/Users/fake/work /home/fake/file C:\Users\fake\workspace"
    envelope = make_envelope(
        paths, session="cli:demo",
        meta={"version": 1, "cwd": "/Users/fake/project", "agent": {"token": MIXED[:40]}},
    )
    result = redact_envelope(envelope)
    assert result["content"] == paths
    assert result["meta_json"]["cwd"] == "/Users/fake/project"
    assert result["meta_json"]["agent"]["token"] == "[REDACTED:generic_kv_secret]"
    assert result["meta_json"]["redacted"] == {"token": 1}
    assert redact_envelope(result) == result


def test_hex_with_secret_context_is_redacted():
    assert redact_text("password=" + "0123456789abcdef" * 2, Counter()).endswith(
        "[REDACTED:generic_kv_secret]"
    )


@pytest.mark.parametrize("assignment", [
    "OPENAI_API_KEY=", "DB_PASSWORD=", "MY_TOKEN=", "client_secret=", "SECRET_KEY=", "x-api-key: ",
])
def test_prefixed_secret_assignments(assignment):
    fake = MIXED[13:45]
    assert redact_text(assignment + fake, Counter()) == assignment + "[REDACTED:generic_kv_secret]"


@pytest.mark.parametrize("length", [24, 32])
def test_contextual_token_below_fixed_entropy_cap(length):
    token = MIXED[20:20 + length]
    assert redact_text(f"token={token}", Counter()) == "token=[REDACTED:generic_kv_secret]"


def test_password_with_punctuation():
    fake = "Xk9#mP2qL8vN4rT7wZ!aQ"
    assert redact_text(f"password={fake}", Counter()) == "password=[REDACTED:generic_kv_secret]"


@pytest.mark.parametrize("reference", ["$DB_PASS", "${DB_PASS}"])
def test_shell_reference_is_preserved(reference):
    assert redact_text(f"password={reference}", Counter()) == f"password={reference}"


def test_dollar_sign_is_allowed_in_actual_password():
    assert redact_text("postgres://u:pa$$w0rd123@db/x", Counter()) == (
        "postgres://u:[REDACTED:db_conn_password]@db/x"
    )


@pytest.mark.parametrize("path", [
    "file:///Users/example/project/a",
    r"d:\uSeRs\example\project\a",
])
def test_file_url_and_windows_home_paths_are_preserved(path):
    counts = Counter()
    assert redact_text(path, counts) == path
    assert not counts


@pytest.mark.parametrize(("prefix", "rule"), [
    ("sk-svcacct-", "openai_key"), ("sk-ant-admin01-", "anthropic_key"),
])
def test_admin_and_service_account_prefixes(prefix, rule):
    assert redact_text(prefix + MIXED[:30], Counter()) == f"[REDACTED:{rule}]"


def test_unterminated_pem_redacts_remaining_input():
    text = "before\n-----BEGIN OPENSSH PRIVATE KEY-----\n" + MIXED[:24]
    assert redact_text(text, Counter()) == "before\n[REDACTED:private_key_pem]"


@pytest.mark.parametrize("template", [
    "?access_token={}&state=1",
    "token={}.",
    "(token={})",
    "MY_TOKEN={}|",
    "token={};foo=bar",
    "api_key={},",
])
def test_redaction_preserves_delimiters(template):
    counts = Counter()
    assert redact_text(template.format(MIXED[13:45]), counts) == template.format(
        "[REDACTED:generic_kv_secret]"
    )
    assert counts.total() == 1


@pytest.mark.parametrize("command", [
    "gh auth login --with-token {}", "tool --token '{}' --verbose", "tool --api-key {}",
    "mysql -u fake -p {}", "db --password {}", 'curl -H "Authorization: Bearer {}"',
])
def test_space_separated_option_secret(command):
    secret = "Zx9Qw3Er7Ty1Ui5Op2AsDf"
    result = redact_text(command.format(secret), Counter())
    assert secret not in result and "[REDACTED:" in result


@pytest.mark.parametrize("command", [
    "mkdir -p /Users/fake/some/long/dir", "mkdir -p some_long_directory_name", "tool --password short",
    "tool --token $FAKE_TOKEN_VARIABLE", "tool --token your_token_goes_here", "grep -p aaaaaaaaaaaaaaaaaaaa",
])
def test_space_separated_option_false_positives(command):
    assert redact_text(command, Counter()) == command


def test_query_password_preserves_following_parameter():
    assert redact_text("password=hunter2&x=1", Counter()) == (
        "password=[REDACTED:generic_kv_secret]&x=1"
    )
