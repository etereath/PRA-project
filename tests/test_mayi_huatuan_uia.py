from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json

import pytest

from app.adapters.mayi_huatuan_order import (
    MayiHuatuanOrderReadOnlyAdapter,
    MAYI_HUATUAN_PLATFORM,
    OrderReadOnlyRequest,
)
from app.adapters.mayi_huatuan_uia import (
    MayiHuatuanOrderUiaScan,
    MayiHuatuanOrderUiaReader,
    MayiHuatuanCurrentSalesUiaReader,
    FROZEN_SALES_DATE_SHA256,
    current_sales_uia_phase,
    OrderUiaSnapshot,
    UiaReadError,
    parse_frozen_uia_page,
)
from app.services.operational_time import OperationalTimeService


DAY = date(2026, 10, 4)
NOW = datetime(2026, 10, 4, 12, tzinfo=timezone.utc)


def test_uia_windows_precise_clock_preserves_utc_epoch_and_default_reader_clock(monkeypatch):
    from types import SimpleNamespace
    from app.adapters import mayi_huatuan_uia as module

    expected = datetime(2026, 10, 3, 16, 0, 0, 123456, tzinfo=timezone.utc)
    delta = expected - datetime(1601, 1, 1, tzinfo=timezone.utc)
    ticks = ((delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds) * 10 + 9
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(module, "_windows_filetime_reader", lambda: lambda: ticks)
    assert module.uia_utc_now() == expected
    assert MayiHuatuanCurrentSalesUiaReader(object()).clock() == expected


@pytest.mark.parametrize("fault", ["BEFORE_START", "FUTURE", "REPEATED"])
def test_uia_list_rejects_invalid_snapshot_times_with_precise_clock(fault):
    class Port(ScriptedProductPort):
        def observe_today_supply_page(self):
            view = super().observe_product_page()
            at = self.initial if fault == "REPEATED" else self.now + timedelta(seconds=1) if fault == "FUTURE" else self.initial - timedelta(seconds=1)
            return replace(view, observed_at=at)

    port = Port(now=NOW - timedelta(hours=8))
    port.initial = port.now
    with pytest.raises(UiaReadError, match=f"^UIA_READER_SNAPSHOT_STALE_{fault}$"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())


def _tree(tokens, *, background=(), picker=False):
    lines = ["Window: synthetic", "0 窗口", "\t1 文档 AppIndex"]
    if background:
        lines += ["\t\t2 文档 Page-Frame Value: synthetic"]
        lines += [f"\t\t\t{i + 3} 文本 {text}" for i, text in enumerate(background)]
    lines += ["\t\t100 文档 Page-Frame Value: synthetic"]
    lines += [f"\t\t\t{i + 101} 文本 {text}" for i, text in enumerate(tokens)]
    if picker:
        lines += ["\t\t900 文本 选择器"]
    lines += ["Document text: ```", *background, *tokens, "```"]
    return "\n".join(lines)


def _product_tokens(page, *, day=DAY, qty="3", price="12.00", tail=True, coverage=True):
    tokens = ["今日供应商品列表" if page == "today" else "上架中" if page == "online" else "待上架"]
    if page == "today":
        tokens += ["选择日期", day.isoformat()]
        if coverage:
            tokens += ["统计起点", (datetime.combine(day - timedelta(days=1), datetime.min.time(), timezone.utc)
                                    + timedelta(hours=10)).isoformat()]
        tokens += ["合计", qty, "扎"]
    tokens += ["商品名称", "等级", "规格", "单位", "销售数量" if page == "today" else "可售量"]
    if page != "today":
        tokens += ["售价"]
    tokens += ["合成玫瑰甲", "A级", "20枝/扎", "扎", qty]
    if page != "today":
        tokens += [price]
    if tail:
        tokens += ["没有更多了"]
    return tokens


def _native_parent_hash(context):
    bound = {key: context[key] for key in ("selected_date", "total_quantity", "unit")}
    return hashlib.sha256(json.dumps(bound, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _native_snapshot(page, *, now=NOW - timedelta(hours=8), tail=True, name="合成玫瑰甲", grade="B级", qty="7", price="9.50"):
    context = {"page": page, "observed_at": now.isoformat()}
    if page == "today":
        context.update(layout="mayi-native-supply-v1", selected_date=DAY.isoformat(),
                       total_quantity=qty, unit="扎")
        context["parent_content_sha256"] = _native_parent_hash(context)
        tokens = ["花材信息", "合计", "待入位", grade, name, "20枝/扎", "(3度)中熟", "60cm", qty, "2"]
    else:
        context.update(layout="mayi-native-listing-v1", search_empty=True)
        tokens = ["商品名称搜索", "上架中", "待上架", "审核中", "未通过", "排序", "筛选", "等级", "批量操作", "添加商品",
                  grade, name, "\ue600", "合成颜色", "20枝/扎", "已售 999", "库存", qty,
                  "价格：" if page == "online" else "价格"]
        if page == "online":
            tokens += ["第1名"]
        tokens += [price, "编辑", "下架" if page == "online" else "上架"]
    if tail:
        tokens += ["没有更多了"]
    if page != "today":
        tokens += ["首页", "商品管理", "1", "订单管理", "我的收益"]
    return OrderUiaSnapshot(_tree(tokens), now, context)


def test_uia_native_supply_binds_parent_date_and_owner_confirmed_evening_coverage():
    from app.adapters.mayi_huatuan_uia import parse_product_list, TODAY_SUPPLY_SALES_SEMANTICS, _uia_digest
    page = parse_product_list(_native_snapshot("today"), page="today", target=DAY)
    assert page.selected_date == DAY and page.total_quantity == 7
    assert page.rows[0].quantity == 7 and page.rows[0].specification == "20枝/扎 (3度)中熟 60cm"
    start = datetime(2026, 10, 3, 10, tzinfo=timezone.utc)
    assert page.coverage_started_at == start
    capture = page.sales_capture()
    assert capture.rows[0].quantity == 7 and capture.date_basis == "OWNER_CONFIRMED_SALES_DAY"
    assert capture.date_evidence_sha256 == _uia_digest({
        "selected_date": DAY.isoformat(), "coverage_started_at": page.coverage_started_at.isoformat(),
        "unit": "扎", "sales_semantics": TODAY_SUPPLY_SALES_SEMANTICS})
    # Old persisted captures do not silently gain coverage from the new rule.
    with pytest.raises(UiaReadError, match="COVERAGE_UNPROVEN"):
        replace(page, coverage_started_at=None).sales_capture()


def test_uia_native_light_preserves_missing_specification_and_rejects_parent_total_drift():
    today, online = _native_snapshot("today"), _native_snapshot("online", qty="40")
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"today": [today] * 4, "online": [online] * 4})
    scan = port.reader().read_light_scan_read_only(_read_request())
    assert scan.first.total_quantity == 7 and scan.second.rows[0].quantity == 40
    assert scan.associations()[0]["relation"] == "MISSING_OR_AMBIGUOUS"
    bad = replace(today, source_context={**today.source_context, "total_quantity": "8"})
    bad.source_context["parent_content_sha256"] = _native_parent_hash(bad.source_context)
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"today": [bad] * 30})
    with pytest.raises(UiaReadError, match="TOTAL_MISMATCH"):
        port.reader().read_light_scan_read_only(_read_request())
    assert port.opened == [("today", DAY)]


@pytest.mark.parametrize("fault", ["missing", "old_date", "stale", "unit", "hash", "digest_mismatch"])
def test_uia_native_supply_rejects_unbound_or_invalid_parent_evidence(fault):
    from app.adapters.mayi_huatuan_uia import parse_product_list
    snapshot = _native_snapshot("today")
    context = dict(snapshot.source_context)
    if fault == "old_date":
        context["selected_date"] = (DAY - timedelta(days=1)).isoformat()
    elif fault == "stale":
        context["observed_at"] = (snapshot.observed_at - timedelta(seconds=121)).isoformat()
    elif fault == "unit":
        context["unit"] = "枝"
    elif fault == "hash":
        context["parent_content_sha256"] = ""
    elif fault == "digest_mismatch":
        context["parent_content_sha256"] = "a" * 64
    with pytest.raises(UiaReadError):
        parse_product_list(replace(snapshot, source_context=None if fault == "missing" else context), page="today", target=DAY)


@pytest.mark.parametrize("page,grade", [("online", "B级"), ("waiting", "E级"), ("waiting", "O级")])
def test_uia_native_listing_reads_direct_fields_and_keeps_observed_grades(page, grade):
    from app.adapters.mayi_huatuan_uia import parse_product_list
    result = parse_product_list(_native_snapshot(page, grade=grade, qty="40"), page=page)
    assert result.rows[0].quantity == 40 and result.rows[0].price == Decimal("9.50")
    assert result.rows[0].grade == grade and result.rows[0].specification == "20枝/扎"
    assert result.end_marker == "NO_MORE"
    opposite = "waiting" if page == "online" else "online"
    context = {**_native_snapshot(page).source_context, "page": opposite}
    with pytest.raises(UiaReadError, match="SCOPE_MISMATCH"):
        parse_product_list(replace(_native_snapshot(page), source_context=context), page=opposite)


