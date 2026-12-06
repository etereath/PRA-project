# Sanitized UIA Tree Fixtures (WP-05)

The original 22 sanitized Windows UIA trees were captured on 2026-12-06 (`Weixin 4.2.0.13`, `WeChatAppEx 2.5.8.26066`). A further Xunmeng capture on 2026-12-07 brings the total to 23.
- **Mayi Huatuan (15 files)**: online/waiting lists (`mayi_online_list*`, `mayi_waiting_list`), price/stock/edit modals in both online and waiting states, plus owner-authorized offline/online confirmation modals (`mayi_offline_confirm_modal*`, `mayi_online_confirm_modal`, post-offline readback lists).
- **Jincheng (3 files)**: all/pending product lists (`「已经到底了~」` tail marker) and product edit page (`供货价(元)`, `库存`, `退货转代卖`).
- **Xunmeng (5 files)** includes the all/selling product lists, today's sales empty state, product edit form, and [supply-price dialog](xunmeng_supply_price_modal.json). The 592-node dialog capture retains the filtered list and underlying edit form. The visible `u-mode-center-box` contains nested price inputs beside `元/扎`, two one-click bid suggestions, and the `确认` button. WP-11 replays it offline to verify dialog scoping and click guards.

Sanitization rules applied before commit:
- Replaced real supplier/store names, farm base names, and numeric supplier IDs with synthetic placeholders (`示例花农`, `示例基地`, `ID:00001`).
- Replaced real `servicewechat.com/wx.../page-frame.html` app IDs with `wx0000000000000000/1`.
- Audited all 22 snapshots for zero phone numbers, buyer PII, order addresses, host paths, or credentials.
