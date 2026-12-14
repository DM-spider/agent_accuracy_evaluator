# -*- coding: utf-8 -*-
"""ReferenceProvider 实现：冻结快照与严格只读 CLI 取数。

CLI 取数把「传输响应」和「内部 ReferenceBundle」分开：
- 进程码、响应码、分页结构、页序、总数稳定、唯一业务键、末页完整性全部校验；
- 缺字段 / 早停 / 截页 / 步骤失败 / 未知码 / 普通 1002 一律 fetch_error；
- 只有题目 + 命令 + 参数 + 预期业务错误在审核规则里完全吻合，才允许 source_unavailable；
- 只有完整分页且计划允许空集时，total=0 才映射为 true_zero。
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import subprocess
import sys
import time
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

from evaluator.models import CaseContract
from evaluator.reference_models import (
    CaliberState,
    CliStep,
    ReferenceBundle,
    ReferenceCaliberItem,
    ReferenceSourceType,
    ReferenceSpec,
    ReferenceStatus,
    ReferenceTable,
)

COMMAND_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
SENSITIVE_KEY_RE = re.compile(r"(token|secret|password|passwd|cookie|authorization|api[_-]?key)", re.I)
BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.I)
SECRET_KV_RE = re.compile(
    r'((?:cookie|authorization|token|secret|password|passwd|api[_-]?key)["\']?\s*[:=]\s*["\']?)([^"\'\s,;}\]]+)',
    re.I,
)

METRIC_PAGING = {
    "page_key": "pageNo", "first_page": 0, "page_size": 100,
    "rows_key": "list", "total_key": "total", "pages_key": "pageCount",
}
DETAIL_PAGING = {
    "page_key": "pageNumber", "first_page": 1, "page_size": 50,
    "rows_key": "result", "total_key": "totalRows", "pages_key": "totalPage",
}


class ReferenceProviderError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _sanitize_text(text: Any) -> str:
    value = str(text or "")
    value = BEARER_RE.sub(r"\1***", value)
    value = SECRET_KV_RE.sub(r"\1***", value)
    return value[:500]


def _safe_params(params: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in (params or {}).items():
        if SENSITIVE_KEY_RE.search(str(key)):
            out[str(key)] = "***"
        elif isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value
        else:
            out[str(key)] = "<non-scalar>"
    return out


class ReferenceProvider(Protocol):
    def resolve(self, contract: CaseContract, run_context: Any) -> ReferenceBundle:  # pragma: no cover
        ...


def _fetch_error_bundle(contract_id: str, error: str, source: ReferenceSourceType) -> ReferenceBundle:
    return ReferenceBundle(
        source_type=source,
        status=ReferenceStatus.FETCH_ERROR,
        case_id=contract_id,
        error=_sanitize_text(error),
        captured_at=_now(),
        caliber_state=CaliberState.PENDING_CONFIRMATION,
        review_required=["REFERENCE_FETCH_FAILED"],
    )


class SnapshotReferenceProvider:
    """读取批次创建时冻结的参考集，不与磁盘上的参考集再次关联。"""

    def __init__(self, bundles: Dict[str, Any], *, set_id: str = "", digest: str = ""):
        self.bundles: Dict[str, ReferenceBundle] = {}
        for case_id, payload in (bundles or {}).items():
            bundle = payload if isinstance(payload, ReferenceBundle) else ReferenceBundle.model_validate(payload)
            self.bundles[str(case_id)] = bundle
        self.set_id = set_id
        self.digest = digest

    def resolve(self, contract: CaseContract, run_context: Any) -> ReferenceBundle:
        bundle = self.bundles.get(contract.case_id)
        if bundle is None:
            return _fetch_error_bundle(contract.case_id, "冻结参考集缺少该题", ReferenceSourceType.SNAPSHOT)
        payload = copy.deepcopy(bundle.model_dump(mode="json"))
        payload["reference_set_id"] = self.set_id or payload.get("reference_set_id", "")
        payload["reference_set_digest"] = self.digest or payload.get("reference_set_digest", "")
        return ReferenceBundle.model_validate(payload)


class CliReferenceProvider:
    """受控只读 CLI 取数器，仅支持 leakage_cli 适配协议。"""

    def __init__(self, config: Dict[str, Any], *, settings: Optional[Dict[str, Any]] = None):
        cfg = dict(config or {})
        self.enabled = cfg.get("enabled") is True
        for key in ("allowed_commands", "forbidden_commands", "env_passthrough", "unavailable_resp_codes"):
            if not isinstance(cfg.get(key, []), list):
                raise ReferenceProviderError(f"CLI {key} 必须是列表")
        self.adapter = str(cfg.get("adapter") or "leakage_cli")
        self.module = str(cfg.get("module") or "leakage_agent_cli")
        self.executable = str(cfg.get("executable") or sys.executable)
        self.working_dir = str(cfg.get("working_dir") or "")
        try:
            self.timeout_seconds = float(cfg.get("timeout_seconds", 60))
            self.retries = max(0, min(int(cfg.get("retries", 0)), 3))
            self.max_pages = max(1, min(int(cfg.get("max_pages", 300)), 1000))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ReferenceProviderError("CLI 时间或分页配置不合法") from exc
        self.allowed_commands = {str(item) for item in (cfg.get("allowed_commands") or []) if str(item)}
        self.forbidden_commands = {str(item) for item in (cfg.get("forbidden_commands") or []) if str(item)}
        self.env_passthrough = [str(item) for item in (cfg.get("env_passthrough") or []) if str(item)]
        self.unavailable_resp_codes = {str(item) for item in (cfg.get("unavailable_resp_codes") or [])}
        self.settings = settings or {}
        self._clock = threading.local()
        if self.enabled:
            self.validate_config()

    # ---------- 配置与权限 ----------
    def validate_config(self) -> None:
        if self.adapter != "leakage_cli":
            raise ReferenceProviderError("仅支持 leakage_cli 只读适配器，禁止任意命令模板")
        if not MODULE_RE.fullmatch(self.module) or not all(part.isidentifier() for part in self.module.split(".")):
            raise ReferenceProviderError("CLI module 名称不合法")
        executable = Path(self.executable)
        if not executable.is_absolute() or not executable.exists() or not executable.is_file() or not os.access(executable, os.X_OK):
            raise ReferenceProviderError("CLI executable 必须是存在的受信绝对路径")
        workdir = Path(self.working_dir)
        if not self.working_dir or not workdir.is_absolute() or not workdir.exists() or not workdir.is_dir():
            raise ReferenceProviderError("CLI working_dir 必须是存在的受信绝对目录")
        if not 0 < self.timeout_seconds <= 300:
            raise ReferenceProviderError("CLI timeout_seconds 必须在 1-300 秒")
        if not self.allowed_commands:
            raise ReferenceProviderError("CLI 必须配置只读命令白名单")
        overlap = self.allowed_commands & self.forbidden_commands
        if overlap:
            raise ReferenceProviderError(f"只读白名单与禁用命令冲突：{sorted(overlap)}")

    def validate_plan(self, spec: ReferenceSpec, contract: CaseContract) -> None:
        if not self.enabled:
            raise ReferenceProviderError("CLI 基准未启用")
        if spec.provider != "cli" or not spec.reviewed or contract.report_spec or contract.sql_template or contract.sql_source:
            raise ReferenceProviderError(f"{contract.case_id}: CLI 只读计划未经审核")
        if not spec.cli_plan:
            raise ReferenceProviderError(f"{contract.case_id}: 缺少 CLI 只读计划")
        for step in spec.cli_plan:
            if not COMMAND_RE.fullmatch(step.command):
                raise ReferenceProviderError(f"{contract.case_id}: 命令名不合法 {step.command}")
            if step.command in self.forbidden_commands:
                raise ReferenceProviderError(f"{contract.case_id}: 禁止调用写命令 {step.command}")
            if step.command not in self.allowed_commands:
                raise ReferenceProviderError(f"{contract.case_id}: 命令不在只读白名单 {step.command}")
            if not step.business_key:
                raise ReferenceProviderError(f"{contract.case_id}: 计划缺少业务唯一键")
            if not step.field_map:
                raise ReferenceProviderError(f"{contract.case_id}: 计划缺少输出字段白名单")
            if (not set(step.business_key) <= step.field_map.keys()
                    or len(set(step.field_map.values())) != len(step.field_map)
                    or any(not name.strip() or SENSITIVE_KEY_RE.search(name)
                           for name in (*step.field_map, *step.field_map.values()))):
                raise ReferenceProviderError("输出字段不安全、重复或缺少业务键")
            for key, value in step.params.items():
                if (not COMMAND_RE.fullmatch(key) or key in {"pageNo", "pageNumber", "pageSize"}
                        or SENSITIVE_KEY_RE.search(key) or not isinstance(value, (str, int, float))
                        or (isinstance(value, float) and not math.isfinite(value))
                        or _sanitize_text(str(value)) != str(value) or "\x00" in str(value)):
                    raise ReferenceProviderError("只读计划包含非法参数")
            paging = METRIC_PAGING if step.kind == "metric" else DETAIL_PAGING
            size = int(step.page_size or paging["page_size"])
            if step.page_size == 0 or size <= 0 or size > paging["page_size"]:
                raise ReferenceProviderError(
                    f"{contract.case_id}: {step.kind} 每页上限 {paging['page_size']}，计划为 {size}"
                )

    # ---------- 子进程 ----------
    def _env(self) -> Dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        for key in ("SYSTEMROOT", "TMPDIR", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        for key in self.env_passthrough:
            if key in os.environ and not SENSITIVE_KEY_RE.search(key):
                env[key] = os.environ[key]
        return env

    def _invoke(self, command: str, params: Dict[str, Any], page: int) -> Dict[str, Any]:
        args = [self.executable, "-m", self.module, "invoke", command, "--json"]
        for key, value in dict(params or {}).items():
            args += ["--param", f"{key}={value}"]
        attempts = self.retries + 1
        last_error = ""
        for attempt in range(attempts):
            try:
                remaining = min(self.timeout_seconds, self._clock.deadline - time.monotonic())
                if remaining <= 0:
                    raise ReferenceProviderError("CLI 取数总耗时超限")
                with subprocess.Popen(
                    args, cwd=self.working_dir, env=self._env(), shell=False,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                ) as proc:
                    timer = threading.Timer(remaining, proc.kill)
                    timer.start()
                    try:
                        output = proc.stdout.read(4 * 1024 * 1024 + 1)
                        if len(output) > 4 * 1024 * 1024:
                            proc.kill()
                            raise ReferenceProviderError("CLI 单页输出超过 4 MiB")
                        proc.wait()
                        if not timer.is_alive():
                            raise subprocess.TimeoutExpired(args, remaining)
                    finally:
                        timer.cancel()
            except subprocess.TimeoutExpired:
                last_error = "timeout"
                if attempt < attempts - 1:
                    time.sleep(min(2.0, 0.2 * (attempt + 1)))
                    continue
                raise ReferenceProviderError("CLI 超时")
            except OSError as exc:
                raise ReferenceProviderError(f"CLI 进程无法启动：{type(exc).__name__}") from exc
            if proc.returncode != 0:
                raise ReferenceProviderError(
                    f"CLI 进程失败 exit={proc.returncode}"
                )
            stdout = output.strip()
            if not stdout:
                raise ReferenceProviderError("CLI stdout 为空")
            try:
                payload = json.loads(stdout)
            except (ValueError, RecursionError) as exc:
                raise ReferenceProviderError("CLI stdout 不是单个 JSON 对象") from exc
            if not isinstance(payload, dict):
                raise ReferenceProviderError("CLI stdout 必须是 JSON 对象")
            return payload
        raise ReferenceProviderError(last_error or "CLI 调用失败")

    def _payload_data(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            return data["data"]
        return data if isinstance(data, dict) else {}

    def _reviewed_business_error(
        self, spec: ReferenceSpec, step: CliStep, resp_code: str, resp_msg: str
    ) -> bool:
        if self.unavailable_resp_codes and resp_code not in self.unavailable_resp_codes:
            return False
        for rule in spec.allowed_business_errors or []:
            if str(rule.get("command") or "") != step.command:
                continue
            codes = {str(item) for item in (rule.get("resp_codes") or [])}
            if resp_code not in codes:
                continue
            expected_params = rule.get("params")
            if not isinstance(expected_params, dict) or expected_params != step.params:
                continue
            contains = str(rule.get("resp_msg_contains") or "").strip()
            if (resp_code == "1002" and not contains) or (contains and contains not in resp_msg):
                continue
            return True
        return False

    # ---------- 分页 ----------
    def _fetch_step(self, spec: ReferenceSpec, step: CliStep) -> Tuple[str, Optional[Dict[str, Any]], str]:
        paging = METRIC_PAGING if step.kind == "metric" else DETAIL_PAGING
        page_size = int(step.page_size or paging["page_size"])
        rows_key = paging["rows_key"]
        total_key = paging["total_key"]
        pages_key = paging["pages_key"]
        page_key = paging["page_key"]
        first_page = paging["first_page"]

        rows: List[Dict[str, Any]] = []
        seen_keys: set = set()
        total: Optional[int] = None
        pages: Optional[int] = None
        resp_code = ""
        resp_msg = ""
        pages_fetched = 0

        # 第一页先取，才能知道总页数。
        while True:
            page = first_page + pages_fetched
            if pages_fetched >= self.max_pages:
                return "fetch_error", None, f"分页超过 max_pages={self.max_pages}"
            params = dict(step.params)
            params[page_key] = page
            params["pageSize"] = page_size
            payload = self._invoke(step.command, params, page)
            resp_code = str(payload.get("respCode") or "")
            if not re.fullmatch(r"SUCCESS|[0-9]{1,8}", resp_code):
                return "fetch_error", None, "未识别响应码"
            resp_msg = _sanitize_text(payload.get("respMsg"))
            if resp_code != "SUCCESS" or payload.get("ok", True) is not True:
                if not pages_fetched and resp_code and resp_code != "SUCCESS" and self._reviewed_business_error(spec, step, resp_code, resp_msg):
                    return "source_unavailable", {"resp_code": resp_code}, f"审核确认的业务阻塞 {resp_code}"
                return "fetch_error", {"resp_code": resp_code}, f"未审核的响应码 {resp_code or 'UNKNOWN'}"
            data = self._payload_data(payload)
            if page_key in data and (type(data[page_key]) is not int or data[page_key] != page):
                return "fetch_error", None, "返回页序与请求不一致"
            chunk = data.get(rows_key)
            page_total = data.get(total_key)
            page_count = data.get(pages_key)
            if not isinstance(chunk, list):
                return "fetch_error", None, f"响应缺少行数组 {rows_key}"
            if isinstance(page_total, bool) or not isinstance(page_total, int) or page_total < 0:
                return "fetch_error", None, f"响应缺少合法总数 {total_key}"
            if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 0:
                return "fetch_error", None, f"响应缺少合法总页数 {pages_key}"
            if len(chunk) > page_size:
                return "fetch_error", None, "单页行数超过计划页大小"
            if total is None:
                total = page_total
            elif total != page_total:
                return "fetch_error", None, "分页过程中总数发生变化"
            if pages is None:
                pages = page_count
            elif pages != page_count:
                return "fetch_error", None, "分页过程中总页数发生变化"
            if total == 0:
                if chunk:
                    return "fetch_error", None, "总数为 0 但返回了行"
                if pages not in {0, 1}:
                    return "fetch_error", None, "总数为 0 但总页数异常"
                pages_fetched += 1
                break
            expected_pages = (total + page_size - 1) // page_size
            if pages != expected_pages:
                return "fetch_error", None, f"总页数 {pages} 与总数/页大小推算 {expected_pages} 不一致"
            if pages_fetched >= pages:
                return "fetch_error", None, "页序越界"
            # 唯一业务键与重复页检测
            chunk_keys = []
            for row in chunk:
                if not isinstance(row, dict):
                    return "fetch_error", None, "行不是 JSON 对象"
                if any(field not in row or isinstance(row[field], (list, dict, bool))
                       or (isinstance(row[field], float) and not math.isfinite(row[field]))
                       or (isinstance(row[field], str) and _sanitize_text(row[field]) != row[field])
                       for field in step.field_map):
                    return "fetch_error", None, "响应缺列或字段值不合法"
                missing = [key for key in step.business_key if row[key] is None or not str(row[key]).strip()]
                if missing:
                    return "fetch_error", None, f"行缺少业务键 {missing}"
                key = tuple(str(row[field]) for field in step.business_key)
                chunk_keys.append(key)
            if chunk_keys and all(key in seen_keys for key in chunk_keys):
                return "fetch_error", None, "检测到重复页"
            if len(set(chunk_keys)) != len(chunk_keys):
                return "fetch_error", None, "单页内业务键重复"
            if any(key in seen_keys for key in chunk_keys):
                return "fetch_error", None, "跨页业务键重复"
            seen_keys.update(chunk_keys)
            rows.extend(chunk)
            pages_fetched += 1
            is_last = pages_fetched >= pages
            if not is_last and len(chunk) != page_size:
                return "fetch_error", None, "非末页行数不足（提前截页）"
            if is_last:
                break
        if total is None or pages is None:
            return "fetch_error", None, "缺少分页总数"
        if len(rows) != total:
            return "fetch_error", None, f"末页不完整：取得 {len(rows)} / {total} 行"
        if total == 0 and not step.allow_empty:
            return "fetch_error", None, "计划未允许空集，拒绝按真实零值计数"
        # 输出白名单投影
        projected: List[Dict[str, Any]] = []
        for row in rows:
            projected.append(
                {
                    display: row.get(field)
                    for field, display in step.field_map.items()
                }
            )
        return "ok", {
            "rows": projected,
            "columns": list(step.field_map.values()),
            "total": total,
            "pages": pages,
            "resp_code": resp_code,
        }, ""

    # ---------- 对外 ----------
    def resolve(self, contract: CaseContract, run_context: Any) -> ReferenceBundle:
        spec = contract.reference_spec
        if spec is None:
            return _fetch_error_bundle(contract.case_id, "契约缺少 reference_spec", ReferenceSourceType.CLI)
        try:
            self.validate_plan(spec, contract)
        except ReferenceProviderError as exc:
            return _fetch_error_bundle(contract.case_id, str(exc), ReferenceSourceType.CLI)
        tables: List[ReferenceTable] = []
        commands: List[Dict[str, Any]] = []
        statuses: List[str] = []
        errors: List[str] = []
        started = time.perf_counter()
        self._clock.deadline = time.monotonic() + 300
        for step in spec.cli_plan:
            try:
                status, result, error = self._fetch_step(spec, step)
            except (ReferenceProviderError, subprocess.SubprocessError) as exc:
                status, result, error = "fetch_error", None, str(exc)
            commands.append(
                {
                    "command": step.command,
                    "kind": step.kind,
                    "label": step.label,
                    "params": _safe_params(step.params),
                    "page_size": int(step.page_size or (METRIC_PAGING if step.kind == "metric" else DETAIL_PAGING)["page_size"]),
                    "status": status,
                    "pages": (result or {}).get("pages"),
                    "total": (result or {}).get("total"),
                    "resp_code": (result or {}).get("resp_code"),
                }
            )
            statuses.append(status)
            if status != "ok":
                errors.append(error)
                if status == "fetch_error":
                    break
                continue
            measures = {field: contract.measures[field] for field in result["columns"] if field in contract.measures}
            tables.append(
                ReferenceTable(
                    name=step.label or f"{step.command}_{step.kind}",
                    label=step.label or step.command,
                    shape="table",
                    columns=result["columns"],
                    units={field: m.unit for field, m in measures.items()},
                    field_scales={field: m.value_scale for field, m in measures.items()},
                    tolerances={field: m.tolerance.eps for field, m in measures.items()},
                    rows=result["rows"],
                    row_key=[
                        step.field_map[field] for field in step.business_key if field in step.field_map
                    ],
                    row_count=result["total"],
                )
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        if "fetch_error" in statuses:
            bundle = _fetch_error_bundle(contract.case_id, "；".join(errors) or "CLI 取数失败", ReferenceSourceType.CLI)
            bundle.executed_commands = commands
            bundle.latency_ms = latency_ms
            return bundle
        if "source_unavailable" in statuses:
            bundle_status = ReferenceStatus.SOURCE_UNAVAILABLE
        elif (
            statuses
            and all((command.get("total") == 0) for command in commands)
            and (spec.allow_empty or all(step.allow_empty for step in spec.cli_plan))
        ):
            bundle_status = ReferenceStatus.TRUE_ZERO
        else:
            bundle_status = ReferenceStatus.OK
        return ReferenceBundle(
            source_type=ReferenceSourceType.CLI,
            status=bundle_status,
            case_id=contract.case_id,
            source_case_no=spec.snapshot_case_id or contract.case_id,
            case_type=contract.indicator_type or contract.result_type,
            organization_scope=contract.caliber,
            period_scope=contract.notes,
            metric_target=contract.caliber,
            tables=tables,
            calibers=[ReferenceCaliberItem.model_validate(item) for item in (spec.calibers or [])],
            expected_summary=spec.expected_summary,
            verdict_criteria=spec.verdict_criteria,
            recalc_method=spec.recalc_method,
            notes_and_limits=spec.notes_and_limits,
            missing_entities=list(spec.missing_entities or []),
            unavailable_reason="；".join(errors) if bundle_status == ReferenceStatus.SOURCE_UNAVAILABLE else "",
            forbidden_substitutions=list(spec.forbidden_substitutions or []),
            required_disclosures=list(spec.required_disclosures or []),
            executed_commands=commands,
            latency_ms=latency_ms,
            captured_at=_now(),
            caliber_state=(
                CaliberState.SOURCE_BLOCKED if bundle_status == ReferenceStatus.SOURCE_UNAVAILABLE
                else CaliberState.PENDING_CONFIRMATION if bundle_status in {ReferenceStatus.PARTIAL_MISSING, ReferenceStatus.CALIBER_CONFLICT}
                else CaliberState.CONFIRMED
            ),
        )


def build_reference_provider(
    source: str,
    *,
    settings: Optional[Dict[str, Any]] = None,
    snapshot_bundles: Optional[Dict[str, Any]] = None,
    set_id: str = "",
    digest: str = "",
) -> Optional[ReferenceProvider]:
    if source == "snapshot":
        return SnapshotReferenceProvider(snapshot_bundles or {}, set_id=set_id, digest=digest)
    if source == "cli":
        cfg = (settings or {}).get("reference_cli") or {}
        return CliReferenceProvider(cfg, settings=settings)
    return None
