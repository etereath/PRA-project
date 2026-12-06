"""Unit-test the login state machine without loading the ShadowBot xbot runtime."""

from __future__ import annotations

import ast
import copy
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


FLOW_PATH = Path(__file__).resolve().parents[1] / "shadowbot" / "test2" / "vertical_slice_read_price.py"


class SliceError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _load_login_helpers(**overrides):
    source = FLOW_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    wanted = {
        "_normalize_text",
        "_login_config_value",
        "_safe_login_markers",
        "_mayi_login_edit_selector",
        "_find_mayi_login_control",
        "_prepare_mayi_employee_login",
        "_wait_for_manual_login_verification",
        "_attempt_automatic_login",
    }
    nodes = [
        node for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in wanted)
        or (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id.startswith("MAYI_LOGIN_") for target in node.targets)
        )
    ]
    clock = FakeClock()
    phases: list[str] = []

    def write_phase(_request, _result, phase, *_args):
        phases.append(phase)

    namespace = {
        "SliceError": SliceError,
        "TZ_SHANGHAI": timezone(timedelta(hours=8)),
        "datetime": datetime,
        "re": re,
        "time": clock,
        "sleep": clock.sleep,
        "_now_iso": lambda: "2026-07-11T12:00:00+08:00",
        "_write_phase": write_phase,
        "_check_stop_before_submit": lambda _request, _result: None,
        "_collect_ui_state_labels": lambda _window: ["验证码"],
        "_login_page_state": lambda labels: ("VERIFICATION_REQUIRED", labels),
        "_find_element": lambda _window, _selector, _timeout: object(),
        "ELEMENTS": {"product_management": "商品管理"},
        "phases": phases,
        "clock": clock,
    }
    namespace.update(overrides)
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(FLOW_PATH), "exec"), namespace)
    return namespace


def test_single_auto_login_submission_transitions_to_manual_verification_without_secret_output():
    calls: list[tuple[str, str]] = []

    class SubmitElement:
        def click(self) -> None:
            calls.append(("submit", ""))

    class EmployeeModeElement:
        def click(self) -> None:
            calls.append(("employee_mode", ""))

    def find_element(_window, selector, _timeout):
        if selector == "employee":
            return EmployeeModeElement()
        if selector == "account":
            return object()
        if selector == "password":
            return object()
        if selector == "submit":
            return SubmitElement()
        if selector == "商品管理":
            return object()
        raise AssertionError(selector)

    def native_input(_element, value):
        calls.append(("input", value))

    namespace = _load_login_helpers(
        _find_element=find_element,
        _set_login_input_value=native_input,
        _collect_ui_state_labels=lambda _window: ["验证码"],
    )
    result: dict[str, object] = {}
    completed = namespace["_attempt_automatic_login"](
        object(),
        {},
        result,
        1,
        {
            "auto_enabled": True,
            "employee_mode_required": True,
            "employee_mode_selector": "employee",
            "employee_mode_wait_seconds": 0,
            "account_selector": "account",
            "password_selector": "password",
            "submit_selector": "submit",
            "post_submit_wait_seconds": 8,
            "verification_wait_seconds": 300,
        },
        SimpleNamespace(get_login_credentials=lambda: SimpleNamespace(account="seller", password="secret-password")),
        ["登录"],
    )

    assert completed is True
    assert calls.count(("submit", "")) == 1
    assert calls.index(("employee_mode", "")) < calls.index(("input", "seller"))
    assert namespace["phases"] == ["LOGIN_ACCOUNT_PASSWORD_SUBMITTED", "LOGIN_VERIFICATION_REQUIRED"]
    assert "secret-password" not in repr(result)
    assert "seller" not in repr(result)
    assert result["login"]["employee_mode_clicked"] is True
    assert result["login"]["verification_completed"] is True