@pytest.mark.parametrize("coverage_label", [True, False])
def test_uia_today_supply_complete_rows_and_coverage_replace_evening_without_orders(coverage_label):
    tokens = _tree(_product_tokens("today", coverage=coverage_label))
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"today": [tokens] * 4})  # local noon
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert capture.platform_trade_date == DAY and sum(row.quantity for row in capture.rows) == 3
    assert capture.date_basis == "OWNER_CONFIRMED_SALES_DAY" and capture.unit == "扎"
    assert port.opened == [("today", DAY)]


@pytest.mark.parametrize("fault", ["old_date", "coverage", "total", "duplicate", "unit", "tail"])
def test_uia_today_supply_unqualified_rows_never_become_zero_or_orders(fault):
    tokens = _product_tokens("today")
    if fault == "old_date":
        tokens[2] = (DAY - timedelta(days=1)).isoformat()
    elif fault == "coverage":
        tokens[tokens.index("统计起点") + 1] = datetime.combine(DAY, datetime.min.time(), timezone.utc).isoformat()
    elif fault == "total":
        tokens[tokens.index("合计") + 1] = "4"
    elif fault == "duplicate":
        tokens[-1:-1] = tokens[-6:-1]
    elif fault == "unit":
        tokens[tokens.index("合计") + 2] = "枝"
    elif fault == "tail":
        tokens.pop()
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"today": [_tree(tokens)] * 30})
    with pytest.raises(UiaReadError):
        port.reader(max_seconds=3, max_scrolls=0).read_current_trade_day_sales_read_only(_read_request())
    assert port.opened == [("today", DAY)] and DAY not in port.opened


def test_uia_light_direct_price_and_inventory_have_separate_sales_scope():
    today = _product_tokens("today", qty="7")
    online = _product_tokens("online", qty="40", price="9.50")
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"today": [_tree(today)] * 4, "online": [_tree(online)] * 4})
    scan = port.reader().read_light_scan_read_only(_read_request())
    assert scan.first.rows[0].quantity == 7 and scan.second.rows[0].quantity == 40
    assert scan.second.rows[0].price == Decimal("9.50") and scan.first.rows[0].price is None
    assert scan.associations()[0]["relation"] == "MATCHED"
    assert scan.first.scan_completed_at <= scan.second.scan_started_at
    assert port.opened == [("today", DAY), "online"]


def test_uia_light_preserves_different_ranges_and_never_infers_offline():
    online = _product_tokens("online")
    online[-7] = "合成玫瑰乙"
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"online": [_tree(online)] * 4})
    scan = port.reader().read_light_scan_read_only(_read_request())
    assert scan.associations()[0]["relation"] == "MISSING_OR_AMBIGUOUS"
    assert len(scan.first.rows) == 1 and scan.first.sales_capture().rows[0].quantity == 3


@pytest.mark.parametrize("change", ["within_page", "after_page"])
def test_uia_light_employee_price_change_keeps_as_of_without_another_tour(change):
    old, new = _tree(_product_tokens("online", price="12.00")), _tree(_product_tokens("online", price="11.50"))
    views = [old, new, new] if change == "within_page" else [old] * 2 + [new] * 4
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"online": views})
    scan = port.reader().read_light_scan_read_only(_read_request())
    assert scan.second.rows[0].price == Decimal("11.50" if change == "within_page" else "12.00")
    assert scan.second.rows[0].observed_at == scan.second.scan_completed_at
    assert port.opened == [("today", DAY), "online"]


@pytest.mark.parametrize("fault", [None, "online_tail", "waiting_tail", "online_changed"])
def test_uia_full_scan_shares_online_reader_and_requires_waiting_tail(fault):
    views = {}
    if fault and fault.endswith("_tail"):
        page = fault.removesuffix("_tail")
        views[page] = [_tree(_product_tokens(page, tail=False))] * 4
    elif fault == "online_changed":
        views["online"] = [_tree(_product_tokens("online", price=price))
                           for price in ("12.00", "11.50", "11.50")]
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views=views)
    if fault and fault.endswith("_tail"):
        with pytest.raises(UiaReadError, match="^UIA_LIST_INCOMPLETE$"):
            port.reader(max_scrolls=0).read_listing_status_read_only(_read_request())
        assert port.opened == (["online"] if fault == "online_tail" else ["online", "waiting"])
        return
    scan = port.reader().read_listing_status_read_only(_read_request())
    assert scan.full and (scan.first.page, scan.second.page) == ("online", "waiting")
    assert port.opened == ["online", "waiting"]
    assert scan.first.end_marker == scan.second.end_marker == "NO_MORE"
    assert scan.scan_started_at <= scan.first.scan_started_at <= scan.first.scan_completed_at
    assert scan.first.scan_completed_at <= scan.second.scan_started_at <= scan.second.scan_completed_at <= scan.scan_completed_at
    assert scan.first.rows[0].price == Decimal("11.50" if fault == "online_changed" else "12.00")


def test_uia_sky_stdio_bound_utf8_response_and_claim_heartbeat():
    import io
    import queue
    from app.adapters.mayi_huatuan_sky_stdio import SkyStdioPort

    replies = queue.Queue()
    class Input:
        def __iter__(self):
            while (line := replies.get()) is not None:
                yield line
    class Output(io.StringIO):
        error_code = None
        def write(self, value):
            request = json.loads(value.removeprefix("PRA_SKY_REQUEST "))
            response = {"id": request["id"], "ok": True, "value": {
                "tree": _tree(_product_tokens("online")), "observed_at": NOW.isoformat()}}
            if self.error_code is not None:
                response = {"id": request["id"], "ok": False, "error_code": self.error_code}
            replies.put(json.dumps(response, ensure_ascii=False) + "\n")
            return super().write(value)
    output = Output()
    port = SkyStdioPort(input_stream=Input(), output_stream=output)
    beats = []
    port.set_wait_callback(lambda: beats.append(True) or True)
    try:
        snapshot = port.observe_listing_page()
        assert snapshot.observed_at == NOW and "合成玫瑰甲" in snapshot.tree and beats
        request = json.loads(output.getvalue().removeprefix("PRA_SKY_REQUEST "))
        assert request["operation"] == "observe_listing_page" and request["parameters"] == {}
        output.error_code = "SKY_ORDER_SEARCH_NOT_EMPTY"
        with pytest.raises(UiaReadError, match="^SKY_ORDER_SEARCH_NOT_EMPTY$"):
            port.observe_listing_page()
        output.error_code = "private value or URI"
        with pytest.raises(UiaReadError, match="^SKY_READ_ONLY_OPERATION_FAILED$"):
            port.observe_listing_page()
    finally:
        replies.put(None)


