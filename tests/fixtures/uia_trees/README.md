# Sanitized UIA Tree Fixtures (WP-05)

The original 22 sanitized Windows UIA trees were captured on 2026-12-06 (`Weixin 4.2.0.13`, `WeChatAppEx 2.5.8.26066`). Additional Xunmeng captures on 2026-12-07 bring the total to 25.
- **Mayi Huatuan (15 files)**: online/waiting lists (`mayi_online_list*`, `mayi_waiting_list`), price/stock/edit modals in both online and waiting states, plus owner-authorized offline/online confirmation modals (`mayi_offline_confirm_modal*`, `mayi_online_confirm_modal`, post-offline readback lists).
- **Jincheng (3 files)**: all/pending product lists (`「已经到底了~」` tail marker) and product edit page (`供货价(元)`, `库存`, `退货转代卖`).
- **Xunmeng (7 files)** includes the all/selling product lists, today's sales empty state, product edit form, [supply-price dialog](xunmeng_supply_price_modal.json), [card quick-price dialog](xunmeng_card_price_modal.json), and [card quick-stock modal](xunmeng_card_stock_modal.json). The card quick-price modal (`u-mode-center-box`) edits supply price directly from the product list card; the card quick-stock drawer (`UpdatePriceStockModal`) edits stock via its embedded numeric keypad without saving through `修改商品` (preserving the `退货是否转代卖` switch untouched). WP-11 replays them offline to verify dialog scoping, keypad input, and click guards.

Sanitization rules applied before commit:
- Replaced real supplier/store names, farm base names, and numeric supplier IDs with synthetic placeholders (`示例花农`, `示例基地`, `ID:00001`).
- Replaced real `servicewechat.com/wx.../page-frame.html` app IDs with `wx0000000000000000/1`.
- Audited all 22 snapshots for zero phone numbers, buyer PII, order addresses, host paths, or credentials.
