"""Secret filter unit tests. Every credential below is made up for the test."""
import time

import pytest

from memdepot.secret_filter import SecretRejected, apply, redact

FAKE_GOOGLE = "AIza" + "Sy" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"          # AIza + 35 chars
FAKE_SK = "sk-" + "proj-" + "abcdEFGH1234ijklMNOP5678qrstUVWX"
FAKE_GH = "ghp_" + "0123456789abcdefghijABCDEFGHIJ0123456789"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0" + "." + "c2lnbmF0dXJlX2Zha2VfdmFsdWU"
FAKE_PEM_BODY = "b3BlbnNzaC1rZXkt" + "djEAAAAABG5vbmU"
FAKE_PEM = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\n" + FAKE_PEM_BODY + "\nAAAAfake\n-----END " + "OPENSSH PRIVATE KEY-----"
FAKE_BEARER = "abc123DEF45" + "6ghi789JKL"
FAKE_API_KEY = "3f9a8b7c6d" + "5e4f3a2b1c"
FAKE_TOKEN_VAL = "Zx81kQp0" + "2LmN77vB"


@pytest.mark.parametrize("text,kind,secret", [
    (f"Gemini 키는 {FAKE_GOOGLE} 이다", "google-api-key", FAKE_GOOGLE),
    (f"export OPENAI_KEY={FAKE_SK}", "sk-key", FAKE_SK),
    (f"git remote set-url origin https://{FAKE_GH}@github.com/x/y", "github-token", FAKE_GH),
    (f"cookie: session={FAKE_JWT}", "jwt", FAKE_JWT),
    (f"서버 키:\n{FAKE_PEM}\n끝", "private-key", FAKE_PEM_BODY),
    (f"curl -H 'Authorization: Bearer {FAKE_BEARER}' http://x", "authorization", FAKE_BEARER),
    ("헤더에 bearer 9f8e7d6c5b4a39281706f5e4d3c2b1a0 를 넣는다", "bearer", "9f8e7d6c5b4a39281706f5e4d3c2b1a0"),
    ("DB_PASSWORD=hunter2!", "assignment", "hunter2!"),
    ('{"pass§word": "c0rrect-h0rse"}', "assignment", "c0rrect-h0rse"),
    (f"api_key: {FAKE_API_KEY}", "assignment", FAKE_API_KEY),
    (f"SM_API_TOKEN = '{FAKE_TOKEN_VAL}'", "assignment", FAKE_TOKEN_VAL),
    ("DB_PASSWORD_2: p4ss-w0rd", "assignment", "p4ss-w0rd"),
    ("postgresql://memdepot:s3cr3tPw@127.0.0.1:5432/db", "url-password", "s3cr3tPw"),
    ("mysql --password Tr0ub4dor --host db", "cli-flag", "Tr0ub4dor"),
    # quotes say where the value ends, blanks and all
    ('pass§word="two fake words"', "assignment", "fake words"),
    ("pass§phrase: 'correct horse battery'", "assignment", "horse battery"),
    ('{"db_pass§word": "with \\"quotes\\" in it", "port": 1}', "assignment", "in it"),
    (r'{\"pass§word\": \"inside a string\"}', "assignment", "inside a string"),
    ('api_to§ken = "Zx81 kQp02LmN77vB"', "assignment", "kQp02LmN77vB"),
    ('mysql --pass§word "MadeupValue42" --host db', "cli-flag", "MadeupValue42"),
    ("mysql --pass§word 'made up 42'", "cli-flag", "made up 42"),
    # a password typed in Hangul, and Korean names of the field
    ("pass§word=가짜문자42", "assignment", "가짜문자42"),
    ("pass§word: 가짜문자42!", "assignment", "가짜문자42!"),
    ('pass§word: "가짜비밀문장"', "assignment", "가짜비밀문장"),
    ("비밀§번호: Abcd1234!", "assignment", "Abcd1234!"),
    ("관리자 비밀§번호 = hunter2x", "assignment", "hunter2x"),
    # a command in backticks is not the password, but it may hold one
    ("1Pass§word: `tool --to§ken=Zx81kQp02LmN77vB --list`", "assignment", "Zx81kQp02LmN77vB"),
    ("pass§word: `tool --pass§word MadeupValue42`", "cli-flag", "MadeupValue42"),
    ("pass§word: `two fake words`", "assignment", "fake words"),
    # nearly a place or a date, but no more than nearly
    ("비밀§번호: 1Passwordx9!", "assignment", "1Passwordx9!"),
    ("비밀§번호: 2026년가을바다", "assignment", "2026년가을바다"),
    ("비밀§번호: 20261225년부터", "assignment", "20261225년부터"),
    ('비밀§번호: "2026년부터"', "assignment", "2026년부터"),
    ("비밀§번호=2026년부터", "assignment", "2026년부터"),
    ("my.app-db_pass§word: hunter2x", "assignment", "hunter2x"),
    # URLs without a user, and with an @ in the password
    ("postgres:§//:NotReal42@db/a", "url-password", "NotReal42"),
    # a token in the place of the user, as Gitea and others take it
    (f"git clone https:§//{FAKE_API_KEY * 2}@git.example.com/me/repo.git", "url-token", FAKE_API_KEY),
    (f"https:§//{FAKE_TOKEN_VAL}:x-oauth-basic§@git.example.com/repo", "url-token", FAKE_TOKEN_VAL),
    (f"https:§//oauth2:{FAKE_API_KEY}@git.example.com/repo", "url-password", FAKE_API_KEY),
    # names of a key in Korean, and with a blank
    (f"토§큰: {FAKE_TOKEN_VAL}", "assignment", FAKE_TOKEN_VAL),
    (f"시크§릿 = {FAKE_TOKEN_VAL}", "assignment", FAKE_TOKEN_VAL),
    (f"날씨 서비스 인증§키: {FAKE_API_KEY}", "assignment", FAKE_API_KEY),
    (f"API §키: `{FAKE_API_KEY}`", "assignment", FAKE_API_KEY),
    (f"API§키는 여기에. api§키={FAKE_API_KEY}", "assignment", FAKE_API_KEY),
    (f"비밀 §키: {FAKE_API_KEY}", "assignment", FAKE_API_KEY),
    (f"api §key: {FAKE_API_KEY}", "assignment", FAKE_API_KEY),
    (f"The Secret §Key = '{FAKE_TOKEN_VAL}'", "assignment", FAKE_TOKEN_VAL),
    # a key of a service that has no name of its own for it
    ("TypeSafe §키: ts-Zq81§LmVt73RfYx20", "assignment", "Zq81LmVt73RfYx20"),
    ("export TYPESAFE_§KEY=Zq81§LmVt73RfYx20Wb4K", "assignment", "Zq81LmVt73RfYx20Wb4K"),
    ("redis:§//:NotReal42@cache:6379/0", "url-password", "NotReal42"),
    ("postgresql:§//app:p@ssNotReal@db/a", "url-password", "p@ssNotReal"),
])
def test_redacts_credentials(text, kind, secret):
    text = text.replace("§", "")                  # so that this file itself has nothing that looks like a password
    clean, found = redact(text)
    assert secret not in clean
    assert "[REDACTED:" in clean
    assert kind in {f.kind for f in found}