@pytest.mark.parametrize("case", ["supplier", "employee", "switch_stuck", "duplicate_submit", "role_changed"])
def test_new_mayi_login_requires_unambiguous_employee_mode_and_form(case):
    calls = []
    employee = case not in {"supplier", "switch_stuck"}
    supplier_mode = "当前登录：供应商主账号"
    employee_mode = "当前登录：员工账号"

    def choose_employee():
        nonlocal employee
        calls.append("tab")
        employee = case != "switch_stuck"

    def element(label, click=None):
        return SimpleNamespace(label=label, click=click)

    def find_all(node_name, *, timeout):
        if node_name == "StaticText":
            return [element(employee_mode if employee else supplier_mode), element("员工账号", choose_employee)]
        if node_name == "Edit":
            return [element("请输入登录手机号"), element("请输入登录密码")]
        if node_name == "wx-button":
            submit = element("登录供应商端", lambda: calls.append("submit"))
            return [submit, element("登录供应商端")] if case == "duplicate_submit" else [submit]
        return []

    def captured_password_selector(name):
        assert name == "登录页_密码输入框"
        return SimpleNamespace(value={"path": [
            {"type": "uia", "name": "Document", "selected": True},
            {"type": "uia", "name": "Group", "selected": True},
            {"type": "uia", "name": "Edit", "attributes": [{"name": "index", "value": 2}]},
        ]})

    def build_selector(value):
        document, group, edit = value["path"]
        assert document["selected"] and not group["selected"]
        assert edit == {"type": "uia", "name": "Edit", "selected": True, "attributes": []}
        return edit["name"]

    def get_credentials():
        assert employee
        calls.append("credentials")
        return SimpleNamespace(account="test-phone", password="test-password")

    def native_input(element, value):
        nonlocal employee
        assert employee
        calls.append(element.label)
        if case == "role_changed" and value == "test-password":
            employee = False

    namespace = _load_login_helpers(
        _generic_acc_node_selector=lambda node, _name: node,
        _element_label=lambda element: [element.label],
        _set_login_input_value=native_input,
        package=SimpleNamespace(selector=captured_password_selector),
        Selector=build_selector,
        copy=copy,
        uuid=uuid,
    )
    result = {}
    args = (
        SimpleNamespace(find_all=find_all), {}, result, 1, {},
        SimpleNamespace(get_login_credentials=get_credentials),
        [employee_mode if employee else supplier_mode, "登录供应商端"],
    )

    if case in {"switch_stuck", "duplicate_submit", "role_changed"}:
        with pytest.raises(SliceError) as failure:
            namespace["_attempt_automatic_login"](*args)
        assert failure.value.code == "LOGIN_AUTOFILL_FAILED"
        assert calls == {
            "switch_stuck": ["tab"],
            "duplicate_submit": [],
            "role_changed": ["credentials", "请输入登录手机号", "请输入登录密码"],
        }[case]
        assert namespace["phases"] == []
    else:
        assert namespace["_attempt_automatic_login"](*args) is True
        expected = ["credentials", "请输入登录手机号", "请输入登录密码", "submit"]
        assert calls == (["tab", *expected] if case == "supplier" else expected)
        assert namespace["phases"] == ["LOGIN_ACCOUNT_PASSWORD_SUBMITTED", "LOGIN_VERIFICATION_REQUIRED"]
        assert result["login"].get("employee_mode_clicked", False) == (case == "supplier")
        assert result["login"]["verification_completed"] is True
    assert "test-phone" not in repr(result)
    assert "test-password" not in repr(result)


def test_provider_error_code_crosses_login_boundary_only_when_allowlisted():
    class ProviderFailure(Exception):
        def __init__(self, error_code: str) -> None:
            super().__init__("secret provider detail must not cross the boundary")
            self.error_code = error_code

    config = {
        "auto_enabled": True,
        "employee_mode_required": False,
        "account_selector": "account",
        "password_selector": "password",
        "submit_selector": "submit",
        "post_submit_wait_seconds": 1,
        "verification_wait_seconds": 1,
    }

    def failing_provider(code: str):
        def get_login_credentials():
            raise ProviderFailure(code)

        return SimpleNamespace(get_login_credentials=get_login_credentials)

    for code, expected in (
        ("CREDENTIAL_NOT_FOUND", "CREDENTIAL_NOT_FOUND"),
        ("UNSAFE_PROVIDER_DETAIL", None),
    ):
        namespace = _load_login_helpers()
        result: dict[str, object] = {}
        try:
            namespace["_attempt_automatic_login"](
                object(), {}, result, 1, config, failing_provider(code), ["登录"]
            )
        except SliceError as exc:
            assert exc.code == "LOGIN_CREDENTIALS_UNAVAILABLE"
        else:
            raise AssertionError("expected provider failure")
        if expected is None:
            assert "provider_error_code" not in result
        else:
            assert result["provider_error_code"] == expected
        assert "secret provider detail" not in repr(result)


