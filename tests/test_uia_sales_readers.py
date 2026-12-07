"""Synthetic layouts: Mayi field order reused from F2 4c8ce4c fixtures.

Xunmeng/Jincheng are discovery-derived candidate fixtures, NOT real captures.
"""

from dataclasses import asdict
from types import SimpleNamespace

import pytest

from app.adapters.jincheng_windows_scans import JinchengDesktop
from app.adapters.uia_sales import (
    ReadFailure,
    parse_jincheng,
    parse_mayi,
    parse_xunmeng,
)
from app.adapters.windows_sales_readers import SalesReader
from app.adapters.windows_uia_readonly import Node, ReadOnlyDesktop


@pytest.mark.parametrize("message, should_dismiss", [
    ("今日需找质检人员进行人工签到", True),
    ("确定提交订单吗", False),
])
def test_jincheng_only_dismisses_known_attendance_notice(monkeypatch, message, should_dismiss):
    modal = [
        Node(None, 11, label, "TextControl", (80, 100 + i * 40, 140, 120 + i * 40), True)
        for i, label in enumerate(("提示", message, "确定"))
    ]
    snapshots = iter([modal, []])
    monkeypatch.setattr(ReadOnlyDesktop, "nodes", lambda _: next(snapshots))
    port = JinchengDesktop(None, seconds=5)
    port.activated = True
    clicks = []
    monkeypatch.setattr(port, "click_read_only", lambda button: clicks.append(button.name))
    assert port.nodes() == ([] if should_dismiss else modal)
    assert clicks == (["确定"] if should_dismiss else [])


def mayi_tokens():
    return [
        "选择日期",
        "2026-10-04",
        "均价:",
        "4.00",
        "买家:",
        "2",
        "位",
        "数量:",
        "3",
        "扎",
        "金额:",
        "12.00",
        "单号：90001",
        "待付款",
        "货位号：",
        "PRIVATE",
        "A级",
        "合成玫瑰",
        "20枝/扎 60cm",
        "1",
        "扎",
        "￥4.00",
        "A级",
        "合成玫瑰",
        "20枝/扎 60cm",
        "1",
        "扎",
        "￥4.00",
        "下单时间：2026-10-04 15:00:00",
        "数量",
        "2",
        "合计：",
        "￥8.00",
        "没有更多了",
    ]


def xm_tokens(qty="22", *, end=True):
    return [
        "销售统计",
        "今日",
        "合成花材",
        "O级",
        qty,
        "扎",
        *(["没有更多了"] if end else []),
    ]


def test_mayi_preserves_source_date_status_identical_lines_not_customer_or_computed_money():
    page = parse_mayi(mayi_tokens())
    assert page.range_text == "2026-10-04"
    assert page.header_quantity == "3" and page.header_amount == "12.00"
    assert len(page.rows) == 2
    assert all(row.order_status == "待付款" and row.amount is None for row in page.rows)
    assert "PRIVATE" not in str(asdict(page)) and "90001" not in str(asdict(page))
    tokens = mayi_tokens()
    second = tokens.index("A级", tokens.index("A级") + 1)
    del tokens[second:second + 6]
    tokens[tokens.index("待付款")] = "货架号待生成"
    row = parse_mayi(tokens).rows[0]
    assert row.order_status == "货架号待生成" and row.amount == "8.00"
    assert any(x.startswith("下单时间：") for x in row.raw_fields)


def test_platform_statistics_keep_O_unit_spec_and_no_amount():
    xm = parse_xunmeng(xm_tokens())
    assert xm.rows[0].grade == "O级" and xm.rows[0].quantity == "22"
    assert xm.rows[0].amount is None
    jc = parse_jincheng(
        [
            "销售统计",
            "2026-10-06",
            "自营",
            "总扎数",
            "25",
            "合成花材",
            "O级",
            "10支/扎 50CM",
            "22",
            "扎",
        ]
    )
    assert jc.header_quantity == "25" and jc.rows[0].quantity == "22"
    assert jc.rows[0].specification == "10支/扎 50CM"
    assert jc.endpoint == "" and jc.range_text == "2026-10-06"
    labelled = parse_xunmeng(
        ["销售统计", "今日", "销售数量（扎）", "合成", "O级", "22"]
    )
    assert labelled.rows[0].quantity == "22" and labelled.rows[0].unit == "扎"


