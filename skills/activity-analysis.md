---
name: activity-analysis
description: 分析釣魚社群的活躍度並決定要用什麼活動提升。管理員說「大家不太釣魚」「讓大家動起來」等開放式目標時載入。
---

# 活躍度分析（草稿 v0.1）

## 要看的指標

1. `get_online_players`：現在幾人、等級分布。
2. `get_leaderboard(kind=daily)` 和 `weekly`：今天和本週有誰在釣、釣多少。
3. `get_recent_catches(minutes=1440)`：近 24 小時總量。資料只從橋接插件安裝後開始，資料不足要在 reasoning 裡說明。
4. `get_fish_summary`：有多少魚種沒人釣過，可以當成活動題材。
5. `get_active_events`：已有加倍活動就不要重複開。

## 決策

| 狀況 | 建議 |
|---|---|
| 在線 0 人 | 不辦活動，回報並建議改時段 |
| 在線 1 人 | 開經驗加倍（1.5 倍、30 分鐘），不辦比賽 |
| 在線 ≥ 2 人 | 辦比賽；有很多魚沒人釣過時，優先用冷門魚當題目（依 `contest-design` 選魚） |
| 已有加倍活動進行中 | 不重複開，改提比賽或什麼都不做 |

在 reasoning 中列出看了哪些數據、為什麼選這個方案。