def test_uia_public_sky_port_uses_fresh_returned_window_and_denies_writes():
    import os
    from pathlib import Path
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node runtime unavailable")
    module = (Path(__file__).resolve().parents[1] / "scripts/mayi_huatuan_sky_port.mjs").as_uri()
    script = f"""
      import {{createMayiSkyPort}} from {json.dumps(module)};
      const window = {{id:1,app:'synthetic',title:'蚂蚁花团供应商'}};
      let captures=0, inputs=0, activations=0, geometryMissing=false, latest;
      const sky={{list_windows:async()=>[window], get_window_state:async args=>{{
        if(args.window!==window || args.include_text!==true) throw Error('scope');
        captures++;
        const screenshots=args.include_screenshot && !geometryMissing ? [{{id:'geometry-'+captures}}] : [];
        latest={{window,screenshots,accessibility:{{tree:'0 窗口\\n\\t1 文档 Page-Frame Value: synthetic\\n\\t\\t2 文本 今日供应\\n\\t\\t3 文本 欢迎使用蚂蚁花团供应商端\\n\\t\\t'+(captures+10)+' 文本 明日备货'}}}};
        return latest;
      }}, activate_window:async args=>{{if(args.window!==window) throw Error('scope'); activations++;}},
      click:async args=>{{
        if(args.window!==latest.window || args.screenshotId!==latest.screenshots[0]?.id ||
           !args.screenshotId || args.element_index!==captures+10) throw Error('coordinate input geometry is unavailable');
        inputs++;
      }}}};
      const port=createMayiSkyPort(sky);
      const request={{operation:'observe_home_page',parameters:{{}},expires_at:new Date(Date.now()+30000).toISOString()}};
      const result=await port.execute(request);
      let denied=false;
      try{{await port.execute({{...request,operation:'update_price'}})}}catch{{denied=true}}
      if(captures!==1 || inputs!==0 || !denied || !result.tree.includes('今日供应')) throw Error('contract');
      await port.execute({{...request,operation:'open_frozen_sales_read_only'}});
      if(captures!==5 || inputs!==1 || activations!==1 || latest.screenshots.length) throw Error('geometry contract');
      geometryMissing=true;
      let geometryDenied=false;
      try{{await port.execute({{...request,operation:'open_frozen_sales_read_only'}})}}
      catch(error){{geometryDenied=error.message==='SKY_INPUT_GEOMETRY_UNAVAILABLE';}}
      if(!geometryDenied || inputs!==1 || activations!==2) throw Error('missing geometry must stop before input');
      {{
        let employee=false, authenticated=false, credentialCalls=0, submissions=0, pendingReads=0;
        let account='', password='', previousAccount='', previousPassword='';
        const credential={{account:'synthetic-user',password:'synthetic-password'}};
        const loginSky={{list_windows:async()=>[window],activate_window:async()=>{{}},
          get_window_state:async args=>{{
            if(args.include_screenshot && (account || password)) throw Error('filled credential screenshot');
            let shownAccount=account, shownPassword=password;
            if(pendingReads>0){{shownAccount=previousAccount;shownPassword=previousPassword;pendingReads--;}}
            const body=authenticated?'\\t\\t2 文本 今日供应\\n\\t\\t3 文本 明日备货\\n\\t\\t4 文本 欢迎使用蚂蚁花团供应商端':
              '\\t\\t2 文本 '+(employee?'欢迎使用蚂蚁花团供应商员工端':'欢迎使用蚂蚁花团供应商端')+
              '\\n\\t\\t5 编辑 (settable, string) Value: '+(shownAccount||'请输入您的账号')+
              '\\n\\t\\t\\t6 编辑 (settable, string)'+(shownAccount?' Value: '+shownAccount:'')+
              '\\n\\t\\t8 编辑 (settable, string) Value: '+(shownPassword?'******':'请输入您的密码')+
              '\\n\\t\\t\\t9 编辑 (settable, string)'+(shownPassword?' Value: ******':'')+
              '\\n\\t\\t11 按钮 登录\\n\\t\\t12 文本 员工';
            return {{window,screenshots:args.include_screenshot?[{{id:'blank-form'}}]:[],accessibility:{{tree:'0 窗口\\n\\t1 文档 Page-Frame Value: synthetic\\n'+body}}}};
          }},
          set_value:async args=>{{
            previousAccount=account;previousPassword=password;pendingReads=1;
            if(args.element_index===6)account=args.value;
            else if(args.element_index===9)password=args.value;
            else throw Error('outer placeholder is not input');
          }},
          click:async args=>{{
            if(args.element_index===12)employee=true;
            else if(args.element_index===11){{
              submissions++;if(!employee || account!=='synthetic-user' || password!=='synthetic-password')throw Error('invalid login');
              authenticated=true;
            }}else throw Error('unapproved input');
          }}}};
        const loginPort=createMayiSkyPort(loginSky,{{credentials:async()=>{{credentialCalls++;return credential;}}}});
        await loginPort.execute({{...request,operation:'open_home_read_only'}});
        await loginPort.execute({{...request,operation:'open_home_read_only'}});
        if(submissions!==1 || credentialCalls!==1 || credential.account!=='' || credential.password!=='')throw Error('single private login contract');
        authenticated=false;
        let expiryStopped=false;
        try{{await loginPort.execute({{...request,operation:'open_home_read_only'}})}}
        catch(error){{expiryStopped=error.message==='SKY_LOGIN_REQUIRED';}}
        if(!expiryStopped || submissions!==1 || credentialCalls!==1)throw Error('second expiry must not submit again');
      }}
      {{
        let page='frozen', loading=0, dirtySearch=false, returnClicks=0, scrolls=0, resetScrolls=0, capture;
        const home='0 窗口\\n\\t1 文档 Page-Frame Value: synthetic\\n\\t\\t2 文本 今日供应\\n\\t\\t3 文本 明日备货\\n\\t\\t4 文本 订单管理';
        const order=()=>'0 窗口\\n\\t1 文档 Page-Frame Value: synthetic\\n\\t\\t5 编辑 (settable, string) Value: 订单号搜索\\n\\t\\t\\t6 编辑 (settable, string)'+
          (dirtySearch?' Value: synthetic-order':'')+'\\n\\t\\t7 文本 订单号搜索\\n\\t\\t8 文本 选择日期\\n\\t\\t9 文本 2026-10-10\\n\\t\\t10 文本 首页\\n\\t\\t11 文本 单号：90001';
        const nativeSky={{list_windows:async()=>[window],activate_window:async()=>{{}},get_window_state:async args=>{{
          if(page==='loading' && loading--===0)page='orders';
          let tree=page==='home'?home:page==='frozen'?home+'\\n\\t20 组\\n\\t\\t21 图形\\n\\t22 文本 明日备货\\n\\t23 文档 Page-Frame Value: synthetic\\n\\t\\t24 文本 商品名称\\n\\t\\t25 文本 汇总数量\\n\\t\\t26 文本 金额':
            page==='loading'?'0 窗口\\n\\t1 文档 Page-Frame Value: synthetic\\n\\t\\t2 文本 加载中':
            page==='picker'?order()+'\\n\\t80 文本 选择器\\n\\t81 文本 2026年\\n\\t82 文本 10月\\n\\t83 文本 10日\\n\\t84 文本 确认':order();
          capture={{window,accessibility:{{tree}},screenshots:args.include_screenshot?[{{id:'native-geometry',width:1000,height:800}}]:[]}};
          return capture;
        }},click:async args=>{{
          if(args.screenshotId!==capture.screenshots[0]?.id)throw Error('fresh geometry required');
          if(page==='frozen' && args.element_index===21){{returnClicks++;page='home';}}
          else if(page==='home' && args.element_index===4){{page='loading';loading=1;}}
          else if(page==='orders' && args.element_index===9)page='picker';
          else if(page==='orders' && args.element_index===10)page='home';
          else if(page==='picker' && args.element_index===84)page='orders';
          else if(page!=='picker' || ![81,82,83].includes(args.element_index))throw Error('unapproved input');
        }},scroll:async args=>{{
          if(args.screenshotId!==capture.screenshots[0]?.id || args.x!==500 || args.y!==480 || ![240,-2400].includes(args.scrollY))throw Error('list scroll geometry');
          if(args.scrollY<0)resetScrolls++;else scrolls++;
        }}}};
        const nativePort=createMayiSkyPort(nativeSky);
        await nativePort.execute({{...request,operation:'open_order_date_read_only',parameters:{{target:'2026-10-10'}}}});
        await nativePort.execute({{...request,operation:'scroll_orders_read_only'}});
        if(returnClicks!==1 || scrolls!==1 || resetScrolls!==2)throw Error('native return and order start/scroll contract');
        dirtySearch=true;
        let searchDenied=false;
        try{{await nativePort.execute({{...request,operation:'open_order_date_read_only',parameters:{{target:'2026-10-10'}}}})}}
        catch(error){{searchDenied=error.message==='SKY_ORDER_SEARCH_NOT_EMPTY';}}
        if(!searchDenied || resetScrolls!==2)throw Error('filtered order must be rejected before reset');
      }}
      {{
        let page='home', capture, wrongDate=false, missingParent=false, duplicateParent=false;
        let returnInputs=0, geometryWidth=562, unknownReturn=false;
        const home='0 窗口\\n\\t1 文档 Page-Frame Value: synthetic\\n\\t\\t2 文本 今日供应\\n\\t\\t3 文本 明日备货';
        const parent=()=>missingParent?'':
          '\\n\\t20 文档 Page-Frame Value: synthetic\\n\\t\\t21 文本 \\ue668\\n\\t\\t22 文本 '+(wrongDate?'2026-10-11':'2026-10-10')+
          '\\n\\t\\t23 文本 销售量(扎)\\n\\t\\t24 文本 '+(page==='list'?'7':'8')+'\\n\\t\\t25 文本 商品列表';
        const list='\\n\\t40 文档 Page-Frame Value: synthetic\\n\\t\\t41 文本 花材信息\\n\\t\\t42 文本 合计\\n\\t\\t43 文本 待入位'+
          '\\n\\t\\t44 文本 B级\\n\\t\\t45 文本 合成玫瑰甲\\n\\t\\t46 文本 20枝/扎\\n\\t\\t47 文本 (3度)中熟'+
          '\\n\\t\\t48 文本 60cm\\n\\t\\t49 文本 7\\n\\t\\t50 文本 0\\n\\t\\t51 文本 没有更多了';
        const supplySky={{list_windows:async()=>[window],activate_window:async()=>{{}},get_window_state:async args=>{{
          let tree=home+(page==='home'?'':parent());
          if(page==='picker')tree+='\\n\\t80 文本 选择器\\n\\t81 文本 2026年\\n\\t82 文本 10月\\n\\t83 文本 10日\\n\\t84 文本 确认';
          if(page==='list')tree+=(duplicateParent?parent().replace('20 文档','30 文档'):'')+
            '\\n\\t36 组\\n\\t\\t37 图形\\n\\t38 文本 '+(unknownReturn?'未知页':'供应列表')+list;
          capture={{window,accessibility:{{tree}},screenshots:args.include_screenshot?[{{id:'supply-geometry',width:geometryWidth,height:1054}}]:[]}};
          return capture;
        }},click:async args=>{{
          if(args.screenshotId!==capture.screenshots[0]?.id)throw Error('supply fresh geometry');
          if(page==='list'&&args.x===30&&args.y===56){{returnInputs++;page='today';}}
          else if(page==='today'&&args.element_index===21)page='home';
          else if(page==='home'&&args.element_index===2)page='today';
          else if(page==='today'&&args.element_index===22)page='picker';
          else if(page==='picker'&&args.element_index===84)page='today';
          else if(page==='today'&&args.element_index===25)page='list';
          else if(page!=='picker'||![81,82,83].includes(args.element_index))throw Error('supply unexpected input');
        }}}};
        const supplyPort=createMayiSkyPort(supplySky);
        await supplyPort.execute({{...request,operation:'open_today_supply_read_only',parameters:{{target:'2026-10-10'}}}});
        const refreshed=await supplyPort.execute({{...request,operation:'observe_today_supply_page'}});
        if(refreshed.source_context.total_quantity!=='7'||refreshed.source_context.observed_at!==refreshed.observed_at)throw Error('parent must refresh with each list capture');
        for(const fault of ['wrong_date','missing_parent','duplicate_parent']){{
          wrongDate=fault==='wrong_date';missingParent=fault==='missing_parent';duplicateParent=fault==='duplicate_parent';
          let denied=false;
          try{{await supplyPort.execute({{...request,operation:'observe_today_supply_page'}})}}
          catch(error){{denied=error.message===(wrongDate?'SKY_SELECTED_DATE_MISMATCH':'SKY_SUPPLY_SUMMARY_UNAVAILABLE');}}
          if(!denied)throw Error('parent fault must not reuse old context');
        }}
        wrongDate=missingParent=duplicateParent=false;
        geometryWidth=561;
        let geometryStopped=false;
        try{{await supplyPort.execute({{...request,operation:'open_home_read_only'}})}}
        catch(error){{geometryStopped=error.message==='SKY_INPUT_GEOMETRY_UNAVAILABLE';}}
        if(!geometryStopped||returnInputs!==0)throw Error('unobserved return geometry must stop before input');
        geometryWidth=562;unknownReturn=true;
        let scopeStopped=false;
        try{{await supplyPort.execute({{...request,operation:'open_home_read_only'}})}}
        catch(error){{scopeStopped=error.message==='SKY_HOME_NAVIGATION_UNSUPPORTED';}}
        if(!scopeStopped||returnInputs!==0)throw Error('unknown header must not use the return point');
        unknownReturn=false;
        await supplyPort.execute({{...request,operation:'open_home_read_only'}});
        if(page!=='home'||returnInputs!==1)throw Error('native supply return must finish at home');
      }}
      console.log('SUPPORTED_SKY_MOCK_CONTRACT_OK');
    """
    result = subprocess.run([node, "--input-type=module", "-e", script], encoding="utf-8", errors="replace",
                            capture_output=True, check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert result.stdout.strip() == "SUPPORTED_SKY_MOCK_CONTRACT_OK"


def test_uia_list_keeps_each_rows_actual_time_across_overlapping_screens():
    first = _product_tokens("online", tail=False)
    overlap = ["合成玫瑰乙", "B级", "20枝/扎", "扎", "4", "9.00"]
    first += overlap
    second = first[:7] + overlap + ["合成玫瑰丙", "C级", "20枝/扎", "扎", "5", "8.00", "没有更多了"]
    port = ScriptedProductPort(now=NOW - timedelta(hours=8), views={"online": [_tree(first)] * 2 + [_tree(second)] * 2})
    page = port.reader()._read_list("online")
    assert len(page.rows) == 3 and port.scrolls == 1
    assert page.rows[0].observed_at < page.rows[1].observed_at == page.scan_completed_at
    assert page.rows[0].quantity == 3 and page.rows[1].quantity == 4


def _header(qty=3, amount="12.00", day=DAY):
    return [
        "选择日期",
        day.isoformat(),
        "均价:",
        "4.00",
        "买家:",
        "2",
        "位",
        "数量:",
        str(qty),
        "扎",
        "金额:",
        amount,
    ]


def _card(key, qty, amount, *, sequence=2, grade="A级"):
    prefix = [] if sequence is None else ["第", str(sequence), "次购买"]
    return [
        *prefix,
        f"单号：{key}",
        "待质检",
        "货位号：",
        "9999",
        "合成区域",
        grade,
        "合成玫瑰甲",
        "20枝/扎 合成颜色 60cm",
        str(qty),
        "扎",
        "￥4.00",
        "下单时间：2026-10-04 15:00:00",
        "数量",
        str(qty),
        "合计：",
        "￥" + amount,
    ]


@pytest.mark.parametrize("refund_only", [False, True])
def test_zero_refund_cards_preserve_facts_and_total_checks(refund_only):
    from app.adapters.mayi_huatuan_uia import MayiHuatuanOrderUiaScan
    refunded = _card("90002", 0, "0")
    refunded[refunded.index("待质检")] = "已退款"
    tokens = _header(0 if refund_only else 2, "0" if refund_only else "8")
    if not refund_only:
        tokens += _card("90001", 2, "8")
    tokens += refunded + ["没有更多了"]
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(tokens), observed_at=NOW)
    capture = scan.finish()
    assert len(capture.rows) == (0 if refund_only else 1)
    assert len(capture.zero_refund_rows) == 1
    assert capture.zero_refund_rows[0].order_qty == 0
    assert capture.zero_refund_rows[0].order_transaction_amount == 0
    assert capture.zero_refund_rows[0].purchase_sequence == 2
    assert capture.no_more_marker_visible