@pytest.mark.parametrize(
    "token,code",
    [
        ("加载中", "PAGE_LOADING"),
        ("暂无相关权限哦～", "PERMISSION_DENIED"),
        ("请登录", "LOGIN_REQUIRED"),
        ("点击查看", "STARTUP_NOTICE_REQUIRES_OPERATOR"),
    ],
)
def test_loading_permissions_login_do_not_become_zero(token, code):
    with pytest.raises(ReadFailure, match=code):
        parse_xunmeng(["销售统计", "今日", token])


def test_ambiguous_range_and_quantity_remain_unknown():
    page = parse_xunmeng(["销售统计", "今日", "昨日", "合成", "A级", "--", "扎"])
    assert not page.range_confirmed and page.rows[0].quantity is None


class Port:
    def __init__(self, pages):
        self.pages, self.index, self.actions = pages, 0, []

    def activate_once(self):
        self.actions.append("activate")

    def observe(self):
        return self.pages[self.index]

    def click_navigation(self, name, *, allowed):
        assert name in allowed
        self.actions.append(name)

    def scroll_sales(self, *, upward=False):
        self.actions.append("up" if upward else "down")
        if not upward:
            self.index = min(self.index + 1, len(self.pages) - 1)

    def require_selected_channel(self, name):
        assert name == "自营"


def test_reader_stable_current_range_does_not_reopen_time_picker():
    port = Port([xm_tokens()])
    result = SalesReader("xunmeng", port, sleeper=lambda _: None).read("今日")
    assert result["status"] == "SUCCESS"
    assert "今日" not in port.actions


def test_reader_preserves_ambiguous_overlapping_viewports_without_summing():
    port = Port([xm_tokens("22", end=False), xm_tokens("25")])
    result = SalesReader("xunmeng", port, sleeper=lambda _: None).read("今日")
    assert result["status"] == "PARTIAL"
    assert [v["rows"][0]["quantity"] for v in result["viewports"]] == ["22", "25"]
    assert "quantity" not in result
    assert result["viewports"][0]["displayed_rows_totals"] == {"扎": "22"}


def test_explicit_empty_needs_bound_range_and_stability_not_just_missing_rows():
    for tail, accepted in [([], True), (["没有更多了"], True)]:
        reader = SalesReader(
            "xunmeng",
            Port([["销售统计", "今日", "暂无数据", *tail]]),
            sleeper=lambda _: None,
        )
        if accepted:
            assert reader.read("今日")["viewports"][0]["header_quantity"] == "0"
        else:
            with pytest.raises(ReadFailure, match="SALES_FIELDS_UNAVAILABLE"):
                reader.read("今日")
    for tokens in [["销售统计", "今日"], ["销售统计", "暂无数据"]]:
        with pytest.raises(ReadFailure):
            SalesReader("xunmeng", Port([tokens]), sleeper=lambda _: None).read("今日")


def test_observed_jincheng_count_suffix_and_star_quantity_layout():
    tokens = ["销售统计", "2026-10-07", "今日送货(3)", "全部(3)", "自营(3)", "总扎数：3",
              "自", "合成甲", "B级", "*1", "中熟(3度)｜20支/扎｜≥60", "详情",
              "自", "合成乙", "O级", "*2", "中熟(3度)｜10支/扎｜≥50", "详情"]
    page = parse_jincheng(tokens)
    assert page.range_confirmed and page.header_quantity == "3"
    assert [r.quantity for r in page.rows] == ["1", "2"]
    assert all(r.unit == "扎" and r.amount is None for r in page.rows)
    class Control:
        def GetParentControl(self):
            return self
        def GetSelectionItemPattern(self):
            raise AttributeError()
    port = ReadOnlyDesktop(None, "锦成入驻商家")
    nodes = [Node(Control(), 0, "Page-Frame", "DocumentControl", (0, 0, 100, 100), True)]
    nodes += [Node(Control(), 1, text, "TextControl", (0, 0, 100, 100), True) for text in tokens]
    port.nodes = lambda: nodes
    port.require_selected_channel("自营")
    nodes[-6] = Node(Control(), 1, "合", "TextControl", (0, 0, 100, 100), True)
    # Replace the second row's explicit self marker with another channel.
    nodes = [n if n.name != "自" else Node(n.control, n.depth, "合", n.kind, n.rect, n.visible) for n in nodes]
    with pytest.raises(ReadFailure, match="CHANNEL_SELECTION_UNCONFIRMED"):
        port.require_selected_channel("自营")


