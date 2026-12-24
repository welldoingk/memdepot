"""Secret filter: runs on every text before it is hashed, embedded or stored.

`redact(text)` replaces credential-looking values with `[REDACTED:<kind>]` and reports what it found
(kind + line number only, never the value). Callers choose the policy:
  - "redact" (default): store the redacted text
  - "reject": refuse the text when anything was found

Rules are format-based and generic (known key prefixes, PEM blocks, bearer strings, URL passwords,
`key=value` / `key: value` with a credential-like key name). They are deliberately not entropy-only:
hashes, MAC addresses, UUIDs and file paths are common in notes and must survive.

Every pattern takes time in proportion to the text, whatever the text is: it starts at something rare, not at any letter, and no
two repeats that follow each other can take the same character. tests/test_time.py keeps it so.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    kind: str
    line: int   # 1-based line number (approximate once an earlier multi-line block was replaced)


class SecretRejected(ValueError):
    def __init__(self, findings: list[Finding]):
        self.findings = findings
        kinds = sorted({f.kind for f in findings})
        super().__init__(f"text rejected by secret filter: {', '.join(kinds)}")


def _mark(kind: str) -> str:
    return f"[REDACTED:{kind}]"


# --- 1. PEM private key blocks (multi-line). An unterminated block is cut to the end of the text.
_PEM_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----.*?(?:-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\Z)",
    re.DOTALL,
)

# --- 2. Tokens with a recognisable format.
_TOKEN_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("sk-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
    ("stripe-key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}")),
    ("slack-token", re.compile(r"\bxox[abeprs]-[A-Za-z0-9\-]{10,}")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("onepassword-token", re.compile(r"\bops_[A-Za-z0-9+/=_\-]{40,}")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("telegram-bot-token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b")),
    ("jwt", re.compile(r"(?:(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{8,}|\beyJ[A-Za-z0-9_\-]{8,400})\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
]

# --- 3. `Authorization: <scheme> <value>` and bare `Bearer <value>`.
_AUTH_HEADER_RE = re.compile(r"(?i)\b(authorization\s*[:=]\s*(?:[\"']\s*)?(?:bearer|basic|token)\s+)([^\s\"'`]+)")
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/\-]{16,}=*)")

# --- 4. Password inside a URL: scheme://user:password@host
# The user may be empty, and a password may hold an @: the last one before the path counts.
_URL_CRED_RE = re.compile(r"((?<=[a-z0-9+.\-])://(?!\[REDACTED:)[^/\s:@\"'`]*:)([^/\s\"'`]+)(@)", re.IGNORECASE)
# Or a token in the place of the user: `scheme://token@host`, also with a colon and anything after the token. A name stays: in a token there are 16 letters and
# digits, both of them, with nothing between.
_URL_TOKEN_RE = re.compile(r"((?<=[a-z0-9+.\-])://)([^/\s:@\"'`]{16,})(?=(?::[^/\s\"'`]*)?@)", re.IGNORECASE)
_RUN_RE = re.compile(r"[A-Za-z0-9]{16,}")

# --- 5. key=value / key: value with a credential-like key name.
_PASSWORD_WORDS = r"password|passwd|passphrase|pwd|비밀번호|패스워드"
_OTHER_WORDS = r"secret(?:[_\- ]?key)?|token|(?:api|access|private|auth)[_\- ]?key|credential|토큰|시크릿|(?:api|인증|비밀|액세스|접근) ?키"
_ASSIGN_RE = re.compile(
    r"(?i)((" + _PASSWORD_WORDS + "|" + _OTHER_WORDS + r")(?:[_\-]?(?:\d+|value|plain|b64))?)"  # key name ends with the word
    r"(\\?[\"'`]?\s*(?:=|:)\s*)"                                                                     # separator; \" in JSON inside a string
    r"(?:(\\?[\"'`])((?:(?!\4)(?:\\.|[^\n\\]))+)\4"                                                    # value in quotes: all of it, blanks too
    r"|([\"'`]?)([^\s\"'`,;]+)\6)"                                                                    # value without, or a quote that never closes
)

# Any other key (`TYPESAFE_KEY=...`, `Gemini 키: ...`). That word alone says little, and hashes and names stand after it, too: only what looks
# made up by a machine counts, small and capital letters with digits among them. A public key is no secret.
_KEY_RE = re.compile(r"(?i)((?<!public)(?<!public[_\- ])(?<!공개)(?<!공개 )(?:key|키)[\"'`]?\s*[:=]\s*[\"'`]?)([A-Za-z0-9_\-+/]{16,}={0,2})(?![A-Za-z0-9_\-+/.=])")

# --- 6. Command-line flags given with a space: --password hunter2, --token abc...
_FLAG_RE = re.compile(r"(?i)(--(?:" + _PASSWORD_WORDS + "|" + _OTHER_WORDS + r")\s+)(?:([\"'])((?:(?!\2)(?:\\.|[^\n\\]))+)\2|([^\s\"'`]+))")

_COMMAND_RE = re.compile(r"\A[a-z][\w./-]*\s(?:.*\s)?--?[a-z]")            # `op item get example --fields username`

# `비밀번호: 1Password에서 찾는다`, `비밀번호: 2026년부터 쓰지 않는다`: a name everybody knows, or a count with its unit, and nothing else
# than an ending after it. Anything beyond that is kept out as before.
_PROSE_RE = re.compile(
    r"(?i)(?:(?:1password|bitwarden|vaultwarden|keepass(?:xc)?|lastpass|dashlane)(?:에서|에도|에만|에|의|으로|로)"
    r"|\d{1,4}(?:년|개월|월|일|시간|자리|글자|번|회|개)(?:부터|까지|마다|이상|이하|이내|동안|에는|에|의|은|는|이|가|을|를|로|으로)?)"
)

_PLACEHOLDER_RE = re.compile(
    r"(?i)^(?:"
    r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?"        # $VAR, ${VAR}
    r"|\$\(.*"                               # $(command ...)
    r"|<[^>]*>?|\{\{.*|%\(.*|\[REDACTED:.*"  # <placeholder>, {{ template }}, already redacted
    r"|op://.*|vault:.*|secretref.*"         # references to a secret store, not the secret
    r"|[*x.\-_•]{3,}"                        # ***, xxx, ...
    r"|true|false|null|none|nil|yes|no|required|optional|string|str|unset|empty|todo|tbd"
    r"|없음|있음|필요|필요 ?없음|필수|선택|생략|미정|동일|변경|비공개|별도(?: ?(?:보관|전달|공유))?"
    r")$"
)


def _credential_like(value: str, password_key: bool, marked: bool = False) -> bool:
    """`marked`: the writer says where the value begins and ends (quotes), or assigns it (=)."""
    v = value.strip().rstrip(".)")
    if not v or _PLACEHOLDER_RE.match(v):
        return False
    if any(ord(c) > 126 for c in v):
        # Prose after "password:" is common in Korean notes (where it is kept, whom to ask), and so are passwords typed in Hangul.
        # Only the word itself is no reason to keep it: in quotes, after =, or mixed with digits or signs it is a value.
        mixed = any(c.isdigit() or c in "!@#$%^&*+=?~" for c in v) and len(v) >= 6
        return password_key and len(v) >= 4 and (marked or (mixed and not _PROSE_RE.fullmatch(v)))
    if any(c.isspace() for c in v) and not password_key:
        return any(_credential_like(part, False) for part in v.split())
    if v.startswith(("/", "~/", "./", "../")) or re.match(r"^[a-z][a-z0-9+.\-]*://", v, re.IGNORECASE):
        return False                      # a path or URL: a pointer to the secret, not the secret
    if password_key:
        return len(v) >= 4 and not v.isdigit() or (v.isdigit() and len(v) >= 6)
    if len(v) < 8:
        return False
    if v.isdigit():
        return len(v) >= 12               # token_count=8192 and friends are not secrets
    has_digit = any(c.isdigit() for c in v)
    has_alpha = any(c.isalpha() for c in v)
    mixed_case = any(c.islower() for c in v) and any(c.isupper() for c in v)
    return has_alpha and (has_digit or (mixed_case and len(v) >= 16))


def _made_up(value: str) -> bool:
    return any(any(c.islower() for c in run) and any(c.isupper() for c in run) and len(re.findall(r"\d+(?=[A-Za-z])", run)) >= 2 for run in _RUN_RE.findall(value))


def redact(text: str) -> tuple[str, list[Finding]]:
    """Return (text with secrets replaced, findings). Idempotent: redact(redact(x)[0]) finds nothing."""
    findings: list[tuple[int, str]] = []   # (char offset in the evolving text, kind)

    def sub(pattern: re.Pattern, kind: str, src: str, repl) -> str:
        def _r(m: re.Match) -> str:
            out = repl(m)
            if out != m.group(0):
                findings.append((m.start(), kind))
            return out
        return pattern.sub(_r, src)

    # Line numbers are computed against the original text, so collect offsets pass by pass.
    line_of: list[Finding] = []

    def flush(src_before: str) -> None:
        line, seen = 1, 0
        for off, kind in findings:                       # they come in the order of the text
            line, seen = line + src_before.count("\n", seen, off), off
            line_of.append(Finding(kind=kind, line=line))
        findings.clear()

    cur = text
    nxt = sub(_PEM_RE, "private-key", cur, lambda m: _mark("private-key"))
    flush(cur); cur = nxt

    for kind, pat in _TOKEN_PATTERNS:
        nxt = sub(pat, kind, cur, lambda m, k=kind: _mark(k))
        flush(cur); cur = nxt

    nxt = sub(_AUTH_HEADER_RE, "authorization", cur,
              lambda m: m.group(0) if _PLACEHOLDER_RE.match(m.group(2)) else m.group(1) + _mark("authorization"))
    flush(cur); cur = nxt

    def _bearer(m: re.Match) -> str:
        v = m.group(2)
        if _PLACEHOLDER_RE.match(v) or not (any(c.isdigit() for c in v) and any(c.isalpha() for c in v)):
            return m.group(0)
        return m.group(1) + _mark("bearer")
    nxt = sub(_BEARER_RE, "bearer", cur, _bearer)
    flush(cur); cur = nxt

    nxt = sub(_URL_CRED_RE, "url-password", cur,
              lambda m: m.group(0) if _PLACEHOLDER_RE.match(m.group(2)) else m.group(1) + _mark("url-password") + m.group(3))
    flush(cur); cur = nxt

    nxt = sub(_URL_TOKEN_RE, "url-token", cur,
              lambda m: m.group(1) + _mark("url-token") if any(any(c.isdigit() for c in run) and not run.isdigit() for run in _RUN_RE.findall(m.group(2))) else m.group(0))
    flush(cur); cur = nxt

    def _assign(m: re.Match) -> str:
        key, word, sep = m.group(1), m.group(2), m.group(3)
        quote, value = (m.group(4), m.group(5)) if m.group(4) else (m.group(6), m.group(7))
        is_pw = re.fullmatch(_PASSWORD_WORDS, word, re.IGNORECASE) is not None
        if quote == "`" and _COMMAND_RE.match(value):                      # how to get it, not what it is; it may still hold one
            return f"{key}{sep}{quote}{_ASSIGN_RE.sub(_assign, value)}{quote}"
        if not _credential_like(value, is_pw, marked=bool(quote) or "=" in sep):
            return m.group(0)
        return f"{key}{sep}{quote}{_mark('password' if is_pw else 'assigned-secret')}{quote}"
    nxt = sub(_ASSIGN_RE, "assignment", cur, _assign)
    flush(cur); cur = nxt

    def _flag(m: re.Match) -> str:
        is_pw = re.search(_PASSWORD_WORDS, m.group(1), re.IGNORECASE) is not None
        quote, value = m.group(2) or "", m.group(3) or m.group(4)
        if (not quote and value.startswith("-")) or not _credential_like(value, is_pw, marked=True):
            return m.group(0)
        return m.group(1) + quote + _mark("password" if is_pw else "assigned-secret") + quote
    nxt = sub(_KEY_RE, "assignment", cur, lambda m: m.group(1) + _mark("assigned-secret") if _made_up(m.group(2)) else m.group(0))
    flush(cur); cur = nxt

    nxt = sub(_FLAG_RE, "cli-flag", cur, _flag)
    flush(cur); cur = nxt

    return cur, line_of


def apply(text: str, policy: str = "redact") -> tuple[str, list[Finding]]:
    """Run the filter under a policy. Raises SecretRejected when policy is 'reject' and something was found."""
    clean, found = redact(text)
    if found and policy == "reject":
        raise SecretRejected(found)
    return clean, found
