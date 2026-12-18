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

## 遊戲背景：這個伺服器的釣魚怎麼玩

Agent 要做的判斷（辦哪種比賽、選哪條魚、誰的成績異常）都跟遊戲規則有關。
沒玩過這個伺服器也能看懂後面的設計，下面先說明遊戲本身。
釣魚玩法來自自製插件 **UltimateFishing**（[原始碼](https://github.com/qawszx992016910/UltimateFIsing.plugin)）(原始碼為私人所有有需要請聯絡)，這個專案**不修改它**，只透過橋接插件讀取資料與呼叫功能。

### 1. 釣一條魚的過程

1. 玩家拋竿，等 5–20 秒魚上鉤。
2. 上鉤後畫面出現收線小遊戲（BossBar 張力條）：收線和魚掙扎都會讓張力上升，放線會下降；張力要維持在安全範圍（20–80）內，收線進度到 100% 才算釣到，超過 30 秒沒完成就失敗。
3. 釣到後依「釣魚區＋時段＋稀有度機率」決定是哪條魚，再隨機出長度。每條魚有自己的長度範圍，例如鯽魚 10–35 cm。
4. 每條魚記為 1 XP，並寫進玩家紀錄：總數、今日／本週數量、各魚種數量、最長紀錄；破全服紀錄會進世界紀錄。

### 2. 魚、稀有度、釣魚區

| 項目 | 目前伺服器的設定 |
|---|---|
| 魚種 | 69 種，各有中文名、稀有度、長度範圍、出現時段 |
| 稀有度 | 普通 11、罕見 12、稀有 20、史詩 13、傳說 12、超凡 1（另有神話等級，目前沒有魚） |
| 出現時段 | 任何時間 43 種、只在晚上 19 種、只在白天 7 種 |
| 釣魚區 | 12 個，依等級開放：Lv0 防波堤 03 海岸號線、海羽度假莊園 → Lv5 白眸林溪 → Lv10 義大利海港 → Lv15 絞殺林、白化礁觀測站 → Lv20 鳴刻巢岩、亞馬遜叢林 → Lv25 夏威夷度假島 → Lv30 深淵碼頭 → Lv40 鑽芯站 → Lv50 石油鑽井平台 |

每個釣魚區只出現特定幾種魚，所以**同一條魚不是每個人都釣得到**：要先到那個區域，等級也要夠。
這直接影響比賽設計。例如玩家分散在不同區域時，「指定某條魚比長度」對其他區的人不公平；這種時候比總數或稀有度積分比較合適。

### 3. 等級、技能、釣竿、稱號：為什麼每個人的速度不一樣

| 系統 | 作用 |
|---|---|
| 等級（最高 200） | 越高級升級所需 XP 越多；升級會解鎖釣魚區，也會得到技能點 |
| 技能點（6 項，每項最多 30 點） | 售價、XP、稀有魚機率、**上餌速度（滿點 −15% 等待時間）**、**收線速度（滿點 +20%）**、魚長度 |
| 釣竿（229 種） | 各有稀有魚機率與大尺寸加成，例如木竿 0%、碳纖竿 +7%、傳說竿 +25% |
| 稱號（UniversalTitles） | 升到特定等級自動解鎖（例如 Lv10「初潮釣者」），或由活動發放；裝備後的加成疊加在技能上 |
| 藍圖（ForgePlugin） | 用來鍛造特定釣竿的配方道具，這裡當作比賽獎勵 |

所以高等級、技能點滿、拿好竿、裝稱號的玩家，**正常就會比新手快很多**。
異常檢查因此不用全服統一的門檻，而是比較玩家「自己平常的速度」：Agent 從過去 7 天的釣魚間隔算出每個人的基準（已經反映他的裝備與加成），比賽中超過自己平常的 3 倍才標記；另外加一個絕對上限（每分鐘 15 條）。

### 4. 其他相關系統

- **金錢（Vault）**：賣魚賺錢；比賽獎金直接加到餘額，玩家離線也能入帳。
- **加倍活動**：經驗或賣價暫時乘上倍率（上限 2 倍、60 分鐘）。

---

## 橋接插件 UFAgentBridge：Agent 怎麼碰到遊戲

UltimateFishing 原本只有給玩家用的指令，沒有讓外部程式查資料的介面，也沒有「比賽」功能。
`bridge-plugin/` 是為這個專案寫的 Paper 插件，夾在 Agent 和遊戲之間：

```
Python Agent ──RCON──► /ufa <子指令> ──► UFAgentBridge ──► UltimateFishing / Vault / UniversalTitles / ForgePlugin
             ◄── 一行 JSON：{"ok":true,"data":…} 或 {"ok":false,"error":"player_offline",…}
```

| 功能 | 說明 |
|---|---|
| 讀取 | 在線玩家、玩家資料、魚種設定、全服魚種統計、排行榜、背包、餘額、稱號、可發放獎勵 |
| 漁獲紀錄 | 監聽每一次釣到魚的事件並記錄，用來算「最近 N 分鐘誰釣幾條」和每個人的平常速度 |
| 比賽 | 4 種比賽由橋接插件計分（下表）；遊戲畫面上方顯示 BossBar 倒數與目前領先者；結束時全服公告前三名，再私訊每個人自己的名次（例如 `1.a 2.c 3.c 7.Cakee_`）；比賽中離線的人上線時補看結果 |
| 寫入 | 公告、開始／結束比賽、加倍活動、發錢／物品／稱號、私訊 |
| 安全 | 只接受主控台／RCON，玩家在遊戲內無法使用 `/ufa`；參數有格式檢查；金額、數量、時長的上限寫在插件設定（`config.yml`），Agent 判斷錯了也超不過；錯誤碼固定（`player_offline`、`inventory_full`、`limit_exceeded`…），Operator 依錯誤碼決定怎麼處理 |
| 測試 | 模擬玩家 Bot_A／B／C：會依設定速度自動釣魚，有虛擬背包、金錢、稱號，讓一個人也能測排名、並列、刷魚、背包滿；預設關閉 |

**4 種比賽**

| 類型 | 怎麼比 | 適合 |
|---|---|---|
| `count` 數量賽 | 限時內釣最多條（可限定只算某種魚） | 玩家分散在不同區域 |
| `length` 長度賽 | 限時內指定魚種的最長一條 | 玩家大多在同一區；新手也有機會 |
| `rare` 稀有度積分賽 | 每條魚依稀有度計分：普通 1、罕見 2、稀有 4、史詩 8、傳說 16、超凡 32、神話 64 | 玩家等級差距大 |
| `first` 搶先賽 | 最先釣到指定魚的人贏，釣到即結束 | 推廣冷門魚 |

同分的人名次相同（例如兩人並列第 1，下一位是第 3）。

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
