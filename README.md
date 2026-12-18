# mc-fishing-agent — Minecraft 釣魚社群營運 Multi-Agent

管理員在 **Discord** 用一句話交代目標（例如「2 小時內幫我放兩場比賽，比賽方式你決定，獎勵只發錢」），
Agent 會自己去 **Minecraft 伺服器**查資料、設計比賽、排時間、提出計畫；管理員按一次「核准」後，
Agent 自動在遊戲裡預告、開賽、結算、發獎，並**讀回驗證**每一項結果，最後在 Discord 回報。

- **跨系統**：Discord ⇄ Python Agent ⇄ Minecraft（RCON＋自寫橋接插件）⇄ 釣魚／經濟／稱號／藍圖插件
- **Multi-Agent**：Steward（規劃）、Operator（執行）、Auditor（驗證），由程式（Orchestrator）串接
- **Skill**：`skills/*.md`，Agent 依任務用 `load_skill` 按需載入
- **Soul**：`SOUL.md`，所有 Agent 共用的行為原則；不能違反的部分另由 `agent/policy.py` 程式強制
- **LLM**：Gemini Flash 免費版（function calling），模型備援

---

## 架構

```
Discord（#指令頻道：/agent /schedule /pending ｜ #公告頻道）
   │  討論串：Agent 進度、提問按鈕、計畫＋[核准][取消]、驗證報告
   ▼
agent/discord_bot.py
   │
   ├─ Steward（規劃者，只能讀）  ── load_skill / ask_admin / propose_plan ──► Policy 檢查（程式）
   │        │ 讀取工具（在線玩家、漁獲、魚種、排行、排程、最近比賽…）
   │        ▼
   │   管理員核准（一次涵蓋整份計畫）
   │        ▼
   ├─ Orchestrator（程式）：等時間 → 預告／提醒 → 執行 → 驗證；存進度＋心跳，可取消、重開可接續
   │        ├─ Operator（唯一能寫入）：公告、開賽、加倍活動、發錢／物品／稱號；失敗才問 LLM 怎麼處理
   │        └─ Auditor（只能讀，不看 Operator 自述）：讀回比對、公平性檢查、寫驗證報告
   │
   └─ 背景：待補發獎勵重試（離線／背包滿）
        │
        ▼  RCON（只開放 /ufa 白名單指令，回傳 JSON）
Minecraft Paper 1.21 ── UFAgentBridge（bridge-plugin/）── UltimateFishing / Vault / UniversalTitles / ForgePlugin
                        遊戲內：BossBar 倒數、結算排名、私訊補發通知
```

| 元件 | 數量 | 理由 |
|---|---|---|
| Agent | 3 | 規劃與執行分權（只有 Operator 能改遊戲）；會發錢與物品（不可逆），所以加一個獨立讀回的 Auditor |
| Skill | 4 | `contest-design`（選類型、魚、時間、間隔）、`reward-rules`（獎勵權限與分配）、`anomaly-check`（異常判準）、`activity-analysis`（活躍度分析） |
| Soul | 1 | 三個 Agent 的價值一致：公平、有根據、不確定就問、權限界線、不打擾、誠實 |
| Policy | 程式 | 稱號只能管理員指定、隨機獎勵必須來自工具（pick_id）、名次金額遞減、比賽必有前三名獎勵、時間與間隔、同類型最多連續 3 場… |

## 資料夾