def test_jincheng_relative_tabs_can_lag_calendar_after_midnight(monkeypatch):
    from datetime import datetime
    from app.adapters import windows_sales_readers

    monkeypatch.setattr(
        windows_sales_readers, "datetime",
        SimpleNamespace(now=lambda tz: datetime(2026, 11, 19, 1, 32, tzinfo=tz)),
    )
    today, tomorrow = (
        [
            "销售统计", "2026-11-18", "今日送货(0)", "明日送货(3)",
            "自营(0)", "总扎数：0", "暂无数据...",
        ],
        [
            "销售统计", "2026-11-19", "今日送货(0)", "明日送货(3)",
            "自营(3)", "总扎数：3", "自", "合成甲", "B级", "*3", "详情",
        ],
    )

    class TabPort(Port):
        def click_navigation(self, name, *, allowed):
            super().click_navigation(name, allowed=allowed)
            if name in {"今日送货", "明日送货"}:
                self.index = int(name == "明日送货")

        def scroll_sales(self, *, upward=False):
            pass

    reader = SalesReader("jincheng", TabPort([today, tomorrow]), sleeper=lambda _: None)
    current = reader.read("今日送货")
    upcoming = reader.read("明日送货")
    assert current["range_text"] == "2026-11-18"
    assert current["endpoint"] == "STABLE_EXPLICIT_EMPTY"
    assert current["viewports"][0]["header_quantity"] == "0"
    assert upcoming["range_text"] == "2026-11-19"
    assert upcoming["adjacent_delivery_date"] == "2026-11-18"


def test_footer_outside_document_is_freshly_located_and_clicked():
    clicks = []
    control = SimpleNamespace(Click=lambda **kw: clicks.append(True))
    nodes = [Node(None, 0, "window", "WindowControl", (0, 0, 500, 1000), True),
             Node(None, 1, "Page-Frame", "DocumentControl", (0, 0, 500, 950), True),
             Node(None, 2, "今日供应", "TextControl", (0, 100, 100, 150), True),
             Node(control, 1, "订单管理", "TextControl", (100, 950, 200, 1000), True)]
    port = ReadOnlyDesktop(None, "蚂蚁花团供应商", sleeper=lambda _: None)
    port.nodes, port.foreground = lambda: nodes, lambda: None
    port.click_navigation("订单管理", allowed={"订单管理"})
    assert clicks == [True]


def test_focus_loss_stops_round_and_never_reactivates():
    sdk = SimpleNamespace(GetForegroundWindow=lambda: 2)
    port = ReadOnlyDesktop(sdk, "synthetic", desktop_check=lambda: None)
    port.window = SimpleNamespace(NativeWindowHandle=1)
    port.activated = True
    with pytest.raises(ReadFailure) as caught:
        port.nodes()
    assert caught.value.code == "FOCUS_CHANGED" and caught.value.stop_round


def test_active_document_excludes_hidden_templates_and_previous_pages():
    def node(depth, name, kind="TextControl", visible=True):
        return Node(None, depth, name, kind, (0, 0, 1, 1), visible)

    nodes = [
        node(0, "window", "WindowControl"),
        node(1, "Page-Frame", "DocumentControl"),
        node(2, "old"),
        node(1, "Page-Frame", "DocumentControl"),
        node(2, "hidden", visible=False),
        node(2, "current"),
    ]
    assert [n.name for n in ReadOnlyDesktop.active(nodes)] == ["current"]


@pytest.mark.parametrize("switched", [True, False])
def test_readonly_desktop_activate_once_uses_foreground_fallback_and_fails_closed(
    monkeypatch, switched
):
    import app.adapters.windows_uia_readonly as ro_mod

    foreground = 200
    calls = []

    class FakeWindow:
        NativeWindowHandle = 300

        def SetActive(self, waitTime=0.1):
            calls.append("SetActive")

        def SetFocus(self):
            calls.append("SetFocus")

    def fake_fallback(handle):
        nonlocal foreground
        calls.append(("fallback", handle))
        if switched:
            foreground = handle
        return switched

    sdk = SimpleNamespace(GetForegroundWindow=lambda: foreground)
    port = ReadOnlyDesktop(sdk, "synthetic", desktop_check=lambda: None, sleeper=lambda _: None)
    port.window = FakeWindow()
    port.nodes = lambda: []
    monkeypatch.setattr(ro_mod, "activate_window_foreground", fake_fallback)

    if switched:
        port.activate_once()
        assert port.activated is True
    else:
        with pytest.raises(ReadFailure) as caught:
            port.activate_once()
        assert caught.value.code == "ACTIVATION_FAILED" and caught.value.stop_round
    assert calls == ["SetActive", "SetFocus", ("fallback", 300)]
