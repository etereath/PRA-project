# Sanitized UIA Tree Fixtures (WP-05)

All 22 JSON snapshots in this directory are sanitized Windows UIA accessibility trees captured on 2026-12-06 (`Weixin 4.2.0.13`, `WeChatAppEx 2.5.8.26066`) for offline parser/executor replay tests (`WP-04`, `WP-08`, `WP-09`):
- **Mayi Huatuan (15 files)**: online/waiting lists (`mayi_online_list*`, `mayi_waiting_list`), price/stock/edit modals in both online and waiting states, plus owner-authorized offline/online confirmation modals (`mayi_offline_confirm_modal*`, `mayi_online_confirm_modal`, post-offline readback lists).
- **Jincheng (3 files)**: all/pending product lists (`「已经到底了~」` tail marker) and product edit page (`供货价(元)`, `库存`, `退货转代卖`).
- **Xunmeng (4 files)**: all/selling product lists, today sales empty-state table, and product edit page (`供货价`, `可售数量`, `补货自动上架` track/thumb geometry).

Sanitization rules applied before commit:
- Replaced real supplier/store names, farm base names, and numeric supplier IDs with synthetic placeholders (`示例花农`, `示例基地`, `ID:00001`).
- Replaced real `servicewechat.com/wx.../page-frame.html` app IDs with `wx0000000000000000/1`.
- Audited all 22 snapshots for zero phone numbers, buyer PII, order addresses, host paths, or credentials.
