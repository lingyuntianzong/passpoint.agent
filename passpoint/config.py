"""Vendor-neutral configuration with encrypted credential storage (Windows DPAPI / Linux Fernet)."""

from __future__ import annotations

import base64
import ctypes as c
import hashlib
import sys
if sys.platform == "win32":
    from ctypes import wintypes as w
else:
    w = None  # type: ignore[assignment]
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

import httpx


REPO_ROOT = Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    custom = os.environ.get("PASSPOINT_DATA_DIR", "").strip()
    if custom:
        return Path(custom).expanduser()
    return REPO_ROOT / ".astrometric"


def get_db_path() -> Path:
    custom = os.environ.get("PASSPOINT_DB_PATH", "").strip()
    if custom:
        return Path(custom).expanduser()
    return get_data_dir() / "passpoint_autonomous.sqlite3"


DATA_DIR = get_data_dir()
DB_PATH = get_db_path()
LOCAL_CLIXML_KEY_PATH = REPO_ROOT / "local" / "deepseek-key.clixml"

DEFAULT_BASE_URL = ""
DEFAULT_MODEL = ""
DEFAULT_TIMEOUT = 90.0


if sys.platform == "win32":
    class _DataBlob(c.Structure):
        _fields_ = [("size", w.DWORD), ("data", c.POINTER(c.c_ubyte))]