@pytest.mark.parametrize("fault", ["status", "amount", "header"])
def test_zero_refund_cards_reject_unproved_status_money_or_totals(fault):
    from app.adapters.mayi_huatuan_uia import MayiHuatuanOrderUiaScan
    refunded = _card("90002", 0, "1" if fault == "amount" else "0")
    if fault != "status":
        refunded[refunded.index("待质检")] = "已退款"
    scan = MayiHuatuanOrderUiaScan(DAY)
    with pytest.raises(UiaReadError, match="ORDER_SCAN_REJECTED|TOTAL_MISMATCH"):
        scan.add_snapshot(_tree(_header(1 if fault == "header" else 0, "0") + refunded + ["没有更多了"]), observed_at=NOW)
        scan.finish()


def test_frozen_home_rejects_two_quantity_bearing_summaries():
    from app.adapters.mayi_huatuan_uia import _homepage_frozen_summary, OrderUiaSnapshot
    with pytest.raises(UiaReadError, match="HOME_UNQUALIFIED"):
        _homepage_frozen_summary(OrderUiaSnapshot(_tree(["今日供应", "明日备货", "1", "扎", "明日备货", "2", "扎"]), NOW))


def _multi_card(key="90001", *, identical=False):
    card = _card(key, 1, "8" if identical else "12", sequence=7)
    g = card.index("A级")
    card[g + 6 : g + 6] = [
        "A级" if identical else "B级",
        "合成玫瑰甲" if identical else "合成玫瑰乙",
        "20枝/扎 合成颜色 60cm",
        "1" if identical else "2",
        "扎",
        "￥4.00",
    ]
    card[card.index("数量") + 1] = "2" if identical else "3"
    return card


def test_multi_item_order_checks_parent_totals_and_preserves_sequence_per_item():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(
        _tree(_header() + _multi_card() + ["没有更多了"]), observed_at=NOW
    )
    capture = scan.finish()
    assert [row.order_qty for row in capture.rows] == [1, 2]
    assert [row.order_transaction_amount for row in capture.rows] == [
        Decimal(4),
        Decimal(8),
    ]
    assert {row.purchase_sequence for row in capture.rows} == {7}
    assert len({row.order_created_at for row in capture.rows}) == 1


def test_identical_lines_in_one_order_are_not_deduplicated_into_one_sale():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(
        _tree(_header(2, "8") + _multi_card(identical=True) + ["没有更多了"]),
        observed_at=NOW,
    )
    capture = scan.finish()

    class Reader:
        def read_orders_read_only(self, request):
            return capture

    batch = MayiHuatuanOrderReadOnlyAdapter(
        Reader(), operational_time=OperationalTimeService()
    ).scan(
        observation_batch_id="synthetic-identical-lines",
        automation_run_id="synthetic-run",
        platform_name=MAYI_HUATUAN_PLATFORM,
        requested_platform_trade_date=DAY,
    )
    assert batch.batch_status == "ACCEPTED" and len(batch.items) == 2
    assert batch.items[0] == batch.items[1]
    assert sum(item.order_qty for item in batch.items) == 2


@pytest.mark.parametrize("field", ["quantity", "price", "amount", "layout", "unit"])
def test_multi_item_conflicting_totals_or_layout_cannot_allocate_order_amount(field):
    card = _multi_card()
    if field == "quantity":
        card[card.index("数量") + 1] = "4"
    elif field == "amount":
        card[card.index("合计：") + 1] = "￥13"
    elif field == "price":
        card[card.index("B级") + 5] = "￥5"
    elif field == "layout":
        card.insert(card.index("B级"), "未知列")
    else:
        card[card.index("B级") + 4] = "枝"
    with pytest.raises(UiaReadError):
        MayiHuatuanOrderUiaScan(DAY).add_snapshot(
            _tree(_header() + card + ["没有更多了"]), observed_at=NOW
        )