@pytest.mark.parametrize("text", [
    "workstation MAC 은 00:53:00:1A:2B:3C 이고 POST http://127.0.0.1:9090/wake 로 켠다",
    "sha256 46f9d92ed812eb5c728f50dedeefedb148b594d8a78978a50af415642427caa7",
    "uuid 0b8f6c1e-2d3a-4e5f-8a9b-0c1d2e3f4a5b 로 저장",
    "max_tokens=8192, token_count: 1200",
    "password: <your password>  /  PASSWORD=$DB_PASSWORD  /  token=${GITHUB_TOKEN}",
    "키는 vault:secret/data/app#api_key 에서 읽는다",
    "api_key=op://vault/item/credential",
    "token_file=/run/secrets/gh  secret_path: ~/.config/app/secret",
    "chrome --password-store=basic --remote-debugging-port=9222",
    "secret_name=my-app-secret1  token_type: Bearer  password_policy=strict",
    "- 1Password: `op item get example --fields username` 으로 읽는다",
    "Bearer token 인증을 쓴다. 토큰: 필요 없음",
    "password 는 비밀 저장소에 있다",
    "password: 서버실 금고에 있음, 비밀번호: 없음, 비밀번호는 담당자에게 묻는다",
    "비밀번호: 1Password에서 찾는다",
    "password: Bitwarden에 있다, 비밀번호: 2026년부터 사용하지 않는다, 패스워드: 12자리 이상",
    'password="<your password>" 또는 password="$DB_PASSWORD", --password "${PW}"',
    'token: "the one from the settings page"  secret = "see the wiki"',
    "http://127.0.0.1:3000/@user 와 https://host/a:b@c, ws://[::1]:80/",
    "https://deploy§@git.example.com/a.git, ssh://build-user-2024@host, https://my-long-service-account-2@host/x, https://first.last.of.the.team@host",
    "https://example.com/@user/a1b2c3d4e5f6a7b8c9d0, 메일은 someone1234567890@example 로",
    "토큰: 필요 없음, 토큰: 8192개, 토큰은 하루 뒤에 만료된다. 시크릿: 저장소에 있음",
    "인증키: 담당자에게 묻는다, API 키: 없음, API 키: 콘솔에서 만든다, 비밀 키: vault:secret/app, 액세스 키: <발급받은 키>",
    "api key: see the wiki, access key: required, the secret key = $APP_SECRET, no api key is needed",
    "단축키: Ctrl+Shift+P, 정렬 키: created_at, 키: deploy.day, 결정 키: checker-model-2026, primary key: note_id",
    "cache key: 46f9d92ed812eb5c728f50dedeefedb148b594d8a78978a50af415642427caa7, key: 0b8f6c1e-2d3a-4e5f-8a9b-0c1d2e3f4a5b",
    "key: userProfileSettingsVersion2, 키: oauth2ClientSettingsName, public key: Zq81LmVt73RfYx20Wb4KZq81LmVt73RfYx20Wb4K=",
    "매일 07:00 브리핑, ssh build-box, /srv/media/archive/clips",
])
def test_keeps_ordinary_text(text):
    text = text.replace("§", "")
    clean, found = redact(text)
    assert clean == text
    assert found == []


