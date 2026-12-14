"""Authenticate a workbench identity and keep its credential in process memory."""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import httpx


logger = logging.getLogger(__name__)


WORKBENCH_ORIGIN = "https://ileak.sz-water.com.cn"
WORKBENCH_REFERER = WORKBENCH_ORIGIN + "/szleakage-workspace/"
WORKBENCH_REDIRECT_URI = WORKBENCH_REFERER
WORKBENCH_TEMPLATE = "883759097477976064"
SECONDARY_WORKBENCH_REFERER = WORKBENCH_ORIGIN + "/workspace/"
SECONDARY_WORKBENCH_REDIRECT_URI = SECONDARY_WORKBENCH_REFERER
LOGIN_CONFIG_PATH = "/pbc/usercenter/auth/public/dict"
CAPTCHA_PATH = "/pbc/usercenter/auth/public/static/verify-code.gif"
PASSWORD_LOGIN_PATH = "/pbc/usercenter/auth/public/login"
AUTHORIZE_URL_PATH = "/cc-control/api/public/usercenter-authorize-url"
OAUTH_AUTHORIZE_PATH = "/pbc/usercenter/auth/user/oauth/authorize"
AUTH_CODE_LOGIN_PATH = "/cc-control/api/public/login"
AUTH_COOKIE = "evaluator_workbench"
SECONDARY_AUTH_COOKIE = "evaluator_workbench_b"
CHALLENGE_TTL = 300
AUTH_TTL = 8 * 3600
PERSISTENCE_FILE = "workbench_login.json"
SAVED_CREDENTIALS_FILE = "workbench_saved_accounts.json"
CAPTCHA_MAX_BYTES = 256_000


@dataclass(frozen=True)
class PlatformSlotConfig:
    slot: str
    label: str
    origin: str
    referer: str
    redirect_uri: str
    default_template_id: str
    supports_template_selection: bool
    cookie_name: str


PLATFORM_SLOTS: dict[str, PlatformSlotConfig] = {
    "primary": PlatformSlotConfig(
        slot="primary",
        label="智能体 A（漏损工作台）",
        origin=WORKBENCH_ORIGIN,
        referer=WORKBENCH_REFERER,
        redirect_uri=WORKBENCH_REDIRECT_URI,
        default_template_id=WORKBENCH_TEMPLATE,
        supports_template_selection=False,
        cookie_name=AUTH_COOKIE,
    ),
    "secondary": PlatformSlotConfig(
        slot="secondary",
        label="智能体 B（通用工作空间）",
        origin=WORKBENCH_ORIGIN,
        referer=SECONDARY_WORKBENCH_REFERER,
        redirect_uri=SECONDARY_WORKBENCH_REDIRECT_URI,
        default_template_id="",
        supports_template_selection=True,
        cookie_name=SECONDARY_AUTH_COOKIE,
    ),
}


def normalize_slot(slot: str | None) -> str:
    if slot is None:
        return "primary"
    if isinstance(slot, str):
        normalized = slot.strip().lower()
        if normalized in ("", "primary", "a"):
            return "primary"
        if normalized in ("secondary", "b"):
            return "secondary"
    raise ValueError(f"unknown platform slot: {slot}")


def slot_config(slot: str | None) -> PlatformSlotConfig:
    return PLATFORM_SLOTS[normalize_slot(slot)]