def test_unresolved_post_submit_login_state_uses_manual_verification_not_credential_rejection():
    class SubmitElement:
        def click(self) -> None:
            return None

    def find_element(_window, selector, _timeout):
        if selector == "submit":
            return SubmitElement()
        if selector == "商品管理":
            raise SliceError("ELEMENT_NOT_FOUND", "still waiting")
        return object()

    namespace = _load_login_helpers(
        _find_element=find_element,
        _set_login_input_value=lambda _element, _value: None,
        _collect_ui_state_labels=lambda _window: ["请输入您的账号", "请输入您的密码"],
        _login_page_state=lambda _labels: ("ACCOUNT_PASSWORD", ["请输入您的账号"]),
    )
    try:
        namespace["_attempt_automatic_login"](
            object(),
            {},
            {},
            1,
            {
                "auto_enabled": True,
                "employee_mode_required": False,
                "account_selector": "account",
                "password_selector": "password",
                "submit_selector": "submit",
                "post_submit_wait_seconds": 1,
                "verification_wait_seconds": 1,
            },
            SimpleNamespace(get_login_credentials=lambda: SimpleNamespace(account="seller", password="secret-password")),
            ["登录"],
        )
    except SliceError as exc:
        assert exc.code == "LOGIN_VERIFICATION_TIMEOUT"
    else:
        raise AssertionError("expected manual verification timeout")
    assert namespace["phases"] == ["LOGIN_ACCOUNT_PASSWORD_SUBMITTED", "LOGIN_VERIFICATION_REQUIRED"]


def test_manual_verification_timeout_and_stop_are_safe_pre_submit_failures():
    def no_product(*_args):
        raise SliceError("ELEMENT_NOT_FOUND", "not yet logged in")

    timeout = _load_login_helpers(_find_element=no_product)
    timeout["clock"].now = 10.0
    try:
        timeout["_wait_for_manual_login_verification"](
            object(), {}, {}, 1, {"verification_wait_seconds": 1}, ["验证码"]
        )
    except SliceError as exc:
        assert exc.code == "LOGIN_VERIFICATION_TIMEOUT"
        assert exc.retryable is False
    else:
        raise AssertionError("expected timeout")
    assert timeout["phases"] == ["LOGIN_VERIFICATION_REQUIRED"]

    stop = _load_login_helpers(
        _find_element=no_product,
        _check_stop_before_submit=lambda _request, _result: (_ for _ in ()).throw(
            SliceError("WORKER_STOP_REQUESTED", "stop requested", True)
        ),
    )
    try:
        stop["_wait_for_manual_login_verification"](
            object(), {}, {}, 1, {"verification_wait_seconds": 300}, ["验证码"]
        )
    except SliceError as exc:
        assert exc.code == "WORKER_STOP_REQUESTED"
        assert exc.retryable is True
    else:
        raise AssertionError("expected stop")
    assert stop["phases"] == ["LOGIN_VERIFICATION_REQUIRED"]


def test_manual_verification_accepts_homepage_that_appears_at_deadline():
    calls = {"product_management": 0}

    def product_after_deadline(_window, _selector, _timeout):
        calls["product_management"] += 1
        if calls["product_management"] == 1:
            raise SliceError("ELEMENT_NOT_FOUND", "still waiting")
        return object()

    namespace = _load_login_helpers(_find_element=product_after_deadline)
    result: dict[str, object] = {}
    completed = namespace["_wait_for_manual_login_verification"](
        object(), {}, result, 1, {"verification_wait_seconds": 1}, ["验证码"]
    )

    assert completed is True
    assert calls["product_management"] == 2
    assert result["login"]["verification_completed"] is True