| 路徑 | 內容 |
|---|---|
| `agent/` | Python Agent（見下表） |
| `bridge-plugin/` | Minecraft 橋接插件 UFAgentBridge（Java 17，Maven） |
| `skills/` | Skill 文件（門檻數字放在 ```` ``` ```` 區塊，程式每次重讀，改數字不用改程式） |
| `SOUL.md` | Soul |
| `docs/02_規格.md` | 系統規格（需求、架構、測試清單） |
| `docs/03_管理員問題對照表.md` | 管理員會問的問題／動作 → 能否做到 |
| `tests/` | 手寫計畫測試腳本（不耗 LLM 額度） |
| `00_進度.md` | 開發紀錄 |

| `agent/` 檔案 | 作用 |
|---|---|
| `agents/steward.py` | 規劃者：觀察 → 決定 → 呼叫工具的迴圈；提出計畫 |
| `agents/operator.py` | 執行者：執行已核准動作；失敗時有限選項的復原判斷 |
| `agents/auditor.py` | 驗證者：讀回比對、異常檢查、驗證報告 |
| `orchestrator.py` | 串接三個 Agent；排程、預告、提醒、取消、接續 |
| `policy.py` | 計畫規則檢查（程式強制） |
| `tools/mc_tools.py` | 讀取工具（Steward／Auditor）與寫入工具（只給 Operator） |
| `llm.py` | Gemini 包裝：function calling、次數上限、模型備援、當日額度紀錄 |
| `store.py` | SQLite：任務、每一步紀錄、隨機抽選、獎勵帳本、排程進度 |
| `discord_bot.py` | Discord 入口 |
| `redeliver.py` | 待補發獎勵 |
| `rcon.py` | RCON 用戶端 |
| `sim.py` | 測試伺服器的模擬玩家控制 |
| `cli.py` | 終端機版入口（測試用） |

## 安裝與啟動

需求：Python 3.11+、Java 17+（編譯插件用）、Paper 1.21 伺服器（已安裝 UltimateFishing 等插件）、Discord Bot、Gemini API key。

```bash
pip install -r requirements.txt
cp .env.example .env        # 填入金鑰與 ID（見下方）
```

**1. 橋接插件**

```bash
cd bridge-plugin
# 先把相依 jar 放進 libs/（見 bridge-plugin/libs/README.md）
mvn package
# 把 target/UFAgentBridge.jar 放進伺服器 plugins/
```

伺服器 `server.properties`：`enable-rcon=true`、`rcon.port`、`rcon.password` 與 `.env` 一致。
**RCON 埠不要對外開放。**
`plugins/UFAgentBridge/config.yml` 的 `allow-debug` 只在測試伺服器設為 `true`（開啟模擬玩家）。

**2. `.env`**

| 變數 | 說明 |
|---|---|
| `GEMINI_API_KEY` | Gemini API key |
| `GEMINI_MODELS` | 模型備援順序（逗號分隔） |
| `RCON_HOST` / `RCON_PORT` / `RCON_PASSWORD` | 伺服器 RCON |
| `DISCORD_TOKEN` | Bot token |
| `DISCORD_ADMIN_CHANNEL_ID` | 指令頻道 |
| `DISCORD_ANNOUNCE_CHANNEL_ID` | 公告頻道 |
| `DISCORD_ADMIN_ROLE_ID` | 能下指令／按核准的身分組 |

Bot 權限：傳送訊息、建立公開討論串、在討論串中傳送訊息。

**3. 啟動**

```bash
python -m agent.discord_bot        # Discord 版（含背景補發、排程接續）
python -m agent.cli "誰在線？"      # 終端機版
```

## Discord 指令

| 指令 | 作用 |
|---|---|
| `/agent 任務:<一句話>` | 交代任務 → 開討論串 → 計畫 → [核准] |
| `/schedule` | 查看已排程的比賽，可取消 |
| `/pending` | 查看待補發／暫扣的獎勵 |

範例：
- `哪條魚最少人釣？列前五個`（查詢，直接回答）
- `辦一場比誰釣得多的比賽`（Agent 決定時間：1–60 分鐘後）
- `30 分後開始一場比賽，冠軍 2000 元`
- `2 小時內幫我放兩場比賽，比賽方式你決定，獎勵只發錢不要藍圖`

## 測試

單人測試用模擬玩家（只在 `allow-debug: true` 的測試伺服器）：

```bash
python -m agent.sim preset          # Bot_A / Bot_B / Bot_C，會自動釣魚、有背包與錢
python -m agent.sim rate Bot_C 8    # 調整釣魚速度（測異常檢查）
python -m agent.sim fill Bot_B      # 塞滿背包（測待補發）
python -m tests.run_plan_manual 2   # 手寫計畫：2 分鐘比賽＋發獎＋驗證（不耗 LLM）
python -m tests.run_schedule_manual # 手寫計畫：排程兩場
```

## 限制

- Gemini 免費版每個模型每天約 20 次；一個任務約 3–10 次。展示前請保留額度。
- 備援的小模型判斷較弱，較常被 Policy 退回。
- 比賽與帳本只記錄 Agent 自己辦的比賽；比賽編號在伺服器重開後重算（只在內部使用）。
