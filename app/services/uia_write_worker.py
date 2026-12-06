"""Single-consumer UIA write worker. Platform handlers are opt-in and run one item at a time."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import shutil
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.exceptions import ValidationError
from app.services.shadowbot_commit_batch import validate_request as validate_v4
from app.services.shadowbot_commit_pipeline import _normalize_result_item
from app.services.shadowbot_executor import compute_instruction_hash, validate_queue_request
from app.services.shadowbot_listing_action_contract import (
    build_listing_action_phase,
    compute_listing_result_hash,
    validate_exposure_readback,
    validate_listing_action_request,
    validate_listing_action_result,
)
from app.services.shadowbot_queue import (
    ShadowBotQueuePaths,
    _atomic_write,
    _json_bytes,
    _try_worker_stop_lock,
    _verify_checksum,
    read_checked_queue_json,
)
from app.services.shadowbot_state import validate_result_state
from app.shadowbot_contract_primitives import (
    EXECUTOR_KIND_WINDOWS_UIA,
    derive_v4_batch_semantics,
    derive_v5_batch_semantics,
    sha256_json,
    v4_result_counts,
    v4_result_item_skeleton,
    v5_result_counts,
    validate_queue_stop_fence,
)
from app.shadowbot_listing_contract import V5_RESULT_SCHEMA_VERSION, V5_SNAPSHOT_SCHEMA_VERSION
from app.uia_process import DESKTOP_MUTEX, Mutex


def _now():
    return datetime.now(UTC)


def _file_version(path):
    """Read the fixed file version resource without launching the executable."""
    if os.name != "nt" or not path or not Path(path).is_file():
        return ""
    api = ctypes.windll.version
    length = api.GetFileVersionInfoSizeW(str(path), None)
    if not length:
        return ""
    data = ctypes.create_string_buffer(length)
    info = ctypes.POINTER(ctypes.c_uint32)()
    size = ctypes.c_uint()
    if api.GetFileVersionInfoW(str(path), 0, length, data) and api.VerQueryValueW(
        data, "\\", ctypes.byref(info), ctypes.byref(size)
    ) and size.value >= 16 and info[0] == 0xFEEF04BD:
        ms, ls = info[2], info[3]
        return f"{ms >> 16}.{ms & 65535}.{ls >> 16}.{ls & 65535}"
    return ""


def collect_uia_runtime_telemetry():
    versions = {"weixin_version": "", "wmpf_version": "", "mini_program_version": ""}
    if os.name == "nt":
        try:
            weixin = shutil.which("Weixin.exe") or (
                Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tencent/Weixin/Weixin.exe"
            )
            versions["weixin_version"] = _file_version(weixin)
            versions["wmpf_version"] = _file_version(shutil.which("WeChatAppEx.exe"))
        except (OSError, ValueError):
            pass
    return versions


class UiaActionRegistry:
    """Each handler(ctx, item) returns result evidence for exactly that item."""

    def __init__(self, *, enabled_actions=()):
        self.handlers = {}
        self.enabled_actions = {(platform, action.upper()) for platform, action in enabled_actions}

    def register(self, platform_name: str, action_type: str, handler: Callable):
        self.handlers[platform_name, action_type.upper()] = handler

    def resolve(self, request):
        mode = request["execution_mode"]
        if mode == "RECONCILE":
            action = "RECONCILE"
        elif request.get("contract_version") == 5:
            action = request["action_type"].upper()
        else:
            # v1/v4 bind price instructions. Never dispatch on an unhashed v1 extension.
            action = "UPDATE_PRICE" if mode == "COMMIT" else "READ_PRICE"
        key = request["platform_name"], action
        return self.handlers.get(key) if key in self.enabled_actions else None


class UiaExecutionError(Exception):
    """Stable diagnostic safe to include in a queue result."""


class UiaExecutionContext:
    def __init__(self, worker, request, digest):
        self.worker = worker
        self.request = request
        self.version = request.get("contract_version", 1)
        self.digest = ("sha256:" if self.version == 5 else "") + digest
        self.attempt = request["execution_attempt_id"]
        self.path = worker.paths.working / f"{self.attempt}.phase.json"
        self.started_at = worker.now().isoformat()
        self.abandoned = False
        self.item = None
        self.intent = ""
        self.outputs = []
        for item in request.get("items", []) if self.version in (4, 5) else []:
            if self.version == 4:
                output = v4_result_item_skeleton(item)
            else:
                output = {k: item[k] for k in (
                    "source_task_id", "operation_id", "item_execution_attempt_id", "internal_sku",
                    "item_payload_sha256",
                )}
                output.update(operation_result="NOT_ATTEMPTED", detail_effect_state="NOT_STARTED",
                              listing_effect_state="NOT_STARTED", detail_save_clicked=False,
                              action_confirm_clicked=False)
            self.outputs.append(output)
        self.index = 0

    def record_phase(self, phase, side_effect_state, **extra):
        now = self.worker.now().isoformat()
        req = self.request
        if self.intent and phase not in {self.intent, "ACTION_CLICKED", "SUBMIT_CLICKED"}:
            raise UiaExecutionError("SUBMIT_RESULT_UNKNOWN")
        if self.version == 5:
            phase_data = build_listing_action_phase(
                req, request_file_sha256=self.digest, phase_name=phase, worker_id=self.worker.worker_id,
                phase_at=now, current_item=self.item, item_states=self.outputs or None, **extra,
            )
        else:
            phase_data = {
                **extra, "phase": phase, "side_effect_state": side_effect_state, "updated_at": now,
                "task_id": req.get("task_id"), "operation_id": req.get("operation_id"),
                "execution_attempt_id": self.attempt, "execution_mode": req["execution_mode"],
                "worker_id": self.worker.worker_id, "instruction_hash": req["instruction_hash"],
                "request_file_sha256": self.digest,
            }
            if self.version == 4:
                binding = {k: req[k] for k in ("batch_id", "manifest_sha256", "execution_attempt_id", "instruction_hash")}
                phase_data.update(
                    schema_version="shadowbot-commit-batch-phase-1.0", contract_version=4, **binding,
                    batch_result_snapshot={**binding, "items": self.outputs},
                )
                if self.item:
                    phase_data.update(current_source_task_id=self.item["source_task_id"],
                                      item_phase=self.outputs[self.index])
        _atomic_write(self.path, _json_bytes(phase_data))
        self.worker.heartbeat()

    def mark_submit_intent(self, *, item_id=None, detail_save=False):
        expected = (self.item or {}).get("item_id", self.attempt)
        if self.request["execution_mode"] != "COMMIT" or item_id not in (None, expected):
            raise UiaExecutionError("INVALID_SUBMIT_INTENT")
        if self.version in (4, 5) and item_id != expected:
            raise UiaExecutionError("INVALID_SUBMIT_ITEM")
        if self.intent and not (self.intent == "DETAIL_SAVE_INTENT_RECORDED" and not detail_save):
            raise UiaExecutionError("DUPLICATE_SUBMIT_INTENT")
        if self.worker.stopping():
            raise UiaExecutionError("WORKER_STOPPING")
        self.check_expiry()
        phase = "SUBMIT_INTENT_RECORDED"
        if self.version == 5:
            phase = "DETAIL_SAVE_INTENT_RECORDED" if detail_save else "ACTION_INTENT_RECORDED"
        if self.version == 4:
            self.outputs[self.index]["submit_intent_at"] = self.worker.now().isoformat()
        self.intent = phase
        self.record_phase(phase, "SUBMIT_INTENT_RECORDED")

    def check_expiry(self):
        if datetime.fromisoformat(self.request["expires_at"]) <= self.worker.now():
            raise UiaExecutionError("REQUEST_EXPIRED")

    def wait_for_login_verification(self, check_home_ready, *, timeout_seconds=600.0, poll_seconds=2.0,
                                    clock=time.monotonic, sleeper=time.sleep):
        if self.intent:
            raise UiaExecutionError("SUBMIT_RESULT_UNKNOWN")
        if not 0 < poll_seconds < 30 or not 0 < timeout_seconds <= 600:
            raise ValueError("invalid verification polling interval or timeout")
        deadline = clock() + timeout_seconds
        detected = self.worker.now()
        login = {"verification_detected_at": detected.isoformat(),
                 "verification_deadline_at": (detected + timedelta(seconds=timeout_seconds)).isoformat()}
        while True:
            self.record_phase("LOGIN_VERIFICATION_REQUIRED", "NOT_STARTED", login=login)
            if self.worker.stopping():
                raise UiaExecutionError("WORKER_STOPPING")
            if clock() >= deadline:
                raise UiaExecutionError("LOGIN_VERIFICATION_TIMEOUT")
            if check_home_ready():
                self.check_expiry()
                self.record_phase("UI_STARTED", "NOT_STARTED")
                return
            sleeper(max(0, min(poll_seconds, deadline - clock())))

    def failure(self, code):
        unknown = bool(self.intent)
        if self.version == 5 and self.outputs:
            output = self.outputs[self.index]
            output.update(operation_result="NEEDS_RECONCILIATION" if unknown else "FAILED", error_code=code)
            if code == "UIA_ACTION_NOT_ENABLED" and self.request["execution_mode"] == "RECONCILE":
                # No observation was made. The original COMMIT still owns the unknown effect.
                output.update(operation_result="NEEDS_RECONCILIATION",
                              detail_effect_state="UNKNOWN", listing_effect_state="UNKNOWN")
            elif unknown:
                field = "detail_effect_state" if self.intent == "DETAIL_SAVE_INTENT_RECORDED" else "listing_effect_state"
                output[field] = "UNKNOWN"
        elif self.version == 4:
            self.outputs[self.index].update(status="UNKNOWN" if unknown else "FAILED",
                                            side_effect_state="UNKNOWN" if unknown else "NOT_STARTED",
                                            submit_attempted=unknown, error_code=code)
        return {"status": "SIDE_EFFECT_UNKNOWN" if unknown else "FAILED",
                "side_effect_state": "UNKNOWN" if unknown else "NOT_STARTED", "error_code": code,
                "run_success_flag": None if unknown else False,
                "business_operation_completed": None if unknown else False}

    def execute_items(self, handler):
        items = self.request["items"] if self.outputs else [self.request]
        for self.index, item in enumerate(items):
            self.item = item if self.outputs else None
            self.intent = ""
            self.check_expiry()
            self.record_phase("UI_STARTED", "NOT_STARTED")
            evidence = handler(self, item)
            if not isinstance(evidence, dict):
                raise UiaExecutionError("INVALID_HANDLER_RESULT")
            outcome = evidence.get("operation_result") or evidence.get("status")
            if self.intent and outcome not in {"VERIFIED"}:
                raise UiaExecutionError("SUBMIT_RESULT_UNKNOWN")
            if (self.request["execution_mode"] == "COMMIT" and outcome == "VERIFIED" and not self.intent):
                raise UiaExecutionError("MISSING_SUBMIT_INTENT")
            if self.version == 4:
                output = {**self.outputs[self.index], **evidence}
                _normalize_result_item(output, item, item["source_task_id"])
            elif self.outputs:
                output = {**self.outputs[self.index], **evidence}
                v5_result_counts([output])
                validate_exposure_readback(item, output)
                if any(output[k] != item[k] for k in ("operation_id", "source_task_id", "internal_sku",
                                                       "item_execution_attempt_id", "item_payload_sha256")):
                    raise UiaExecutionError("INVALID_ITEM_BINDING")
            elif self.version == 5:
                validate_listing_action_result(evidence, request=self.request, request_file_sha256=self.digest)
                return evidence
            else:
                validate_result_state(status=evidence["status"], side_effect_state=evidence["side_effect_state"],
                                      run_success_flag=evidence["run_success_flag"],
                                      business_operation_completed=evidence["business_operation_completed"],
                                      retryable=False, error_code=evidence.get("error_code", ""))
                return evidence
            self.outputs[self.index] = output
            if outcome not in {"VERIFIED", "ALREADY_APPLIED"}:
                break
        return {}

    def build_result(self, fields, *, post_submit_error_code=None):
        req = self.request
        now = self.worker.now().isoformat()
        diagnostics = dict(self.worker.diagnostics)
        if post_submit_error_code:
            diagnostics["post_submit_error_code"] = post_submit_error_code
        result = {**fields, **{k: req[k] for k in (
            "task_id", "operation_id", "execution_mode", "execution_attempt_id", "instruction_hash",
            "contract_version", "batch_id", "manifest_sha256", "action_type", "lease_owner_token", "lease_version",
        ) if k in req}, "request_file_sha256": self.digest, "worker_id": self.worker.worker_id,
                  "started_at": self.started_at, "ended_at": now, "retryable": False,
                  "diagnostics": diagnostics}
        result.setdefault("result_id", "RESULT-" + self.digest.removeprefix("sha256:")[:24])
        if self.version == 4:
            counts = v4_result_counts(self.outputs)
            result.update(schema_version="shadowbot-commit-batch-result-1.1", items=self.outputs,
                          counts=counts, **derive_v4_batch_semantics(counts))
        elif self.version == 5:
            result.update(schema_version=V5_RESULT_SCHEMA_VERSION, queue_phase="RESULT_WRITTEN", worker_heartbeat_at=now)
            if self.outputs:
                counts = v5_result_counts(self.outputs)
                result.update(items=self.outputs, counts=counts, **derive_v5_batch_semantics(counts))
            elif "snapshot" not in result:
                result["snapshot"] = {
                    "schema_version": V5_SNAPSHOT_SCHEMA_VERSION, "snapshot_id": "SNAPSHOT-" + self.digest[7:31],
                    **{k: req[k] for k in ("platform_name", "execution_attempt_id", "mapping_source_version", "instruction_hash")},
                    "result_id": result["result_id"], "items": [], "evidence_manifest_sha256": sha256_json([]),
                    **{k: now for k in ("scan_started_at", "scan_completed_at", "online_scan_started_at",
                                         "online_scan_completed_at", "waiting_scan_started_at", "waiting_scan_completed_at")},
                    **{k: False for k in ("online_scan_complete", "waiting_scan_complete", "online_end_marker_verified",
                                          "waiting_end_marker_verified", "snapshot_complete")},
                    "status": "FAILED", "error_code": result["error_code"],
                }
            result["result_payload_sha256"] = compute_listing_result_hash(result)
            validate_listing_action_result(result, request=req, request_file_sha256=self.digest)
        else:
            result["schema_version"] = "shadowbot-result-1.0"
        return result


class UiaWriteWorker:
    def __init__(self, queue_dir, *, worker_id="windows-uia", registry=None,
                 desktop_lock_factory=None, desktop_lock_timeout_seconds: float = 30.0,
                 telemetry_collector=collect_uia_runtime_telemetry, now=_now):
        self.paths = ShadowBotQueuePaths(Path(queue_dir))
        self.worker_id = worker_id
        self.registry = registry or UiaActionRegistry()
        self.desktop_lock_factory = desktop_lock_factory or (
            lambda: Mutex(
                DESKTOP_MUTEX,
                timeout_seconds=desktop_lock_timeout_seconds,
                heartbeat=self._lock_wait_heartbeat,
            )
        )
        self.telemetry_collector = telemetry_collector
        self.now = now
        self.diagnostics = {}
        self.processed = 0
        self._heartbeat_lock = threading.Lock()

    def _lock_wait_heartbeat(self):
        self.heartbeat()
        return not self.stopping()

    def stopping(self):
        return (self.paths.control / "stop.signal").exists()

    def _refresh_versions(self):
        previous = self.diagnostics.get("runtime_versions", {})
        if not previous and self.paths.heartbeat.exists():
            try:
                previous = json.loads(self.paths.heartbeat.read_text(encoding="utf-8")).get("runtime_versions", {})
            except (ValueError, OSError, AttributeError):
                previous = {}
        try:
            versions = dict(self.telemetry_collector())
        except Exception:
            versions = {}
        changes = {k: [previous[k], v] for k, v in versions.items()
                   if isinstance(previous, dict) and previous.get(k) and v and previous[k] != v}
        self.diagnostics = {"runtime_versions": versions, "version_changes": changes}

    def heartbeat(self, status="RUNNING"):
        with self._heartbeat_lock:
            payload = {"worker_id": self.worker_id, "status": status, "processed": self.processed,
                       "updated_at": self.now().isoformat(), **self.diagnostics}
            _atomic_write(self.paths.heartbeat, _json_bytes(payload))

    def _check_request(self, path, request, digest):
        attempt = path.name.removesuffix(".ready.json")
        if attempt != request.get("execution_attempt_id") or not attempt or attempt in (".", ".."):
            raise ValidationError("ATTEMPT_ID_MISMATCH")
        if request.get("fault_injection"):
            raise ValidationError("UNSAFE_TEST_PARAMETER_REJECTED")
        version = request.get("contract_version", 1)
        if version == 4:
            validate_v4(request, check_expiry=False)
        elif version == 5:
            validate_listing_action_request(request, check_expiry=False)
        elif version == 1 and request.get("schema_version") == "shadowbot-request-1.0":
            validate_queue_request(request, check_expiry=False)
            if request.get("instruction_hash") != compute_instruction_hash(request):
                raise ValidationError("INSTRUCTION_HASH_MISMATCH")
        else:
            raise ValidationError("UNKNOWN_CONTRACT_VERSION")
        marker = self.paths.request_fences / f"{attempt}.fence.json"
        if marker.exists():
            proof, _ = read_checked_queue_json(marker)
            validate_queue_stop_fence(proof, **{k: request.get(k, "") for k in
                                      ("execution_attempt_id", "operation_id", "source_execution_attempt_id", "instruction_hash")})
            if proof["request_file_sha256"] != digest:
                raise ValidationError("REQUEST_FENCE_INVALID")
            raise ValidationError("REQUEST_DURABLY_FENCED")
        if any(path.exists() for path in (self.paths.working / f"{attempt}.request.json",
                                          self.paths.results / f"{attempt}.result.json", self.paths.archive / attempt)):
            raise ValidationError("DUPLICATE_READY_REQUEST")

    def _claim_next(self):
        for path in sorted(self.paths.inbox.glob("*.ready.json")):
            try:
                content = path.read_bytes()
                request = json.loads(content.decode("utf-8-sig"))
            except (FileNotFoundError, ValueError):
                continue
            if not isinstance(request, dict) or request.get("executor_kind") != EXECUTOR_KIND_WINDOWS_UIA:
                continue
            checksum = path.with_suffix(".json.sha256")
            digest = hashlib.sha256(content).hexdigest()
            try:
                _verify_checksum(path, content)
                self._check_request(path, request, digest)
            except (ValueError, ValidationError) as exc:
                quarantine = self.paths.quarantine / uuid4().hex
                quarantine.mkdir()
                path.replace(quarantine / path.name)
                if checksum.exists():
                    checksum.replace(quarantine / checksum.name)
                _atomic_write(quarantine / "reason.json", _json_bytes({"reason": str(exc)}))
                continue
            ctx = UiaExecutionContext(self, request, digest)
            working = self.paths.working / f"{ctx.attempt}.request.json"
            # Publish checksum first so even a crash at rename leaves a verifiable request.
            _atomic_write(working.with_suffix(".json.sha256"), (digest + "\n").encode("ascii"))
            path.replace(working)
            checksum.unlink(missing_ok=True)
            ctx.record_phase("CLAIMED", "NOT_STARTED")
            return ctx
        return None

    def _execute(self, ctx):
        try:
            handler = self.registry.resolve(ctx.request)
            if handler is None:
                raise UiaExecutionError("UIA_ACTION_NOT_ENABLED")
            ctx.check_expiry()
            with self.desktop_lock_factory() as lock:
                ctx.abandoned = lock.abandoned
                fields = ctx.execute_items(handler)
                result = ctx.build_result(fields)
        except Exception as exc:
            # Never serialize window text, credentials or arbitrary handler exception messages.
            raw = str(exc) if isinstance(exc, UiaExecutionError) else ""
            safe_code = raw if raw and raw.isascii() and raw.replace("_", "").isalnum() and len(raw) <= 64 else ""
            code = safe_code or ("UIA_EXECUTION_ERROR" if isinstance(exc, UiaExecutionError) else "UIA_EXECUTION_FAILED")
            post_code = None
            if ctx.intent:
                post_code = safe_code or f"UNHANDLED_{type(exc).__name__}"
                code = "SUBMIT_RESULT_UNKNOWN"
            result = ctx.build_result(ctx.failure(code), post_submit_error_code=post_code)
        target = self.paths.results / f"{ctx.attempt}.result.json"
        content = _json_bytes(result)
        _atomic_write(target.with_suffix(".json.sha256"), (hashlib.sha256(content).hexdigest() + "\n").encode("ascii"))
        _atomic_write(target, content)

    def run(self, *, once=False, max_tasks=None, poll_seconds=1.0, heartbeat_seconds=5.0):
        if not (math.isfinite(poll_seconds) and poll_seconds > 0 and 0 < heartbeat_seconds < 30):
            raise ValueError("invalid polling or heartbeat interval")
        if max_tasks is not None and max_tasks < 1:
            raise ValueError("max_tasks must be positive")
        self.paths.ensure()
        with _try_worker_stop_lock(self.paths.control / "worker.lock") as acquired:
            if not acquired:
                return {"status": "ALREADY_RUNNING", "worker_id": self.worker_id}
            # Let the existing watchdog recover an interrupted claim before advertising liveness.
            for path in self.paths.working.glob("*.request.json"):
                attempt = path.name.removesuffix(".request.json")
                if not (self.paths.results / f"{attempt}.result.json").exists():
                    return {"status": "RECOVERY_PENDING", "execution_attempt_id": attempt}
            self.processed = 0
            self._refresh_versions()
            self.heartbeat()
            done = threading.Event()

            def keep_alive():
                while not done.wait(heartbeat_seconds):
                    self.heartbeat()

            ticker = threading.Thread(target=keep_alive, daemon=True)
            ticker.start()
            try:
                while not self.stopping():
                    ctx = self._claim_next()
                    if ctx is not None:
                        if self.processed:
                            self._refresh_versions()
                        self._execute(ctx)
                        self.processed += 1
                    if once or self.processed == max_tasks:
                        break
                    if ctx is None:
                        time.sleep(poll_seconds)
            finally:
                done.set()
                ticker.join()
                self.heartbeat("STOPPED")
        return {"status": "STOPPED", "worker_id": self.worker_id, "processed": self.processed}