def _dpapi_transform(data: bytes, *, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI 仅支持 Windows 系统；Linux/云端部署请通过环境变量 PASSPOINT_API_KEY / PASSPOINT_BASE_URL / PASSPOINT_MODEL 注入配置")
    crypt32 = c.WinDLL("crypt32", use_last_error=True)
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [
        c.POINTER(_DataBlob), c.c_void_p, c.c_void_p, c.c_void_p,
        c.c_void_p, w.DWORD, c.POINTER(_DataBlob),
    ]
    fn.restype = w.BOOL
    local_free = c.WinDLL("kernel32").LocalFree
    local_free.argtypes = [c.c_void_p]
    local_free.restype = c.c_void_p

    buf = (c.c_ubyte * len(data)).from_buffer_copy(data)
    incoming = _DataBlob(len(buf), buf)
    outgoing = _DataBlob()
    if not fn(c.byref(incoming), None, None, None, None, 1, c.byref(outgoing)):
        raise RuntimeError("Windows DPAPI credential operation failed")
    try:
        return c.string_at(outgoing.data, outgoing.size)
    finally:
        local_free(outgoing.data)


def _atomic_write_bytes(path: Path, data: bytes, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        tmp_path = Path(tmp.name)
    try:
        if private and sys.platform != "win32":
            os.chmod(tmp_path, 0o600)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _load_or_create_fernet_key(data_dir: Path, *, create: bool) -> bytes | None:
    env_secret = os.environ.get("PASSPOINT_ENCRYPTION_KEY", "").strip()
    if env_secret:
        return base64.urlsafe_b64encode(hashlib.sha256(env_secret.encode("utf-8")).digest())
    keyfile = data_dir / ".keyfile"
    if keyfile.is_file():
        raw = keyfile.read_bytes().strip()
        return raw if raw else None
    if not create:
        return None
    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    _atomic_write_bytes(keyfile, key, private=True)
    return key


def _fernet_transform(data: bytes, data_dir: Path, *, protect: bool) -> bytes:
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise RuntimeError(
            "Linux/云端加密存储缺少 cryptography 依赖；请安装 cryptography 或通过环境变量 PASSPOINT_API_KEY 注入"
        ) from exc
    key = _load_or_create_fernet_key(data_dir, create=protect)
    if not key:
        raise RuntimeError("Missing local encryption keyfile")
    fernet = Fernet(key)
    return fernet.encrypt(data) if protect else fernet.decrypt(data)


def _read_clixml_key(path: Path) -> str | None:
    if not path.is_file():
        return None
    escaped = str(path).replace("'", "''")
    ps_cmd = (
        f"$s = Import-Clixml -LiteralPath '{escaped}'; "
        "$b = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($s); "
        "$p = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($b); "
        "[System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b); "
        "Write-Output $p"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=10, check=True,
        )
        key = proc.stdout.strip()
        return key if key else None
    except Exception:
        return None


@dataclass
class RuntimeConfig:
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    timeout_seconds: float = DEFAULT_TIMEOUT
    key_source: str = "none"
    verified: bool = False
    encrypted_path: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)

    @property
    def chat_completions_url(self) -> str:
        clean = self.base_url.strip().rstrip("/")
        return clean if clean.endswith("/chat/completions") else f"{clean}/chat/completions"

    def public_summary(self) -> dict[str, Any]:
        masked = ""
        if self.api_key:
            masked = f"{self.api_key[:4]}...{self.api_key[-4:]}" if len(self.api_key) > 10 else "***"
        backend = "windows_dpapi" if sys.platform == "win32" else "local_fernet"
        if self.key_source == "env":
            storage_label = "环境变量注入"
        elif self.key_source in ("windows_dpapi", "local_dpapi_clixml"):
            storage_label = "Windows DPAPI 本地加密"
        elif self.key_source == "local_fernet":
            storage_label = "Fernet 加密存储"
        else:
            storage_label = "Windows DPAPI 本地加密" if sys.platform == "win32" else "Fernet 加密存储"
        return {
            "configured": self.configured,
            "verified": self.verified,
            "base_url": self.base_url,
            "model": self.model,
            "key_source": self.key_source,
            "key_masked": masked,
            "encrypted_path": self.encrypted_path,
            "storage_backend": backend,
            "storage_label": storage_label,
        }


class ConfigManager:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or get_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.data_dir / "model_settings.json"
        self.dpapi_key_path = self.data_dir / "model.dpapi"
        self.legacy_dpapi_path = self.data_dir / "deepseek.dpapi"
        self.fernet_key_path = self.data_dir / "model.enc"
        self._cached_clixml_key: str | None = None
        self._clixml_checked = False

    def _read_saved_settings(self) -> dict[str, Any]:
        if not self.settings_path.is_file():
            return {}
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _read_dpapi_file(self, path: Path) -> str | None:
        if sys.platform != "win32" or not path.is_file():
            return None
        try:
            return _dpapi_transform(path.read_bytes(), protect=False).decode("utf-8").strip()
        except Exception:
            return None

    def _read_fernet_file(self, path: Path) -> str | None:
        if not path.is_file():
            return None
        try:
            return _fernet_transform(path.read_bytes(), self.data_dir, protect=False).decode("utf-8").strip()
        except Exception:
            return None

    def load(self) -> RuntimeConfig:
        saved = self._read_saved_settings()
        base_url = (
            os.environ.get("PASSPOINT_BASE_URL")
            or os.environ.get("ASTROMETRIC_MODEL_BASE_URL")
            or saved.get("base_url")
            or ""
        ).strip().rstrip("/")
        model = (
            os.environ.get("PASSPOINT_MODEL")
            or os.environ.get("ASTROMETRIC_MODEL_NAME")
            or saved.get("model")
            or ""
        ).strip()
        verified = bool(saved.get("verified", False))

        api_key = ""
        source = "none"
        env_key = (
            os.environ.get("PASSPOINT_API_KEY")
            or os.environ.get("DEEPSEEK_API_KEY")
            or os.environ.get("ASTROMETRIC_MODEL_API_KEY")
            or ""
        ).strip()
        if env_key:
            api_key, source = env_key, "env"
        elif sys.platform == "win32":
            key = self._read_dpapi_file(self.dpapi_key_path) or self._read_dpapi_file(self.legacy_dpapi_path)
            if key:
                api_key, source = key, "windows_dpapi"
            else:
                if not self._clixml_checked:
                    self._cached_clixml_key = _read_clixml_key(LOCAL_CLIXML_KEY_PATH)
                    self._clixml_checked = True
                if self._cached_clixml_key:
                    api_key, source = self._cached_clixml_key, "local_dpapi_clixml"
        else:
            key = self._read_fernet_file(self.fernet_key_path)
            if key:
                api_key, source = key, "local_fernet"

        # If legacy clixml exists without saved base_url/model, pre-fill sensible defaults for convenience only
        if not base_url and source == "local_dpapi_clixml":
            base_url = "https://api.deepseek.com"
        if not model and source == "local_dpapi_clixml":
            model = "deepseek-chat"

        encrypted_path = str(self.dpapi_key_path if sys.platform == "win32" else self.fernet_key_path)
        return RuntimeConfig(
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout_seconds=DEFAULT_TIMEOUT,
            key_source=source,
            verified=verified,
            encrypted_path=encrypted_path,
        )

    def save(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        verified: bool | None = None,
    ) -> RuntimeConfig:
        saved = self._read_saved_settings()
        if base_url is not None and base_url.strip():
            saved["base_url"] = base_url.strip().rstrip("/")
        if model is not None and model.strip():
            saved["model"] = model.strip()
        if verified is not None:
            saved["verified"] = bool(verified)
        _atomic_write_bytes(
            self.settings_path,
            json.dumps(saved, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        if api_key is not None and api_key.strip():
            raw_bytes = api_key.strip().encode("utf-8")
            if sys.platform == "win32":
                protected = _dpapi_transform(raw_bytes, protect=True)
                _atomic_write_bytes(self.dpapi_key_path, protected)
            else:
                protected = _fernet_transform(raw_bytes, self.data_dir, protect=True)
                _atomic_write_bytes(self.fernet_key_path, protected, private=True)
        return self.load()

    async def test_and_save(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Perform a real live connection handshake before encrypting and saving credentials."""
        clean_url = (base_url or "").strip().rstrip("/")
        clean_model = (model or "").strip()
        current = self.load()
        candidate_key = (api_key or "").strip() or current.api_key

        if not clean_url or not (clean_url.startswith("https://") or clean_url.startswith("http://")):
            return {"ok": False, "error": "请输入有效的接口 Base URL（以 https:// 或 http:// 开头）"}
        if not clean_model:
            return {"ok": False, "error": "请输入要调用的模型名称（例如 deepseek-chat、gpt-4o-mini 等）"}
        if not candidate_key:
            return {"ok": False, "error": "请输入 API 密钥（Key）"}

        # Normalize endpoint: append /chat/completions if not already provided
        endpoint = clean_url if clean_url.endswith("/chat/completions") else f"{clean_url}/chat/completions"
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=18.0, follow_redirects=True) as client:
                resp = await client.post(
                    endpoint,
                    headers={
                        "Authorization": f"Bearer {candidate_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": clean_model,
                        "messages": [{"role": "user", "content": "Reply OK"}],
                        "max_tokens": 8,
                        "temperature": 0,
                    },
                )
        except httpx.TimeoutException:
            return {"ok": False, "error": "连接超时（18秒），请检查接口地址或网络连接"}
        except Exception as exc:
            return {"ok": False, "error": f"无法连接到该接口地址：{type(exc).__name__} ({exc})"}

        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code == 401:
            return {"ok": False, "error": "接口返回 HTTP 401：API Key 无效或认证失败，请核对密钥"}
        if resp.status_code == 402:
            return {"ok": False, "error": "接口返回 HTTP 402：账户余额不足或套餐已用尽"}
        if resp.status_code == 403:
            return {"ok": False, "error": "接口返回 HTTP 403：无权访问该模型或接口"}
        if resp.status_code == 404:
            return {"ok": False, "error": f"接口返回 HTTP 404：路径或模型「{clean_model}」不存在，请检查 Base URL（是否需要 /v1）与模型名"}
        if resp.status_code >= 400:
            snippet = resp.text[:240].replace("\n", " ")
            return {"ok": False, "error": f"接口返回 HTTP {resp.status_code}：{snippet}"}

        try:
            data = resp.json()
            if not isinstance(data, dict) or not data.get("choices"):
                return {"ok": False, "error": "接口返回格式非标准 OpenAI Chat Completions 响应（缺少 choices 字段）"}
        except Exception:
            return {"ok": False, "error": "接口返回了非 JSON 内容，请确认 Base URL 指向 OpenAI 兼容接口"}

        # Verified! Encrypt API key with Windows DPAPI and save settings cleanly
        normalized_base = clean_url[:-len("/chat/completions")] if clean_url.endswith("/chat/completions") else clean_url
        cfg = self.save(
            api_key=candidate_key,
            base_url=normalized_base,
            model=clean_model,
            verified=True,
        )
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "response_model": data.get("model") or clean_model,
            "model_config": cfg.public_summary(),
        }