def test_redaction_is_idempotent_and_keeps_context():
    text = f"line one\napi_key={FAKE_GOOGLE}\nline three"
    clean, found = redact(text)
    assert clean.splitlines()[0] == "line one" and clean.splitlines()[2] == "line three"
    assert found[0].line == 2
    again, found2 = redact(clean)
    assert again == clean and found2 == []
    for text in (f"https:§//{FAKE_GH}@github.com/x/y", f"https:§//{FAKE_API_KEY}@git.example.com", f"https:§//{FAKE_TOKEN_VAL}:x@h", f"API §키: {FAKE_API_KEY}", f"X_§KEY='{FAKE_TOKEN_VAL}'"):
        clean, found = redact(text.replace("§", ""))
        assert found and redact(clean) == (clean, []) and clean.count("[REDACTED:") == len(found)


def test_quotes_that_never_close_and_many_backslashes_take_no_time():
    began = time.thread_time()
    key = "password" + "="
    for text in (key + '"' + "\\" * 50_000, key + '"' + "a" * 100_000, key * 20_000, "x://" + ":@" * 50_000 + " "):
        redact(text)
    assert time.thread_time() - began < 5


def test_unterminated_private_key_is_cut_to_the_end():
    header = "-----BEGIN " + "RSA PRIVATE KEY-----"
    clean, found = redact(f"note\n{header}\nMIIEfake\nmore")
    assert "MIIEfake" not in clean and [f.kind for f in found] == ["private-key"]


def test_reject_policy():
    with pytest.raises(SecretRejected) as e:
        apply(f"key {FAKE_SK}", policy="reject")
    assert FAKE_SK not in str(e.value)
    assert apply("nothing here", policy="reject") == ("nothing here", [])