class SavedCredentialStore:
    """Persist per-slot workbench account credentials and template preferences locally."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._slots: dict[str, dict] = {}
        self._load()

    def __repr__(self) -> str:
        with self._lock:
            slot_names = sorted(self._slots)
        return f"SavedCredentialStore(path={self.path!r}, slots={slot_names!r})"

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        raw_slots = payload.get("slots") if isinstance(payload, dict) else None
        if not isinstance(raw_slots, dict):
            return
        loaded: dict[str, dict] = {}
        for raw_slot, entry in raw_slots.items():
            try:
                slot_key = normalize_slot(raw_slot)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            account = entry.get("account")
            password = entry.get("password")
            template_id = entry.get("selected_template_id")
            template_name = entry.get("selected_template_name")
            updated_at = entry.get("updated_at")
            loaded[slot_key] = {
                "account": account.strip() if isinstance(account, str) else "",
                "password": password if isinstance(password, str) else "",
                "selected_template_id": template_id.strip() if isinstance(template_id, str) else "",
                "selected_template_name": template_name.strip() if isinstance(template_name, str) else "",
                "updated_at": float(updated_at) if isinstance(updated_at, (int, float)) else 0.0,
            }
        with self._lock:
            self._slots = loaded

    def _persist_locked(self) -> None:
        if self.path is None:
            return
        payload = {"version": 1, "slots": dict(self._slots)}
        temporary = self.path.with_name(f".{self.path.name}.{secrets.token_hex(8)}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError as exc:
            logger.warning("failed to persist saved workbench credentials: %s", type(exc).__name__)
            try:
                temporary.unlink()
            except OSError:
                pass

    def save_credentials(self, slot: str, account: str, password: str) -> None:
        slot_key = normalize_slot(slot)
        clean_account = account.strip() if isinstance(account, str) else ""
        if not clean_account or not isinstance(password, str) or not password:
            return
        with self._lock:
            existing = self._slots.get(slot_key, {})
            self._slots[slot_key] = {
                "account": clean_account,
                "password": password,
                "selected_template_id": str(existing.get("selected_template_id") or ""),
                "selected_template_name": str(existing.get("selected_template_name") or ""),
                "updated_at": time.time(),
            }
            self._persist_locked()

    def get_password(self, slot: str, account: str) -> str:
        slot_key = normalize_slot(slot)
        clean_account = account.strip() if isinstance(account, str) else ""
        if not clean_account:
            return ""
        with self._lock:
            entry = self._slots.get(slot_key)
            if not entry:
                return ""
            if entry.get("account") == clean_account and isinstance(entry.get("password"), str):
                return entry["password"]
            return ""

    def public_info(self, slot: str) -> dict:
        slot_key = normalize_slot(slot)
        with self._lock:
            entry = dict(self._slots.get(slot_key) or {})
        account = str(entry.get("account") or "")
        has_saved_password = bool(account and entry.get("password"))
        return {
            "account": account,
            "has_saved_password": has_saved_password,
            "selected_template_id": str(entry.get("selected_template_id") or ""),
            "selected_template_name": str(entry.get("selected_template_name") or ""),
        }

    def save_selected_template(self, slot: str, template_id: str, template_name: str = "") -> None:
        slot_key = normalize_slot(slot)
        clean_id = template_id.strip() if isinstance(template_id, str) else ""
        clean_name = template_name.strip() if isinstance(template_name, str) else ""
        with self._lock:
            existing = self._slots.get(slot_key, {})
            self._slots[slot_key] = {
                "account": str(existing.get("account") or ""),
                "password": str(existing.get("password") or ""),
                "selected_template_id": clean_id,
                "selected_template_name": clean_name,
                "updated_at": time.time(),
            }
            self._persist_locked()

    def clear_credentials(self, slot: str) -> None:
        slot_key = normalize_slot(slot)
        with self._lock:
            existing = self._slots.get(slot_key)
            if not existing:
                return
            self._slots[slot_key] = {
                "account": "",
                "password": "",
                "selected_template_id": str(existing.get("selected_template_id") or ""),
                "selected_template_name": str(existing.get("selected_template_name") or ""),
                "updated_at": time.time(),
            }
            self._persist_locked()

# 平台登录页在前端脚本中保留的默认公钥。公开配置未返回 modulus 时使用同一把公钥。
DEFAULT_PUBLIC_MODULUS = (
    "8d3b2eb4962399fb2252c9dc2304a37278a40de0422ffc6ee873f82b8e6e7a52"
    "a4b1e3221909104ab562775cd314a86ec73511600e1c8d7ca9c974d6e70377f56"
    "0f77c5314cb85e5a18ee2602f0db12b06fd97bb9dbb439eb9cb9849e75ecc2175"
    "8af4cb8457810e96e5ab542105bb3ab3b18236ba19111b4bd7cad5c4530c08fd9"
    "dc6af92354caa5c1c9df17421b10232a7de356f81a7a87e54c1c99922ee58c692"
    "708c31209f6644d798f10f85d7ef160c5f745a4335473fb0fae5e8de735bc6889"
    "d4b32237fc0379879e8b6211f77786871f369de312ef9853c600047af96839df0"
    "d3bf960ac7c547ca498acca68e62eabf9d053803bdc200b76bbead9eeb"
)
DEFAULT_PUBLIC_EXPONENT = "10001"


class WorkbenchAuthError(Exception):
    def __init__(self, message, *, code="platform_auth_unavailable", status=502):
        super().__init__(message)
        self.code = code
        self.status = status


def _identifier(value):
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return value.strip() if isinstance(value, str) and len(value) <= 256 else ""


def _credential(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 4096
            or any(not 33 <= ord(char) <= 126 or char == ";" for char in value)):
        return ""
    return value


def _finite_timestamp(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)) and float(value) > 0)


def _organization_id(data):
    orgs = data.get("orgAuths")
    first_org = orgs[0] if isinstance(orgs, list) and orgs and isinstance(orgs[0], dict) else {}
    organization = first_org.get("organization")
    return (
        (_identifier(organization.get("id")) if isinstance(organization, dict) else "")
        or _identifier(first_org.get("orgId"))
        or _identifier(first_org.get("organizationId"))
        or _identifier(data.get("orgId"))
        or _identifier(data.get("organizationId"))
        or _identifier(data.get("defaultOrgId"))
    )


def _query_parameters(url, expected_origin=WORKBENCH_ORIGIN):
    if not isinstance(url, str) or not 0 < len(url) <= 8192:
        raise WorkbenchAuthError("业务平台返回的授权地址无效")
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin != expected_origin:
        raise WorkbenchAuthError("业务平台返回了非预期的授权地址")
    query = parts.query
    if not query and "?" in parts.fragment:
        query = parts.fragment.split("?", 1)[1]
    return dict(parse_qsl(query, keep_blank_values=False))


@dataclass(frozen=True)
class _AuthenticatedAccount:
    user_id: str
    account_name: str
    credential: str = field(repr=False)

    @classmethod
    def from_response(cls, data):
        credential = _credential(data.get("xSessionId"))
        user_id = _identifier(data.get("id")) or _identifier(data.get("userId"))
        account_name = next(
            (
                _identifier(data[key])
                for key in ("userName", "username", "name", "realName", "personName", "mobile")
                if _identifier(data.get(key))
            ),
            "",
        )
        if (not user_id or not credential
                or any(credential in value for value in (user_id, account_name))):
            raise WorkbenchAuthError("业务平台登录响应缺少可用的账号身份")
        return cls(user_id, account_name, credential)

    def with_organization(self, org_id):
        if not org_id or self.credential in org_id:
            raise WorkbenchAuthError("业务平台未返回可用的当前组织")
        return WorkbenchIdentity(self.user_id, org_id, self.account_name, self.credential)


@dataclass(frozen=True)
class WorkbenchIdentity:
    user_id: str
    org_id: str
    account_name: str
    credential: str = field(repr=False)

    @classmethod
    def from_response(cls, data):
        account = _AuthenticatedAccount.from_response(data)
        org_id = _organization_id(data)
        if not org_id:
            raise WorkbenchAuthError("业务平台未返回可用的当前账号和组织")
        return account.with_organization(org_id)


class WorkbenchAuthorization:
    def __init__(
        self,
        *,
        trust_env=False,
        transport=None,
        sessions_path=None,
        ttl_seconds=AUTH_TTL,
        slot="primary",
        origin=None,
        referer=None,
        redirect_uri=None,
        credential_store=None,
    ):
        config = slot_config(slot)
        self.slot = config.slot
        self.origin = origin or config.origin
        self.referer = referer or config.referer
        self.redirect_uri = redirect_uri or config.redirect_uri
        self.credential_store = credential_store
        self._challenges: dict[str, tuple[float, str]] = {}
        self._sessions: dict[str, tuple[float, WorkbenchIdentity]] = {}
        self._lock = threading.Lock()
        self._persist_lock = threading.Lock()
        self.trust_env = trust_env
        self.transport = transport
        self.ttl_seconds = int(ttl_seconds)
        self.sessions_path = Path(sessions_path) if sessions_path else None
        self._load_persisted()

    def saved_account_info(self) -> dict:
        if self.credential_store is None:
            return {
                "account": "",
                "has_saved_password": False,
                "selected_template_id": "",
                "selected_template_name": "",
            }
        return self.credential_store.public_info(self.slot)

    def save_selected_template(self, template_id: str, template_name: str = "") -> None:
        if self.credential_store is not None:
            self.credential_store.save_selected_template(self.slot, template_id, template_name)

    def clear_saved_credentials(self) -> None:
        if self.credential_store is not None:
            self.credential_store.clear_credentials(self.slot)

    def _client(self):
        return httpx.Client(timeout=8, follow_redirects=False, trust_env=self.trust_env, transport=self.transport)

    @staticmethod
    def _success_data(payload):
        data = payload.get("data", payload) if isinstance(payload, dict) else None
        if (not isinstance(data, dict) or not isinstance(payload, dict)
                or payload.get("respCode") not in (None, "SUCCESS")
                or payload.get("success") is False):
            raise ValueError("authorization rejected")
        return data

    def _get_json(self, path, params):
        try:
            with self._client() as client:
                response = client.get(
                    self.origin + path,
                    params=params,
                    headers={"Accept": "application/json, text/plain, */*", "Content-Type": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
            return payload
        except (httpx.HTTPError, ValueError, AttributeError):
            raise WorkbenchAuthError("暂时无法连接业务平台登录服务") from None

    def _remember_identity(self, identity):
        key = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._sessions = {token: entry for token, entry in self._sessions.items() if entry[0] > now}
            self._sessions[key] = (now + self.ttl_seconds, identity)
        self._persist()
        return key

    def _load_persisted(self):
        """Restore sessions written by an earlier process,扣除离线流逝的墙钟时间。"""
        if self.sessions_path is None:
            return
        try:
            payload = json.loads(self.sessions_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        entries = payload.get("sessions") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return
        now_wall = time.time()
        saved_at = payload.get("saved_at") if isinstance(payload, dict) else None
        if not _finite_timestamp(saved_at):
            # 兼容没有 saved_at 的旧文件：改用可信文件时间保守折算。
            try:
                saved_at = self.sessions_path.stat().st_mtime
            except OSError:
                return
        if not _finite_timestamp(saved_at) or saved_at > now_wall + 300:
            # 时间戳非法或明显来自未来（时钟回拨）时不恢复，要求重新登录。
            return
        elapsed = max(0.0, now_wall - float(saved_at))
        now = time.monotonic()
        restored = {}
        for item in entries:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            remaining = item.get("expires_in")
            data = item.get("identity")
            if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key)
                    or not _finite_timestamp(remaining)
                    or not 0 < float(remaining) <= self.ttl_seconds
                    or not isinstance(data, dict)):
                continue
            user_id = _identifier(data.get("user_id"))
            org_id = _identifier(data.get("org_id"))
            account_name = _identifier(data.get("account_name"))
            credential = _credential(data.get("credential"))
            if (not user_id or not org_id or not credential
                    or any(credential in value for value in (user_id, org_id, account_name))):
                continue
            remaining_after_offline = float(remaining) - elapsed
            if remaining_after_offline <= 0:
                continue
            restored[key] = (
                now + remaining_after_offline,
                WorkbenchIdentity(user_id, org_id, account_name, credential),
            )
        with self._lock:
            self._sessions.update(restored)

    def _persist(self):
        if self.sessions_path is None:
            return
        with self._persist_lock:
            now = time.monotonic()
            with self._lock:
                entries = [
                    {
                        "key": key,
                        "expires_in": round(expiry - now, 3),
                        "identity": {
                            "user_id": identity.user_id,
                            "org_id": identity.org_id,
                            "account_name": identity.account_name,
                            "credential": identity.credential,
                        },
                    }
                    for key, (expiry, identity) in self._sessions.items()
                    if expiry > now
                ]
            payload = {"version": 1, "saved_at": time.time(), "sessions": entries}
            temporary = self.sessions_path.with_name(f".{self.sessions_path.name}.{secrets.token_hex(8)}.tmp")
            try:
                self.sessions_path.parent.mkdir(parents=True, exist_ok=True)
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.sessions_path)
            except OSError as exc:
                logger.warning("failed to persist workbench login sessions: %s", type(exc).__name__)
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def restore(self):
        """Return the newest still-valid session so a lost browser cookie can resume."""
        if self.sessions_path is None:
            return None
        now = time.monotonic()
        with self._lock:
            self._sessions = {token: entry for token, entry in self._sessions.items() if entry[0] > now}
            if not self._sessions:
                return None
            key = max(self._sessions, key=lambda token: self._sessions[token][0])
            return key, self._sessions[key][1]

    def remaining_ttl(self, key):
        with self._lock:
            entry = self._sessions.get(key)
        if not entry:
            return 0
        return max(1, math.ceil(entry[0] - time.monotonic()))

    def begin_password_login(self):
        challenge_id = secrets.token_urlsafe(32)
        verification_id = secrets.token_hex(3)
        now = time.monotonic()
        try:
            with self._client() as client:
                response = client.get(
                    self.origin + CAPTCHA_PATH,
                    params={"t": int(time.time() * 1000), "vid": verification_id},
                    headers={
                        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                        "Referer": self.origin + "/pbc/usercenter/auth/web/",
                    },
                )
                response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            content = response.content
            image_types = {
                b"GIF8": "image/gif",
                b"\x89PNG\r\n\x1a\n": "image/png",
                b"\xff\xd8\xff": "image/jpeg",
                b"RIFF": "image/webp",
            }
            image_type = next((kind for signature, kind in image_types.items() if content.startswith(signature)), "")
            if (not content_type.startswith("image/") or not 8 <= len(content) <= CAPTCHA_MAX_BYTES
                    or not image_type):
                raise ValueError("invalid captcha response")
        except (httpx.HTTPError, ValueError):
            raise WorkbenchAuthError("暂时无法取得业务平台验证码") from None
        with self._lock:
            self._challenges = {
                key: entry for key, entry in self._challenges.items() if entry[0] > now
            }
            self._challenges[challenge_id] = (now + CHALLENGE_TTL, verification_id)
        image = f"data:{image_type};base64," + base64.b64encode(content).decode("ascii")
        return challenge_id, image

    def _consume_challenge(self, challenge_id):
        if not isinstance(challenge_id, str) or not 16 <= len(challenge_id) <= 128:
            raise WorkbenchAuthError("验证码已失效，请刷新后重试", code="platform_login_expired", status=401)
        with self._lock:
            entry = self._challenges.pop(challenge_id, None)
        if not entry or entry[0] <= time.monotonic():
            raise WorkbenchAuthError("验证码已失效，请刷新后重试", code="platform_login_expired", status=401)
        return entry[1]

    def _login_public_key(self):
        payload = self._get_json(LOGIN_CONFIG_PATH, {"group": "login_config"})
        try:
            data = self._success_data(payload)
            entries = data["list"]["login_config"]
            config = {
                item["dictKey"]: str(item.get("dictValue") or "")
                for item in entries
                if isinstance(item, dict) and isinstance(item.get("dictKey"), str)
            }
        except (KeyError, TypeError, ValueError):
            raise WorkbenchAuthError("业务平台返回的登录配置无效") from None
        modulus = config.get("modulus") or DEFAULT_PUBLIC_MODULUS
        exponent = config.get("exponen") or DEFAULT_PUBLIC_EXPONENT
        if (not re.fullmatch(r"[0-9a-fA-F]{128,4096}", modulus)
                or not re.fullmatch(r"[0-9a-fA-F]{1,16}", exponent)):
            raise WorkbenchAuthError("业务平台返回的登录公钥无效")
        return modulus, exponent

    def _post_identity_json(self, client, path, headers, body):
        try:
            response = client.post(self.origin + path, headers=headers, json=body)
            payload = response.json()
            if not response.is_success:
                raise ValueError("authorization request failed")
            return self._success_data(payload)
        except (httpx.HTTPError, ValueError, AttributeError):
            raise WorkbenchAuthError("无法完成业务平台工作台授权") from None

    def _resolve_organization(self, client, account):
        try:
            headers = {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "x-session-id": account.credential,
                "Origin": self.origin,
                "Referer": self.referer,
            }
            authorize_data = self._post_identity_json(
                client,
                AUTHORIZE_URL_PATH,
                headers,
                {"redirectUri": self.redirect_uri},
            )
            authorize_url = authorize_data.get("authorizeUrl")
            params = _query_parameters(authorize_url, expected_origin=self.origin)
            client_id = params.get("clientId") or params.get("client_id")
            response_type = params.get("responseType") or params.get("response_type")
            redirect_uri = params.get("redirectUri") or params.get("redirect_uri")
            if not client_id or not response_type or not redirect_uri:
                raise WorkbenchAuthError("业务平台授权参数不完整")

            oauth_body = {
                "userOauthApproval": True,
                "state": params.get("state"),
                "clientId": client_id,
                "responseType": response_type,
                "scope": params.get("scope"),
                "redirectUri": redirect_uri,
            }
            oauth_data = self._post_identity_json(
                client,
                OAUTH_AUTHORIZE_PATH,
                headers,
                {key: value for key, value in oauth_body.items() if value is not None},
            )
            callback_url = oauth_data if isinstance(oauth_data, str) else next(
                (
                    oauth_data.get(key)
                    for key in ("redirectUri", "redirect_uri", "url")
                    if isinstance(oauth_data, dict) and isinstance(oauth_data.get(key), str)
                ),
                "",
            )
            auth_code = _query_parameters(callback_url, expected_origin=self.origin).get("code")
            if not auth_code:
                raise WorkbenchAuthError("业务平台授权响应缺少授权码")

            exchanged = self._post_identity_json(
                client,
                AUTH_CODE_LOGIN_PATH,
                headers,
                {"authCode": auth_code, "redirectUri": redirect_uri},
            )
            identity = WorkbenchIdentity.from_response(exchanged)
            if identity.user_id != account.user_id:
                raise WorkbenchAuthError("业务平台授权账号与登录账号不一致")
            return identity
        except (AttributeError, KeyError, TypeError, WorkbenchAuthError):
            raise WorkbenchAuthError(
                "账号登录成功，但无法取得当前工作台组织；请确认该账号已开通水务数字员工工作台",
                code="platform_org_unavailable",
                status=502,
            ) from None

    def password_login(
        self,
        challenge_id,
        account,
        password,
        verification_code,
        *,
        use_saved_password=False,
        remember_credentials=True,
    ):
        verification_id = self._consume_challenge(challenge_id)
        if password is None and use_saved_password:
            password = ""
        if (not isinstance(account, str) or not isinstance(password, str)
                or not isinstance(verification_code, str)):
            raise WorkbenchAuthError("请输入有效的账号、密码和验证码", code="platform_login_invalid", status=400)
        clean_account = account.strip()
        clean_code = verification_code.strip()
        effective_password = password
        if effective_password == "" and self.credential_store is not None and clean_account:
            effective_password = self.credential_store.get_password(self.slot, clean_account)
        if (not 0 < len(clean_account) <= 128
                or not 0 < len(effective_password) <= 512
                or not 0 < len(clean_code) <= 12
                or any(ord(char) < 32 for char in account + effective_password + verification_code)):
            raise WorkbenchAuthError("请输入有效的账号、密码和验证码", code="platform_login_invalid", status=400)
        modulus, exponent = self._login_public_key()
        encrypted_password = rsa_pkcs1_encrypt(effective_password, modulus, exponent)
        body = {
            "mode": "PASSWORD",
            "passwordLoginParam": {
                "mobile": clean_account,
                "userPassword": encrypted_password,
                "vid": verification_id,
                "vcode": clean_code,
            },
        }
        with self._client() as client:
            try:
                response = client.post(self.origin + PASSWORD_LOGIN_PATH, json=body)
                payload = response.json()
            except (httpx.HTTPError, ValueError):
                raise WorkbenchAuthError("业务平台登录服务暂时不可用") from None
            try:
                auth_data = self._success_data(payload)
            except ValueError:
                raise WorkbenchAuthError(
                    "账号、密码或验证码不正确，请刷新验证码后重试",
                    code="platform_login_failed",
                    status=401,
                ) from None
            try:
                authenticated = _AuthenticatedAccount.from_response(auth_data)
            except WorkbenchAuthError:
                raise WorkbenchAuthError(
                    "业务平台登录成功，但未返回有效的账号身份",
                    code="platform_login_response_invalid",
                    status=502,
                ) from None
            if _organization_id(auth_data):
                identity = authenticated.with_organization(_organization_id(auth_data))
            else:
                identity = self._resolve_organization(client, authenticated)
        if remember_credentials and self.credential_store is not None:
            self.credential_store.save_credentials(self.slot, clean_account, effective_password)
        return self._remember_identity(identity)

    def logout(self, key):
        self.discard(key)

    def identity(self, key):
        if not key:
            return None
        with self._lock:
            entry = self._sessions.get(key)
            if entry and entry[0] > time.monotonic():
                return entry[1]
            removed = self._sessions.pop(key, None)
        if removed:
            self._persist()
        return None

    def discard(self, key):
        with self._lock:
            removed = self._sessions.pop(key, None)
        if removed:
            self._persist()


def rsa_pkcs1_encrypt(value, modulus_hex, exponent_hex):
    """Match the login page's PKCS#1 v1.5 RSA encryption without storing the password."""
    message = value.encode("utf-8")
    modulus = int(modulus_hex, 16)
    exponent = int(exponent_hex, 16)
    block_size = (modulus.bit_length() + 7) // 8
    if not message or len(message) > block_size - 11:
        raise WorkbenchAuthError("密码长度超出业务平台登录限制", code="platform_login_invalid", status=400)
    padding = bytearray()
    while len(padding) < block_size - len(message) - 3:
        candidate = secrets.randbelow(255) + 1
        padding.append(candidate)
    encoded = b"\x00\x02" + bytes(padding) + b"\x00" + message
    encrypted = pow(int.from_bytes(encoded, "big"), exponent, modulus)
    return base64.b64encode(encrypted.to_bytes(block_size, "big")).decode("ascii")
