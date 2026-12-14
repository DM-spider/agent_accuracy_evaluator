# -*- coding: utf-8 -*-
"""Load deployment and evaluator settings from local TOML."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from evaluator.paths import CONFIG_DIR, TOOL_ROOT

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_settings(path: Path | None = None) -> Dict[str, Any]:
    """先读示例配置作为默认值，再用显式路径或本机 settings.toml 覆盖。

    只接受显式文件路径依赖注入。
    """
    example = CONFIG_DIR / "settings.example.toml"
    settings: Dict[str, Any] = {}
    if example.exists():
        settings = tomllib.loads(example.read_text(encoding="utf-8"))
    candidates = []
    if path:
        candidates.append(Path(path))
    candidates.extend(
        [
            TOOL_ROOT / "config" / "settings.toml",
            Path.cwd() / "settings.toml",
        ]
    )
    for candidate in candidates:
        if candidate.exists():
            settings = _deep_merge(settings, tomllib.loads(candidate.read_text(encoding="utf-8")))
            break
    options = {
        "enabled",
        "persist_login",
        "login_ttl_hours",
        "read_timeout_seconds",
        "headers_timeout_seconds",
        "total_timeout_seconds",
        "max_stream_bytes",
        "retries",
        "retry_backoff_seconds",
        "trust_env",
    }
    settings["platform"] = {key: value for key, value in (settings.get("platform") or {}).items() if key in options}
    return settings


def db_password(settings: Dict[str, Any]) -> str:
    return settings.get("database", {}).get("password", "")


def agent_token(settings: Dict[str, Any]) -> str:
    """业务智能体 token 只读取 settings.agent.token。"""
    return settings.get("agent", {}).get("token", "")


def evaluator_llm_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    return settings.get("evaluator_llm") or {}


def evaluator_llm_api_key(settings: Dict[str, Any]) -> str:
    """评估 LLM 密钥只读取 settings.evaluator_llm.api_key。"""
    return evaluator_llm_settings(settings).get("api_key", "")