def test_partial_multi_card_completes_after_scroll_and_is_deduplicated_as_one_order():
    card = _multi_card()
    partial = [x for x in card if not x.startswith("下单时间：")]
    other = _card("90002", 2, "8")
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(_header(5, "20") + partial + other), observed_at=NOW)
    scan.add_snapshot(
        _tree(_header(5, "20") + card + other + ["没有更多了"]),
        observed_at=NOW + timedelta(seconds=1),
        after_scroll=True,
    )
    capture = scan.finish()
    assert len(capture.rows) == 3 and sum(row.order_qty for row in capture.rows) == 5


def _native_order_layout(tokens, footer):
    if footer is None:
        return tokens
    navigation = ["首页", "商品管理"] + (["1"] if footer else []) + ["订单管理", "我的收益"]
    return ["订单号搜索", *tokens, *navigation]


@pytest.mark.parametrize("footer", [None, False, True])
def test_scroll_deduplicates_transient_ids_and_reaches_formal_order_adapter(footer):
    scan = MayiHuatuanOrderUiaScan(DAY)
    first, second = _card("90001", 1, "4"), _card("90002", 2, "8", sequence=3)
    scan.add_snapshot(
        _tree(_native_order_layout(_header() + first, footer), background=_header(999) + _card("88888", 999, "1")),
        observed_at=NOW,
    )
    scan.add_snapshot(
        _tree(_native_order_layout(_header() + first + second + ["没有更多了"], footer)),
        observed_at=NOW + timedelta(seconds=1),
        after_scroll=True,
    )
    capture = scan.finish()
    assert len(capture.rows) == 2 and capture.scroll_progress_verified
    assert capture.rows[0].observed_at == NOW
    assert [row.purchase_sequence for row in capture.rows] == [2, 3]
    assert "90001" not in json.dumps(asdict(capture), default=str)
    adapter = MayiHuatuanOrderReadOnlyAdapter(
        None, operational_time=OperationalTimeService()
    )
    batch = adapter.from_capture(
        capture,
        observation_batch_id="synthetic-uia",
        automation_run_id="synthetic-run",
        platform_name=MAYI_HUATUAN_PLATFORM,
        requested_platform_trade_date=DAY,
    )
    assert batch.batch_status == "ACCEPTED" and batch.trade_day_status == "CLOSED"
    assert sum(row.order_qty for row in batch.items) == 3
    assert sum(row.order_transaction_amount for row in batch.items) == Decimal("12")


@pytest.mark.parametrize(
    "kind", ["date", "summary", "changed", "changed_multi", "gap", "picker", "unit"]
)
def test_unstable_or_wrong_scope_scan_is_poisoned(kind):
    scan = MayiHuatuanOrderUiaScan(DAY)
    first = _multi_card() if kind == "changed_multi" else _card("90001", 1, "4")
    scan.add_snapshot(_tree(_header() + first), observed_at=NOW)
    tokens = _header() + first + _card("90002", 2, "8") + ["没有更多了"]
    if kind == "date":
        tokens[1] = "2026-10-03"
    if kind == "summary":
        tokens[8] = "4"
    if kind == "changed":
        tokens = _header() + _card("90001", 2, "8") + ["没有更多了"]
    if kind == "changed_multi":
        changed = first.copy()
        changed[changed.index("B级") + 1] = "合成玫瑰丙"
        tokens = _header() + changed + ["没有更多了"]
    if kind == "gap":
        tokens = _header() + _card("90002", 2, "8") + ["没有更多了"]
    if kind == "unit":
        tokens[9] = "枝"
    with pytest.raises(UiaReadError):
        scan.add_snapshot(
            _tree(tokens, picker=kind == "picker"),
            observed_at=NOW + timedelta(seconds=1),
            after_scroll=True,
        )
    with pytest.raises(UiaReadError):
        scan.finish()


def test_retained_old_order_document_cannot_override_active_home():
    tree = _tree(
        ["明日备货", "1", "扎"],
        background=_header() + _card("90001", 3, "12") + ["没有更多了"],
    )
    scan = MayiHuatuanOrderUiaScan(DAY)
    with pytest.raises(UiaReadError):
        scan.add_snapshot(tree, observed_at=NOW)


@pytest.mark.parametrize("footer", [None, False, True])
def test_partial_tail_missing_order_and_unqualified_empty_never_pass(footer):
    for tokens in (
        _header() + _card("90001", 1, "4") + ["没有更多了"],
        _header() + _card("90001", 3, "12"),
        _header(0, "0") + ["暂无信息", "没有更多了"],
        _header() + _card("90001", 3, "12") + ["没有更多了", "首页", "商品管理", "1", "订单管理", "未知页面"],
    ):
        scan = MayiHuatuanOrderUiaScan(DAY)
        scan.add_snapshot(_tree(_native_order_layout(tokens, footer)), observed_at=NOW)
        with pytest.raises(UiaReadError):
            scan.finish()


def test_optional_purchase_sequence_missing_in_overlap_keeps_prior_value():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(_header() + _card("90001", 1, "4")), observed_at=NOW)
    scan.add_snapshot(
        _tree(
            _header()
            + _card("90001", 1, "4", sequence=None)
            + _card("90002", 2, "8")
            + ["没有更多了"]
        ),
        observed_at=NOW + timedelta(seconds=1),
        after_scroll=True,
    )
    assert scan.finish().rows[0].purchase_sequence == 2


def test_second_observation_without_scroll_cannot_claim_scroll_evidence():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(_header() + _card("90001", 3, "12")), observed_at=NOW)
    with pytest.raises(UiaReadError):
        scan.add_snapshot(
            _tree(_header() + _card("90001", 3, "12") + ["没有更多了"]),
            observed_at=NOW + timedelta(seconds=1),
        )
    with pytest.raises(UiaReadError):
        scan.finish()


def _frozen(*, quantity="2", tail=True):
    return [
        "商品名称",
        "汇总数量",
        "金额",
        "合成玫瑰甲",
        "（合成颜色）",
        "D",
        "20枝/扎",
        quantity,
        "8.00",
    ] + (["没有更多了"] if tail else [])


def test_frozen_fields_normalize_like_orders_but_date_is_not_inferred():
    page = parse_frozen_uia_page(
        _tree(_frozen(), background=_header()), observed_at=NOW
    )
    assert page.rows[0].platform_product_name == "合成玫瑰甲"
    assert page.rows[0].grade == "D级" and page.rows[0].quantity == 2
    with pytest.raises(UiaReadError, match="DATE_UNQUALIFIED"):
        page.to_capture(
            qualified_trade_date=DAY + timedelta(days=1),
            date_basis="PAGE_TITLE_AND_CLOCK",
            date_evidence_sha256="",
            homepage_quantity=2,
            homepage_unit="扎",
        )
    capture = page.to_capture(
        qualified_trade_date=DAY + timedelta(days=1),
        date_basis="VERIFIED_CUTOFF_RESET",
        date_evidence_sha256="a" * 64,
        homepage_quantity=2,
        homepage_unit="扎",
    )
    assert (
        capture.rows == page.rows
        and capture.page_evidence_sha256 == page.content_sha256
    )
    assert "order_created_at" not in asdict(capture)


@pytest.mark.parametrize(
    "tokens", [_frozen(tail=False), ["商品名称", "汇总数量", "金额", "暂无信息"]]
)
def test_frozen_incomplete_or_empty_is_readable_but_not_admitted(tokens):
    page = parse_frozen_uia_page(_tree(tokens), observed_at=NOW)
    with pytest.raises(UiaReadError, match="COVERAGE_UNQUALIFIED"):
        page.to_capture(
            qualified_trade_date=DAY,
            date_basis="EXPLICIT_PAGE_DATE",
            date_evidence_sha256="a" * 64,
            homepage_quantity=2,
            homepage_unit="扎",
        )


def test_frozen_duplicate_dimensions_and_wrong_unit_are_rejected():
    tokens = _frozen(tail=False) + _frozen()[3:]
    with pytest.raises(UiaReadError):
        parse_frozen_uia_page(_tree(tokens), observed_at=NOW)
    tokens = _frozen()
    tokens[6] = "20枝/箱"
    with pytest.raises(UiaReadError):
        parse_frozen_uia_page(_tree(tokens), observed_at=NOW)


