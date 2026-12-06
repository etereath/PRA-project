"""Supply management forms within the existing authenticated Operations Web."""

import json
import secrets
from urllib.parse import urlencode

from app.operations_web.rendering import html, current_sales_provider_label
from app.services.daily_supply import STAGE_LABELS


def supply_url(fact_date, group, **extra):
    return "/management/supply?" + urlencode({
        "date": fact_date.isoformat(), "group": json.dumps(group, ensure_ascii=False), **extra,
    })


def render_supply(model, *, groups, csrf_token, receipt=""):
    group = (model["variety"], model["grade"], model["unit"])
    options = "".join(
        f'<option value="{html(json.dumps(item, ensure_ascii=False))}"'
        f'{" selected" if item == group else ""}>{html(" / ".join(item))}</option>'
        for item in groups
    )
    content = [
        '<section class="panel"><h2>供给与结余</h2><a href="/management">返回业务管理</a>',
        '<p>按生产日记录供给；包装实数优先于采收估计，采收估计优先于生产预测。各阶段不累加。</p>',
        f'<p role="status">{html(receipt)}</p>' if receipt else "",
        '<form method="get" action="/management/supply">',
        f'<label>生产日 / 结余交易日<input type="date" name="date" required value="{model["fact_date"].isoformat()}"></label>',
        f'<label>品种 / 等级 / 单位<select name="group">{options}</select></label>',
        '<button type="submit">查看并录入</button></form></section>',
    ]
    quantity = model["reference_quantity"]
    content.append('<section class="panel"><h2>经营参考量</h2>')
    content.append(f'<p>确认结余 + 有效供给 − 当前销售承诺 = <strong>{"待确认" if quantity is None else quantity}</strong> {html(group[2])}</p>')
    for label, row in (("有效供给", model["supply"]), ("确认结余", model["carryover"])):
        content.append(f'<p>{label}：{row["quantity"] if row else "缺失"}'
                       f' {html(STAGE_LABELS[row["stage"]]) if row else ""}</p>')
    commitment = model["commitment"]
    if commitment:
        content.append(f'<p>当前销量：{commitment.quantity if commitment.quantity is not None else "未知"}；'
                       f'{html(commitment.quality)} / {html(commitment.freshness)}</p>')
        sources = (commitment.selected,) if commitment.selected else commitment.evidence
        for evidence in sources:
            content.append(f'<p>来源：{html(current_sales_provider_label(evidence.provider))}；凭据 {html(evidence.source_ref)}；观测截至 {html(evidence.observed_through.isoformat())}</p>')
    content.extend(f'<p>{html(problem)}</p>' for problem in model["problems"])
    content.append('<p>仅提供品种等级经营参考，不分摊到 SKU，不改写实物库存。</p></section>')
    for stage, label in STAGE_LABELS.items():
        row = model["current"].get(stage)
        values = {
            "csrf_token": csrf_token, "date": model["fact_date"].isoformat(),
            "group": json.dumps(group, ensure_ascii=False), "stage": stage,
            "expected_previous_id": row["revision_id"] if row else "",
            "idempotency_key": secrets.token_urlsafe(24),
        }
        content.append(f'<section class="panel"><h3>{label}</h3><form method="post" action="/management/supply/revisions">')
        content.extend(f'<input type="hidden" name="{key}" value="{html(value)}">' for key, value in values.items())
        content.append(f'<p>当前记录：{row["quantity"] if row and row["quantity"] is not None else "未提供 / 已撤销"}</p>')
        content.append('<label>数量（零表示已确认无数量）<input type="number" min="0" step="1" name="quantity" required></label>')
        content.append('<label>来源或修订原因<input name="reason" maxlength="500" required></label>')
        if stage == "CARRYOVER_CONFIRMED":
            content.append('<label><input type="checkbox" name="carryover_confirmed" value="true">已排除上一周期销售承诺占用；这不是昨日包装实数的自动结转</label>')
        content.append('<button name="operation" value="save">保存修订</button>')
        if row and row["quantity"] is not None:
            content.append('<button name="operation" value="withdraw" formnovalidate>撤销本阶段（仍需原因）</button>')
        content.append('</form></section>')
    content.append('<section class="panel"><h2>修订历史</h2><p>撤销保留历史，并回到其他仍有效的最高供给阶段。</p><table><thead><tr><th>阶段</th><th>数量</th><th>记录时间</th><th>操作者</th><th>原因</th></tr></thead><tbody>')
    for row in model["history"]:
        cells = (STAGE_LABELS[row["stage"]], str(row["quantity"]) if row["quantity"] is not None else "已撤销", row["created_at"], row["created_by"], row["reason"])
        content.append('<tr>' + ''.join(f'<td>{html(value)}</td>' for value in cells) + '</tr>')
    content.append('</tbody></table>')
    if len(model["history"]) == 50:
        content.append(f'<a href="{html(supply_url(model["fact_date"], group, before=model["history"][-1]["sequence"]))}">更早修订</a>')
    content.append('</section>')
    return ''.join(content)
