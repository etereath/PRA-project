"""Historical closing readback and explicit administrator maintenance form."""

import secrets

from app.operations_web.rendering import html


def render_closing(model, *, csrf_token, can_maintain, receipt=""):
    target = model["target"].isoformat()
    history = model["history"]
    content = [
        '<section class="panel"><h2>历史日结</h2><a href="/management">返回业务管理</a>',
        '<p>19:00 采集已结束的上一交易日。成功后锁定自动采集；失败只自动重试一次，然后交管理员处理。</p>',
        f'<p>目标交易日配置：{html(model["trading_status"].label)}。休售跳过新自动采集，不改变既有任务与权限。</p>',
        '<p>蚂蚁启用实扣后仅由日结按合格明细记账。余额为 0 不代表停用库存管理。读取完成与日结锁定分开核对。</p>',
        f'<p role="status">{html(receipt)}</p>' if receipt else '',
        '<form method="get" action="/management/closing">',
        f'<label>历史交易日<input type="date" name="date" value="{target}" required></label><button>查看</button></form>',
    ]
    if model["host_paused"]:
        content.append('<p>共用只读宿主已暂停，待处理请求保留。管理员需在业务管理恢复“当前销量只读恢复”开关后，后台才能继续。</p>')
    elif not model["auto_enabled"]:
        content.append('<p>新自动日结已暂停；已经交接的子采集仍负责完成。管理员启用日结 Job 后可提交维护。</p>')
    if model["active"]:
        content.append(f'<p>后台负责处理中：{html(model["active"].run_id)}。由同一 Automation 宿主推进，请等待回执后刷新。</p>')
    elif model["reviews"]:
        content.append('<p>Closing S2：自动重试已停止。负责方：管理员；请填写原因并提交维护采集。</p>')
    elif not history and any(result.read_result == "skipped" for result in model["results"].values()):
        content.append('<p>计划跳过，未创建零成交事实。既有复核事项不变。</p>')
    elif not history:
        content.append('<p>尚无合格历史日结。请查看后台请求状态；未产生的旧日期可由管理员显式补采。</p>')
    if model["source_error"]:
        content.append(f'<p>{html(model["source_error"])}</p>')
    elif history:
        current = history[0]
        content.append(f'<p>已锁定历史：{current["quantity"]} 扎；成交金额 {html(current["transaction_amount"])}。'
                       f'观测时间 {html(current["observed_at"])}；复购序号未读取 {current["purchase_sequence_missing"]} 行。</p>')
        content.append(f'<p>来源 {html(current["observation_batch_id"])}；摘要 {html(current["content_sha256"])}</p>')
    content.append('</section>')
    if can_maintain and not model["active"] and not model["host_paused"] and model["auto_enabled"]:
        content.append('<section class="panel"><h3>管理员历史维护</h3><p>提交一次新的只读采集；失败不会自动循环。旧来源保留，新来源合格后才更新当前历史。</p>')
        content.append('<form method="post" action="/management/closing/maintenance">')
        for name, value in {"csrf_token": csrf_token, "date": target,
                            "expected_source": history[0]["observation_batch_id"] if history else "",
                            "idempotency_key": secrets.token_urlsafe(24)}.items():
            content.append(f'<input type="hidden" name="{name}" value="{html(value)}">')
        content.append('<label>维护原因<input name="reason" required maxlength="500"></label><button>提交历史维护采集</button></form></section>')
    if model["snapshot"]:
        content.append('<section class="panel"><h3>冻结订单明细</h3><table><thead><tr><th>品种</th><th>等级</th><th>数量</th><th>成交金额</th><th>下单时间</th><th>第几次购买</th><th>退款</th></tr></thead><tbody>')
        rows = [(item, False) for item in model["snapshot"].items]
        rows += [(item, True) for item in model.get("zero_refund_items", ())]
        for item, refunded in rows:
            cells = (item.platform_product_name, item.grade, item.order_qty, item.order_transaction_amount,
                     item.order_created_at.isoformat(), item.purchase_sequence if item.purchase_sequence is not None else "未读取",
                     "已退款" if refunded else "—")
            content.append('<tr>' + ''.join(f'<td>{html(value)}</td>' for value in cells) + '</tr>')
        content.append('</tbody></table></section>')
    content.append('<section class="panel"><h3>请求与维护记录</h3>')
    for parent, payload, work in reversed(model["runs"]):
        mode = "自动日结" if payload["mode"] == "AUTO" else "管理员维护"
        result = model["results"][parent.run_id]
        content.append(f'<p>{mode} #{payload["attempt"]} · {html(result.summary)} · '
                       f'{html(payload["actor"])} · {html(payload["reason"])} · {html(work.error_code)}</p>')
    for source in history:
        content.append(f'<p>合格来源 {html(source["observation_batch_id"])} · {html(source["actor"])} · {html(source["reason"])} · {html(source["recorded_at"])}</p>')
    content.append('</section>')
    return ''.join(content)