class ScriptedOrderPort:
    def __init__(self, views):
        self.views = iter(views)
        self.now = NOW
        self.elapsed = 0
        self.opened = []
        self.scrolls = 0
        self.observations = 0
        self.callback = None

    def set_wait_callback(self, callback):
        self.callback = callback

    def open_order_date_read_only(self, target):
        self.opened.append(target)

    def observe_order_page(self):
        self.observations += 1
        self.advance(0.5)
        return OrderUiaSnapshot(next(self.views), self.now)

    def scroll_orders_read_only(self):
        self.scrolls += 1

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.elapsed += seconds

    def reader(self, **kwargs):
        return MayiHuatuanOrderUiaReader(
            self,
            clock=lambda: self.now,
            monotonic=lambda: self.elapsed,
            sleeper=self.advance,
            **kwargs,
        )


def _read_request(day=DAY):
    return OrderReadOnlyRequest(
        "READ_ONLY", "synthetic-run", "synthetic-batch", MAYI_HUATUAN_PLATFORM, day
    )


FROZEN_NOW = datetime(2026, 10, 3, 12, tzinfo=timezone.utc)  # local 20:00, day 4


class ScriptedCurrentSalesPort(ScriptedOrderPort):
    def __init__(self, *, quantity="2", frozen=None, after=None, now=FROZEN_NOW):
        super().__init__([])
        self.now = now
        home = ["今日供应", "99", "扎", "明日备货", quantity, "扎"]
        final = (
            home if after is None else ["今日供应", "99", "扎", "明日备货", after, "扎"]
        )
        self.home_views = iter([home, home, final, final])
        self.views = iter(frozen or [_tree(_frozen()), _tree(_frozen())])

    def open_home_read_only(self):
        self.opened.append("home")

    def observe_home_page(self):
        self.advance(0.5)
        return OrderUiaSnapshot(_tree(next(self.home_views)), self.now)

    def open_frozen_sales_read_only(self):
        self.opened.append("frozen")

    observe_frozen_sales_page = ScriptedOrderPort.observe_order_page

    def scroll_frozen_sales_read_only(self):
        self.scrolls += 1

    def reader(self, **kwargs):
        return MayiHuatuanCurrentSalesUiaReader(
            self,
            clock=lambda: self.now,
            monotonic=lambda: self.elapsed,
            sleeper=self.advance,
            **kwargs,
        )


