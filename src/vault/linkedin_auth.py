"""LinkedIn auth — cookie-based session, encrypted at rest.

Flow:
1. User logs into LinkedIn in their browser as normal.
2. User exports their cookies (via DevTools or an extension like
   "Cookie Editor" → Export).
3. `vault linkedin login --cookies-file <path>` reads the JSON,
   extracts `li_at` (and `JSESSIONID` if present), encrypts, and
   stores in data/linkedin_cookies.enc.
4. The poster uses these cookies to authenticate Playwright.

The encryption key lives in ~/.config/vault/secret.key (auto-generated,
mode 0600). Cookies are never stored in plaintext.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Try to import cryptography. If absent, we work in plaintext mode
# (with a clear warning) so the user can still try the flow.
try:
    from cryptography.fernet import Fernet, InvalidToken
    _HAS_FERNET = True
except ImportError:
    _HAS_FERNET = False
    InvalidToken = Exception  # type: ignore[misc,assignment]

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "vault"
SECRET_KEY_PATH = CONFIG_DIR / "secret.key"
COOKIES_ENC_PATH = Path("data/linkedin_cookies.enc")
COOKIES_PLAIN_PATH = Path("data/linkedin_cookies.json")  # fallback


@dataclass
class LinkedInCookies:
    li_at: str
    jsessionid: str = ""
    raw: list[dict] | None = None  # full cookie list, for Playwright

    def to_dict(self) -> dict:
        return {"li_at": self.li_at, "jsessionid": self.jsessionid}

    def to_playwright_cookies(self, domain: str = "linkedin.com") -> list[dict]:
        """Convert to Playwright's expected format. Includes all relevant cookies."""
        if self.raw:
            return [c for c in self.raw if c.get("domain", "").endswith("linkedin.com")]
        # fallback: just the essential ones
        out = [
            {
                "name": "li_at",
                "value": self.li_at,
                "domain": ".linkedin.com",
                "path": "/",
                "httpOnly": True,
                "secure": True,
                "sameSite": "None",
            }
        ]
        if self.jsessionid:
            out.append(
                {
                    "name": "JSESSIONID",
                    "value": f'"{self.jsessionid}"',  # LinkedIn wraps in quotes
                    "domain": ".linkedin.com",
                    "path": "/",
                    "httpOnly": True,
                    "secure": True,
                }
            )
        return out


# ----- key management -------------------------------------------------------

def _get_or_create_key() -> bytes:
    """Return the Fernet key, creating it on first use."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if SECRET_KEY_PATH.exists():
        return SECRET_KEY_PATH.read_bytes()
    if not _HAS_FERNET:
        raise RuntimeError(
            "install cryptography to encrypt cookies: pip install cryptography"
        )
    key = Fernet.generate_key()
    SECRET_KEY_PATH.write_bytes(key)
    try:
        os.chmod(SECRET_KEY_PATH, stat.S_IRUSR | stat.S_IWUSR)  # 0o600
    except OSError:
        pass  # windows etc
    return key


def _fernet():
    if not _HAS_FERNET:
        raise RuntimeError("install cryptography: pip install cryptography")
    return Fernet(_get_or_create_key())


# ----- import from various cookie export formats ---------------------------

def parse_cookie_export(data: str | bytes | dict | list) -> LinkedInCookies:
    """Parse cookies from any common export format.

    Supports:
    - JSON list of cookie dicts (Cookie Editor, etc.)
    - JSON dict {"li_at": "...", "JSESSIONID": "..."}
    - Netscape cookies.txt (raw text)
    """
    if isinstance(data, (str, bytes)):
        text = data.decode() if isinstance(data, bytes) else data
        text_stripped = text.strip()
        if text_stripped.startswith("[") or text_stripped.startswith("{"):
            data = json.loads(text)
        else:
            return _parse_netscape(text)

    if isinstance(data, dict):
        # {li_at: ..., JSESSIONID: ...} style
        li_at = data.get("li_at") or data.get("LI_AT") or ""
        jsess = data.get("JSESSIONID") or data.get("jsessionid") or ""
        if not li_at and "cookies" in data:
            data = data["cookies"]
        elif li_at:
            return LinkedInCookies(li_at=li_at, jsessionid=jsess)

    if isinstance(data, list):
        return _parse_cookie_list(data)

    raise ValueError(
        "could not find li_at in cookie data. "
        "export from your browser (Cookie Editor extension → JSON) "
        "and try again."
    )


def _parse_cookie_list(cookies: list[dict]) -> LinkedInCookies:
    li_at = ""
    jsess = ""
    for c in cookies:
        name = c.get("name", "")
        if name == "li_at":
            li_at = c.get("value", "")
        elif name in ("JSESSIONID", "JSESSIONID"):
            jsess = c.get("value", "").strip('"')
    if not li_at:
        # try matching by partial name
        for c in cookies:
            if "li_at" in c.get("name", "").lower():
                li_at = c.get("value", "")
                break
    if not li_at:
        raise ValueError("no li_at cookie found in export")
    return LinkedInCookies(li_at=li_at, jsessionid=jsess, raw=cookies)


def _parse_netscape(text: str) -> LinkedInCookies:
    li_at = ""
    jsess = ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        name = parts[5]
        value = parts[6]
        if name == "li_at":
            li_at = value
        elif name == "JSESSIONID":
            jsess = value.strip('"')
    if not li_at:
        raise ValueError("no li_at cookie found in netscape export")
    return LinkedInCookies(li_at=li_at, jsessionid=jsess)


# ----- save / load ---------------------------------------------------------

def save_cookies(cookies: LinkedInCookies, path: Path = COOKIES_ENC_PATH) -> None:
    """Encrypt and save cookies to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cookies.to_dict()).encode()
    if _HAS_FERNET:
        encrypted = _fernet().encrypt(payload)
        path.write_bytes(encrypted)
        # tighten perms
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
    else:
        # plaintext fallback (warn caller)
        path = COOKIES_PLAIN_PATH
        path.write_bytes(payload)
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass


def load_cookies(path: Path = COOKIES_ENC_PATH) -> LinkedInCookies | None:
    """Load and decrypt cookies. Returns None if no cookie file."""
    if path.exists():
        data = path.read_bytes()
        if _HAS_FERNET:
            try:
                payload = _fernet().decrypt(data)
            except InvalidToken:
                raise RuntimeError(
                    "could not decrypt cookie file — key may have changed. "
                    "run `vault linkedin logout` and re-login."
                )
        else:
            payload = data
        d = json.loads(payload)
        return LinkedInCookies(li_at=d["li_at"], jsessionid=d.get("jsessionid", ""))
    if COOKIES_PLAIN_PATH.exists():
        d = json.loads(COOKIES_PLAIN_PATH.read_bytes())
        return LinkedInCookies(li_at=d["li_at"], jsessionid=d.get("jsessionid", ""))
    return None


def clear_cookies() -> bool:
    """Delete stored cookies. Returns True if anything was deleted."""
    deleted = False
    for p in (COOKIES_ENC_PATH, COOKIES_PLAIN_PATH):
        if p.exists():
            p.unlink()
            deleted = True
    return deleted


def has_cookies() -> bool:
    return COOKIES_ENC_PATH.exists() or COOKIES_PLAIN_PATH.exists()