class ScriptedProductPort(ScriptedCurrentSalesPort):
    def __init__(self, *, now=NOW, views=None):
        super().__init__(now=now)
        self.page = None
        self.product_views = {key: iter(value) for key, value in (views or {}).items()}

    def open_today_supply_read_only(self, target):
        self.opened.append(("today", target))
        self.page = "today"

    def open_listing_page_read_only(self, page):
        self.opened.append(page)
        self.page = page

    def observe_product_page(self):
        self.advance(0.5)
        self.observations += 1
        default = _tree(_product_tokens(self.page, day=self.now.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Shanghai')).date()))
        view = next(self.product_views[self.page], default) if self.page in self.product_views else default
        return replace(view, observed_at=self.now) if isinstance(view, OrderUiaSnapshot) else OrderUiaSnapshot(view, self.now)

    observe_today_supply_page = observe_product_page
    observe_listing_page = observe_product_page
    scroll_today_supply_read_only = ScriptedCurrentSalesPort.scroll_frozen_sales_read_only
    scroll_listing_read_only = ScriptedCurrentSalesPort.scroll_frozen_sales_read_only


class RecoverableCurrentPort(ScriptedCurrentSalesPort):
    """Reuse the existing source/clock fixture with one optional local re-entry."""
    def __init__(self, bad, *, persistent=False, **kwargs):
        super().__init__(frozen=[_tree(bad)] * 100, **kwargs)
        self.recoveries = []
        self.bad, self.persistent = bad, persistent

    def recover_read_only_page(self, *, page, target, reason, should_continue):
        assert should_continue()
        self.recoveries.append((page, reason))
        self.views = iter([_tree(self.bad)] * 100 if self.persistent else [_tree(_frozen())] * 2)


def test_current_reader_accepts_home_welcome_announcement_without_login_recovery():
    port = ScriptedCurrentSalesPort()
    home = ["通知公告", "欢迎使用蚂蚁花团供应商端", "今日供应", "99", "扎", "明日备货", "2", "扎"]
    port.home_views = iter([home] * 4)
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert sum(row.quantity for row in capture.rows) == 2
    assert port.opened == ["home", "frozen", "home"]


@pytest.mark.parametrize("extra,code", [
    ([], ""),
    (["请输入您的密码"], "UIA_LOGIN_REQUIRED"),
    (["网络连接失败"], "UIA_NETWORK_OR_LOAD_ERROR"),
    (["操作过于频繁"], "UIA_PLATFORM_RESTRICTED"),
    (["请输入验证码"], "UIA_LOGIN_VERIFICATION_REQUIRED"),
])
def test_home_announcement_does_not_mask_real_failure(extra, code):
    from app.adapters.mayi_huatuan_uia import classify_read_ui
    assert classify_read_ui(["欢迎使用蚂蚁花团供应商端", "今日供应", "明日备货", *extra]) == code


@pytest.mark.parametrize("persistent", [False, True])
def test_current_network_observation_cannot_become_empty_without_reentry(persistent):
    empty = _tree(["商品名称", "汇总数量", "金额", "暂无信息"])
    port = RecoverableCurrentPort(["网络异常"], persistent=persistent, quantity="0")
    port.views = iter([_tree(["网络异常"]), empty, empty])
    original_recover = port.recover_read_only_page
    def recover(**kwargs):
        original_recover(**kwargs)
        if not persistent:
            port.views = iter([empty, empty])
    port.recover_read_only_page = recover
    if persistent:
        with pytest.raises(UiaReadError, match="UIA_NETWORK_OR_LOAD_ERROR") as failure:
            port.reader().read_current_trade_day_sales_read_only(_read_request())
        assert failure.value.diagnostics["recoveries"] == 1
    else:
        assert port.reader().read_current_trade_day_sales_read_only(_read_request()).rows == ()
    assert port.recoveries == [("frozen", "UIA_NETWORK_OR_LOAD_ERROR")]
    assert port.scrolls == 0


@pytest.mark.parametrize("bad,reason", [
    (["网络异常"], "UIA_NETWORK_OR_LOAD_ERROR"),
    ([], "UIA_MINIPROGRAM_BLANK_SCREEN"),
    (["欢迎使用蚂蚁花团供应商员工端", "请输入您的密码"], "UIA_LOGIN_REQUIRED"),
    (["尚未返回业务列表"], "UIA_FROZEN_HEADER_MISMATCH"),
    (["商品名称", "汇总数量", "金额", "合成玫瑰甲", "A", "20枝/扎"], "UIA_FROZEN_ROW_INCOMPLETE"),
])
def test_current_reader_recovers_only_the_failed_local_page_once(bad, reason):
    port = RecoverableCurrentPort(bad)
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert sum(row.quantity for row in capture.rows) == 2
    assert port.recoveries == [("frozen", reason)]
    assert port.opened == ["home", "frozen", "home"]
    assert port.scrolls == 0


@pytest.mark.parametrize("marker,code", [
    ("操作过于频繁", "UIA_PLATFORM_RESTRICTED"),
    ("请输入验证码", "UIA_LOGIN_VERIFICATION_REQUIRED"),
    ("账号或密码错误", "UIA_LOGIN_CREDENTIALS_REJECTED"),
])
def test_current_reader_terminal_ui_states_never_recover_or_poll_again(marker, code):
    port = RecoverableCurrentPort([marker, "private-ui-value"])
    with pytest.raises(UiaReadError, match=code) as failure:
        port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert port.recoveries == [] and port.observations == 1
    assert failure.value.diagnostics["stage"] == "FROZEN_DETAIL"
    assert "private" not in str(failure.value)


def test_current_reader_keeps_last_rejection_without_extending_budget_or_recovery():
    port = RecoverableCurrentPort(["private-incomplete-view"], persistent=True)
    with pytest.raises(UiaReadError) as failure:
        port.reader(max_seconds=5).read_current_trade_day_sales_read_only(_read_request())
    assert len(port.recoveries) == 1
    assert port.elapsed <= 5.5
    assert failure.value.diagnostics["stage"] == "FROZEN_DETAIL"
    assert failure.value.diagnostics["last_reason"] == "UIA_FROZEN_HEADER_MISMATCH"
    assert failure.value.diagnostics["recoveries"] == 1
    assert "private" not in str(failure.value.diagnostics)


def test_current_port_timeout_keeps_the_prior_parse_reason(monkeypatch):
    port = RecoverableCurrentPort(["尚未返回业务列表"], persistent=True)
    original = port.observe_frozen_sales_page
    def observe():
        if port.observations >= 3:
            raise UiaReadError("UIA_READER_TIME_BUDGET_EXCEEDED")
        return original()
    monkeypatch.setattr(port, "observe_frozen_sales_page", observe)
    with pytest.raises(UiaReadError, match="UIA_READER_TIME_BUDGET_EXCEEDED") as failure:
        port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert failure.value.diagnostics["last_reason"] == "UIA_FROZEN_HEADER_MISMATCH"
    assert failure.value.diagnostics["recoveries"] == 1


def test_current_recovery_never_overrides_changed_totals_or_lost_claim():
    port = RecoverableCurrentPort(["网络异常"], after="3")
    with pytest.raises(UiaReadError, match="UIA_FROZEN_SUMMARY_CHANGED"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert len(port.recoveries) == 1
    port = RecoverableCurrentPort(["网络异常"])
    reader = port.reader()
    reader.set_wait_callback(lambda: port.observations < 1)
    with pytest.raises(UiaReadError, match="UIA_READER_CLAIM_LOST"):
        reader.read_current_trade_day_sales_read_only(_read_request())
    assert not port.recoveries


def test_current_recovery_never_resets_a_partially_collected_scrolled_list():
    port = RecoverableCurrentPort(["尚未返回业务列表"], persistent=True)
    port.views = iter([_tree(_frozen(tail=False))] * 2 + [_tree(["尚未返回业务列表"])] * 100)
    with pytest.raises(UiaReadError) as failure:
        port.reader(max_seconds=8).read_current_trade_day_sales_read_only(_read_request())
    assert port.scrolls == 1 and not port.recoveries
    assert failure.value.diagnostics["last_reason"] == "UIA_FROZEN_HEADER_MISMATCH"
    assert failure.value.diagnostics["recoveries"] == 0


@pytest.mark.parametrize(
    "local_hour,local_minute,offset,phase",
    [
        (11, 59, 0, "TODAY_SUPPLY"),
        (12, 0, 0, "TODAY_SUPPLY"),
        (17, 59, 0, "TODAY_SUPPLY"),
        (18, 0, 1, "FROZEN"),
        (23, 59, 1, "FROZEN"),
        (0, 0, 0, "TODAY_SUPPLY"),
    ],
)
def test_current_source_uses_sales_day_and_today_supply_after_midnight(
    local_hour, local_minute, offset, phase
):
    observed = datetime(
        2026, 10, 4, local_hour, local_minute, tzinfo=timezone(timedelta(hours=8))
    )
    assert current_sales_uia_phase(observed) == (DAY + timedelta(days=offset), phase)


def test_frozen_reader_brackets_complete_details_and_records_owner_basis():
    port = ScriptedCurrentSalesPort(
        frozen=[_tree(["正在加载"]), _tree(_frozen()), _tree(_frozen())]
    )
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert port.opened == ["home", "frozen", "home"] and port.scrolls == 0
    assert capture.platform_trade_date == DAY and capture.rows[0].quantity == 2
    assert capture.date_basis == "OWNER_CONFIRMED_SALES_DAY"
    assert capture.date_evidence_sha256 == FROZEN_SALES_DATE_SHA256
    assert capture.scan_started_at == FROZEN_NOW < capture.scan_completed_at < port.now


@pytest.mark.parametrize(
    "reason", ["home_changed", "detail_mismatch", "no_tail", "empty_nonzero"]
)
def test_frozen_reader_never_admits_incomplete_or_conflicting_totals(reason):
    kw = {}
    if reason == "home_changed":
        kw["after"] = "3"
    elif reason == "detail_mismatch":
        kw["quantity"] = "3"
    elif reason == "no_tail":
        kw["frozen"] = [_tree(_frozen(tail=False))] * 2
    else:
        kw["frozen"] = [_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2
    with pytest.raises(UiaReadError, match="SUMMARY_CHANGED|COVERAGE_UNQUALIFIED"):
        ScriptedCurrentSalesPort(**kw).reader(
            max_scrolls=0 if reason == "no_tail" else 100
        ).read_current_trade_day_sales_read_only(_read_request())


def _frozen_second_row(*, tail=True):
    return [
        "商品名称",
        "汇总数量",
        "金额",
        "合成玫瑰乙",
        "B",
        "20枝/扎",
        "1",
        "4.00",
    ] + (["没有更多了"] if tail else [])


def test_frozen_multiple_views_share_order_overlap_rules_without_adding_cumulative_rows():
    first = _tree(_frozen(tail=False))
    last = _tree(_frozen(tail=False) + _frozen_second_row()[3:])
    port = ScriptedCurrentSalesPort(quantity="3", frozen=[first, first, last, last])
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert port.scrolls == 1 and sum(row.quantity for row in capture.rows) == 3
    assert len(capture.rows) == 2 and capture.end_marker == "NO_MORE"


@pytest.mark.parametrize("fault", ["gap", "changed", "missing_total"])
def test_frozen_multi_view_rejects_gap_changed_row_or_missing_quantity(fault):
    first = _tree(_frozen(tail=False))
    if fault == "gap":
        last = _tree(_frozen_second_row())
    elif fault == "changed":
        last = _tree(_frozen(quantity="3", tail=False) + _frozen_second_row()[3:])
    else:
        last = _tree(_frozen())
    port = ScriptedCurrentSalesPort(quantity="3", frozen=[first, first, last, last])
    with pytest.raises(UiaReadError, match="OVERLAP|ROW_CHANGED|COVERAGE_UNQUALIFIED"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())


def test_frozen_zero_requires_stable_explicit_empty_and_home_zero():
    port = ScriptedCurrentSalesPort(
        quantity="0", frozen=[_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2
    )
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert capture.rows == () and capture.end_marker == "TRUSTED_EMPTY"


def test_frozen_scan_crossing_midnight_source_boundary_is_rejected():
    port = ScriptedCurrentSalesPort(
        now=datetime(2026, 10, 3, 15, 59, 59, tzinfo=timezone.utc)
    )
    with pytest.raises(UiaReadError, match="WINDOW_CHANGED"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())


def test_midnight_changes_read_attempt_but_not_the_sales_day():
    before = datetime(2026, 10, 3, 15, 59, 59, tzinfo=timezone.utc)
    after = before + timedelta(seconds=1)
    assert current_sales_uia_phase(before) == (DAY, "FROZEN")
    assert current_sales_uia_phase(after) == (DAY, "TODAY_SUPPLY")


@pytest.mark.parametrize("hour", [16, 4])
def test_after_midnight_missing_today_supply_does_not_read_orders_or_frozen(hour):
    day = 3 if hour == 16 else 4
    port = ScriptedCurrentSalesPort(
        now=datetime(2026, 10, day, hour, tzinfo=timezone.utc)
    )
    with pytest.raises(UiaReadError, match="TODAY_SUPPLY_READER_NOT_IMPLEMENTED"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert port.opened == []
    with pytest.raises(UiaReadError, match="TARGET_DATE_MISMATCH"):
        port.reader().read_current_trade_day_sales_read_only(
            _read_request(DAY - timedelta(days=1))
        )


def test_orders_remain_available_for_explicit_closing_only():
    class Port(ScriptedCurrentSalesPort):
        def open_order_date_read_only(self, target):
            self.opened.append(target)
            card = _card("90001", 3, "12")
            card = [
                "下单时间：2026-10-03 21:02:06"
                if token.startswith("下单时间：")
                else token
                for token in card
            ]
            self.views = iter([_tree(_header() + card + ["没有更多了"])] * 2)

    port = Port(
        now=datetime(2026, 10, 3, 16, 30, tzinfo=timezone.utc),
        quantity="0",
        frozen=[_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2,
    )
    reader = port.reader()
    request = _read_request()
    with pytest.raises(UiaReadError, match="TODAY_SUPPLY_READER_NOT_IMPLEMENTED"):
        reader.read_current_trade_day_sales_read_only(request)
    assert port.opened == []
    capture = reader.read_orders_read_only(request)
    assert sum(row.order_qty for row in capture.rows) == 3
    assert capture.selected_platform_trade_date == DAY
    assert port.opened == [DAY]  # no frozen empty read or synthetic zero


def test_frozen_reader_claim_loss_and_stale_capture_fail_closed():
    port = ScriptedCurrentSalesPort()
    reader = port.reader()
    reader.set_wait_callback(lambda: False)
    with pytest.raises(UiaReadError, match="CLAIM_LOST"):
        reader.read_current_trade_day_sales_read_only(_read_request())
    assert port.opened == []
    reader.set_wait_callback(None)
    port.observe_home_page = lambda: OrderUiaSnapshot(
        _tree(["今日供应", "0", "扎", "明日备货", "2", "扎"]),
        FROZEN_NOW - timedelta(seconds=1),
    )
    with pytest.raises(UiaReadError, match="SNAPSHOT_STALE"):
        reader.read_current_trade_day_sales_read_only(_read_request())


@pytest.mark.parametrize("footer", [None, False, True])
def test_reader_waits_for_navigation_then_collects_stable_overlapping_views(footer):
    first = _tree(_native_order_layout(_header() + _card("90001", 1, "4"), footer))
    last = _tree(
        _native_order_layout(_header() + _card("90001", 1, "4") + _card("90002", 2, "8") + ["没有更多了"], footer)
    )
    port = ScriptedOrderPort([_tree(["正在加载"]), first, first, last, last])
    reader = port.reader()
    heartbeats = []
    reader.set_wait_callback(lambda: heartbeats.append(port.elapsed) or True)
    capture = reader.read_orders_read_only(_read_request())
    assert port.opened == [DAY] and port.scrolls == 1 and port.observations == 5
    assert capture.scan_started_at == NOW and capture.scan_completed_at == port.now
    assert sum(row.order_qty for row in capture.rows) == 3
    assert capture.scroll_progress_verified and len(heartbeats) >= 5
    reader.set_wait_callback(None)
    assert port.callback is None


def _empty_order_tokens():
    tokens = _header(0, "0") + ["暂无订单"]
    tokens[3] = "0.00"
    tokens[5] = "0"
    return tokens


@pytest.mark.parametrize("footer", [None, False, True])
def test_reader_only_qualifies_stable_explicit_date_and_zero_summary_empty(footer):
    tree = _tree(_native_order_layout(_empty_order_tokens(), footer))
    port = ScriptedOrderPort([tree, tree])
    capture = port.reader().read_orders_read_only(_read_request())
    assert capture.trusted_empty_marker_visible and not capture.rows
    assert not capture.no_more_marker_visible and port.scrolls == 0
    adapter = MayiHuatuanOrderReadOnlyAdapter(
        None, operational_time=OperationalTimeService()
    )
    batch = adapter.from_capture(
        capture,
        observation_batch_id="empty-uia",
        automation_run_id="synthetic-run",
        platform_name=MAYI_HUATUAN_PLATFORM,
        requested_platform_trade_date=DAY,
    )
    assert batch.batch_status == "ACCEPTED" and batch.end_marker_kind == "TRUSTED_EMPTY"


@pytest.mark.parametrize(
    "field", ["quantity", "amount", "buyers", "unit", "row", "loading", "error"]
)
def test_reader_empty_with_conflicting_summary_or_rows_is_rejected(field):
    tokens = _empty_order_tokens()
    if field == "quantity":
        tokens[8] = "1"
    elif field == "amount":
        tokens[11] = "1.00"
    elif field == "buyers":
        tokens[5] = "1"
    elif field == "unit":
        tokens[9] = "箱"
    elif field == "row":
        tokens = tokens[:-1] + _card("90001", 1, "4") + ["暂无订单"]
    else:
        tokens = ["加载中" if field == "loading" else "请求失败"] + tokens
    tree = _tree(tokens)
    expected_error = "UIA_NETWORK_OR_LOAD_ERROR" if field == "loading" else "EMPTY_UNQUALIFIED"
    with pytest.raises(UiaReadError, match=expected_error):
        ScriptedOrderPort([tree, tree]).reader().read_orders_read_only(_read_request())


def test_reader_wrong_date_stops_at_budget_without_zero_or_scroll():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree] * 4)
    with pytest.raises(UiaReadError, match="DATE_UNAVAILABLE"):
        port.reader(max_observations=4).read_orders_read_only(
            _read_request(DAY + timedelta(days=1))
        )
    assert port.scrolls == 0 and port.observations == 4


def test_reader_lost_claim_stops_before_navigation_and_can_retry_later():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree, tree])
    reader = port.reader()
    reader.set_wait_callback(lambda: False)
    with pytest.raises(UiaReadError, match="CLAIM_LOST"):
        reader.read_orders_read_only(_read_request())
    assert not port.opened and port.observations == 0
    reader.set_wait_callback(None)
    assert reader.read_orders_read_only(_read_request()).trusted_empty_marker_visible


def test_reader_stale_snapshot_and_login_are_never_admitted():
    port = ScriptedOrderPort([])
    port.observe_order_page = lambda: OrderUiaSnapshot(
        _tree(_empty_order_tokens()), NOW - timedelta(seconds=1)
    )
    with pytest.raises(UiaReadError, match="SNAPSHOT_STALE"):
        port.reader().read_orders_read_only(_read_request())
    login = _tree(["欢迎使用蚂蚁花团供应商端", "请输入您的密码"])
    with pytest.raises(UiaReadError, match="LOGIN_REQUIRED"):
        ScriptedOrderPort([login]).reader().read_orders_read_only(_read_request())


def test_reader_retained_login_document_does_not_override_active_order_page():
    tree = _tree(
        _empty_order_tokens(), background=["欢迎使用蚂蚁花团供应商端", "请输入您的密码"]
    )
    assert (
        ScriptedOrderPort([tree, tree])
        .reader()
        .read_orders_read_only(_read_request())
        .trusted_empty_marker_visible
    )


def test_reader_write_request_and_wrong_platform_never_open_ui():
    from dataclasses import replace

    port = ScriptedOrderPort([])
    for request in (
        replace(_read_request(), execution_mode="WRITE"),
        replace(_read_request(), platform_name="other"),
    ):
        with pytest.raises(UiaReadError, match="REQUEST_SCOPE_INVALID"):
            port.reader().read_orders_read_only(request)
    assert not port.opened


def test_reader_partial_page_and_lost_claim_during_read_stop_before_more_actions():
    tree = _tree(_header() + _card("90001", 3, "12"))
    port = ScriptedOrderPort([tree, tree])
    with pytest.raises(UiaReadError, match="SCROLL_LIMIT"):
        port.reader(max_scrolls=0).read_orders_read_only(_read_request())
    assert port.scrolls == 0
    port = ScriptedOrderPort([tree, tree])
    reader = port.reader()
    reader.set_wait_callback(lambda: port.observations < 1)
    with pytest.raises(UiaReadError, match="CLAIM_LOST"):
        reader.read_orders_read_only(_read_request())
    assert port.observations == 1 and port.scrolls == 0


def test_reader_port_failure_is_sanitized_and_does_not_keep_read_lock():
    port = ScriptedOrderPort([])

    def failed_open(target):
        raise RuntimeError("synthetic-secret-uri")

    port.open_order_date_read_only = failed_open
    reader = port.reader()
    for _ in range(2):
        with pytest.raises(UiaReadError, match="^UIA_READER_PORT_FAILED$"):
            reader.read_orders_read_only(_read_request())


def test_reader_reentrant_call_is_rejected_before_second_navigation():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree, tree])
    reader = port.reader()
    original_open = port.open_order_date_read_only

    def reentrant_open(target):
        with pytest.raises(UiaReadError, match="ALREADY_READING"):
            reader.read_orders_read_only(_read_request())
        original_open(target)

    port.open_order_date_read_only = reentrant_open
    assert reader.read_orders_read_only(_read_request()).trusted_empty_marker_visible
    assert port.opened == [DAY]


def test_reader_port_call_exceeding_deadline_cannot_return_a_qualified_fact():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree])
    observe = port.observe_order_page

    def slow_observe():
        port.advance(2)
        return observe()

    port.observe_order_page = slow_observe
    with pytest.raises(UiaReadError, match="TIME_BUDGET_EXCEEDED"):
        port.reader(max_seconds=1).read_orders_read_only(_read_request())
    assert port.observations == 1 and port.scrolls == 0


def test_uia_reader_empty_host_persists_zero_and_restarts_without_scanning(tmp_path):
    from app.operations_web.app import create_application
    from app.operations_web.composition import (
        OperationsWebPaths,
        OperationsWebSettings,
        build_container,
    )
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    from app.services.current_sales_recovery import CurrentSalesRecoveryService
    from tests.test_current_sales import CADENCE, NOW as business_now
    from tests.test_current_sales_recovery import _runtime
    from tests.test_daily_supply import _inventory
    from tests.test_operations_web_read_models import _call_app, _login
    from tests.test_order_observation import _mappings

    runtime, _, service = _runtime(tmp_path)
    inventory = _inventory(runtime)
    business_now = business_now.replace(hour=10, minute=30)
    port = ScriptedCurrentSalesPort(
        now=business_now, quantity="0",
        frozen=[_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2,
    )
    reader = port.reader()
    cycle = service.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: port.now,
        owner_token="uia-isolated",
        regular_observation=True,
    )
    assert not cycle.errors and port.opened == ["home", "frozen", "home"]
    current = service.current(now=port.now)
    assert current.quantity == 0 and current.quality == "CONFIRMED"
    assert current.selected.provider == "CURRENT_TRADE_DAY_SALES"
    assert service.health(current, now=port.now).level == "S0"
    restarted = CurrentSalesRecoveryService(
        SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE
    )
    assert restarted.current(now=port.now) == current
    restarted.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: port.now,
        owner_token="uia-isolated",
        regular_observation=True,
    )
    assert port.opened == ["home", "frozen", "home"] and _inventory(runtime) == inventory
    container = build_container(
        OperationsWebSettings(
            environment="development",
            public_scheme="http",
            cookie_secure=False,
            admin_username="admin",
            admin_password="synthetic-password",
            paths=OperationsWebPaths(
                runtime.db_path,
                tmp_path / "products.xlsx",
                tmp_path / "price.xlsx",
                tmp_path / "listing.xlsx",
                tmp_path / "queue",
            ),
        )
    )
    app = create_application(container, current_sales_expected_cadence=CADENCE)
    app.queries.now_provider = lambda: port.now
    cookie = _login(app, container)
    for path in ("/today", "/database/quality"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
    assert status == "200 OK" and "可信零销量" in body and "平台累计销量观察" in body
