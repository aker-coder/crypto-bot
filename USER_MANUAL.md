# CryptoBot 自動化加密貨幣交易系統 — 完整使用說明書 (`USER_MANUAL.md`)

本手冊完全依據專案目前實際程式碼（`backend/`、`frontend/`、`.env.example` 與測試腳本）編寫，提供從零啟動、日常看盤操作、模擬盤／測試網／實盤切換，到策略擴充與故障排除的完整指引。

---

## 目錄
1. [第一章：快速啟動與環境設定 (Quick Start)](#1-快速啟動與環境設定-quick-start)
2. [第二章：日常基本操作指南 (Daily Operations)](#2-日常基本操作指南-daily-operations)
3. [第三章：模擬盤 / 測試網 / 實盤切換指南 (Mode Switching)](#3-模擬盤--測試網--實盤切換指南-mode-switching)
4. [第四章：可擴充項目與二次開發指南 (Extensibility)](#4-可擴充項目與二次開發指南-extensibility)
5. [第五章：常用工具與故障排除 (CLI & Troubleshooting)](#5-常用工具與故障排除-cli--troubleshooting)

---

## 1. 快速啟動與環境設定 (Quick Start)

### 1.1 系統需求
- **作業系統**：Windows 10/11、macOS 或 Linux
- **Python**：`3.11` 以上（建議使用虛擬環境 `.venv`）
- **Node.js**：`18.0` 以上（建議 `20 LTS` 或更新版本，內含 `npm`）

### 1.2 安裝後端與前端套件

請在專案根目錄（`c:\crypto-bot`）開啟終端機（PowerShell 或 Terminal），依序執行以下指令：

#### 步驟 A：建立 Python 虛擬環境並安裝後端套件
```powershell
# 1. 建立虛擬環境（若專案已有 .venv 可略過此行）
python -m venv .venv

# 2. 啟動虛擬環境（Windows PowerShell）
.\.venv\Scripts\Activate.ps1
# （若為 macOS / Linux 請改用：source .venv/bin/activate）

# 3. 安裝後端依賴套件
pip install -r backend/requirements.txt
```

#### 步驟 B：安裝前端套件
```powershell
cd frontend
npm install
cd ..
```

---

### 1.3 建立 `.env` 環境設定檔與欄位說明

請將根目錄的範本檔 `.env.example` 複製一份並命名為 **`.env`**（與 `SPEC.md` 同層，位於 `c:\crypto-bot\.env`）：

```powershell
Copy-Item .env.example .env
```

以下為 `.env` 支援的各欄位完整說明（對應 `backend/config.py`）：

| 環境變數名稱 | 預設值 | 用途與白話說明 |
| :--- | :--- | :--- |
| `BROKER_MODE` | `paper` | 執行環境模式：`paper`（本地模擬盤）、`testnet`（交易所測試網）、`live`（真實資金實盤）。 |
| `LIVE_TRADING_CONFIRM` | *(空白)* | **實盤雙重安全鎖**：僅在 `BROKER_MODE=live` 時必填，必須完全等於 `YES_REAL_MONEY` 才能啟動。 |
| `EXCHANGE_ID` | `binance` | `ccxt` 交易所代碼，支援 `binance`、`bybit` 等 U 本位永續合約交易所。 |
| `API_KEY` | *(空白)* | 交易所 API Key（`paper` 模式不需要；`testnet` 與 `live` 模式必填）。 |
| `API_SECRET` | *(空白)* | 交易所 API Secret（`paper` 模式不需要；`testnet` 與 `live` 模式必填）。 |
| `MAX_POSITION_USDT` | `1000.0` | **單筆最大開倉名目金額硬上限（USDT）**：在 `testnet` / `live` 下單時，若策略算出的倉位價值超過此上限，會自動截斷至該上限以防程式異常重倉。 |
| `DATABASE_URL` | `sqlite+aiosqlite:///backend/data/trading.db` | 非同步資料庫連線字串，預設自動在 `backend/data/trading.db` 建立 SQLite 檔案。 |
| `TELEGRAM_BOT_TOKEN` | *(空白)* | Telegram 機器人 Token（選填；留空時會自動降級為終端機 Console 印出通知，不會報錯）。 |
| `TELEGRAM_CHAT_ID` | *(空白)* | 接收通知的 Telegram 個人或群組 Chat ID（選填）。 |
| `RISK_PER_TRADE` | `0.02` | 單筆交易風險比例（`0.02` 代表每次止損最多虧損當下總淨值的 **2.0%**）。 |
| `MAX_DAILY_LOSS_PCT` | `0.06` | 單日最大虧損熔斷比例（`0.06` 代表當日 UTC 累計虧損或回撤達 **6.0%** 時，當日停止新開倉）。 |
| `MAX_CONCURRENT_POSITIONS` | `3` | 投資組合最多同時持有的幣種倉位數量上限（預設最多同時持倉 3 幣）。 |
| `INITIAL_CAPITAL` | `10000.0` | `paper` 本地模擬盤與回測工具的初始虛擬本金（USDT）。 |

#### 如何設定 Telegram 即時推播通知（選填）
設定完成後，系統會在**開倉、平倉、觸發單日熔斷、按下 Kill Switch、引擎連線異常**時自動發送訊息到手機：
1. 在 Telegram 搜尋官方 **`@BotFather`**，傳送 `/newbot`，依指示命名後會取得一組形如 `123456789:AAF...` 的字串，填入 `TELEGRAM_BOT_TOKEN=`。
2. 點進剛建立的機器人聊天室，按下 **Start（開始）** 並隨意傳送一則訊息（例如 `hi`）。
3. 在瀏覽器開啟 `https://api.telegram.org/bot<你的TOKEN>/getUpdates`（或搜尋 `@userinfobot`），找到 `"chat":{"id": 987654321}` 中的數字（群組可能為負數如 `-100...`），填入 `TELEGRAM_CHAT_ID=`。

---

### 1.4 本機啟動後端與前端的標準指令

日常使用有兩種啟動方式，可依習慣擇一：

#### 方式一：前後端分離啟動（開發與即時預覽最常用，需開兩個終端機視窗）
1. **終端機 1（啟動後端 FastAPI 與 24/7 交易引擎）**：
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
   ```
   > 也可直接執行：`.\.venv\Scripts\python.exe backend/main.py`
2. **終端機 2（啟動前端 Vite 儀表板）**：
   ```powershell
   cd frontend
   npm run dev
   ```
3. 打開電腦瀏覽器前往：**http://localhost:5173**（Vite 已在 `frontend/vite.config.ts` 內建代理，會自動把 `/api` 與 `/ws` 轉發至後端 `127.0.0.1:8000`）。

#### 方式二：單一連接埠整合模式（由後端直接託管打包好的前端與 PWA）
`backend/main.py` 已內建靜態檔案託管功能，只要先建置一次前端，之後**只需啟動後端一個程式**即可同時提供 API、WebSocket 與完整網頁：
```powershell
# 1. 打包前端（產生 frontend/dist 與 PWA Service Worker）
cd frontend
npm run build
cd ..

# 2. 啟動後端
.\.venv\Scripts\python.exe backend/main.py
```
打開電腦瀏覽器前往：**http://127.0.0.1:8000** 即可直接看盤（**注意**：請勿在瀏覽器網址列輸入 `0.0.0.0:8000`，Windows 瀏覽器無法直接瀏覽 `0.0.0.0`）。

---

### 1.5 手機看盤設定（同 Wi-Fi 連線 + PWA 加入主畫面）

本系統前端採用響應式設計（RWD）與 `vite-plugin-pwa`，支援手機全螢幕獨立視窗操作。

#### 第一步：查詢電腦的區域網路 IP
1. 確保**手機與電腦連上同一個 Wi-Fi**。
2. 在電腦 PowerShell 輸入：
   ```powershell
   ipconfig
   ```
3. 找到目前連線網卡（Wi-Fi 或乙太網路）下的 **`IPv4 位址`**，例如：`192.168.1.105`。
4. **Windows 防火牆放行確認**：首次啟動 Python / Node 時若跳出「Windows 安全性警訊」，請勾選「私人網路」並允許存取。若手機連不上，可在系統管理員 PowerShell 放行連接埠：
   ```powershell
   # 若使用方式二（單一 Port 8000，推薦手機 PWA 使用）：
   New-NetFirewallRule -DisplayName "CryptoBot-8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow
   ```

#### 第二步：在手機瀏覽器開啟儀表板
- 若使用**方式二**（已執行過 `npm run build` 並啟動後端）：在手機瀏覽器輸入 `http://192.168.1.105:8000`（請替換為你的電腦 IPv4）。
- 若使用**方式一**（同時開著 `npm run dev`，其預設已帶 `--host`）：在手機瀏覽器輸入 `http://192.168.1.105:5173`。

#### 第三步：透過 PWA「加入主畫面」當成原生 App 使用
- **iPhone / iPad (Safari)**：
  1. 用 **Safari** 開啟上述網址（例如 `http://192.168.1.105:8000`）。
  2. 點擊底部工具列的 **「分享」圖示**（方框向上箭頭）。
  3. 往下滑點選 **「加入主畫面」(Add to Home Screen)** -> 點擊右上角 **「新增」**。
  4. 從桌面打開 **CryptoBot** 圖示，即可隱藏瀏覽器網址列，以獨立黑底全螢幕模式看盤。
- **Android (Chrome)**：
  1. 用 **Chrome** 開啟上述網址。
  2. 點擊右上角 **`⋮` 選單** -> 點選 **「加到主畫面」** 或 **「安裝應用程式」**。
  > **小提示**：瀏覽器安全規範下，完整的離線 Service Worker 僅在 `localhost` 或 `HTTPS`（如未來部署上雲或透過 Tailscale HTTPS）啟用；但在區域網路 `HTTP` 下，「加入主畫面」依然會讀取 `manifest.webmanifest` 的 `standalone` 設定，作為桌面快捷 App 使用。

---

## 2. 日常基本操作指南 (Daily Operations)

### 2.1 儀表板導覽（電腦版 vs 手機版）

#### 電腦版多欄式佈局（螢幕寬度 `1024px` 以上）
- **全域頂部列 (Top Header)**：系統名稱與策略週期標籤（`V4-EMA100 · 4H`）、引擎心跳狀態燈號、環境模式標籤、四大幣種即時價格跑馬燈（寬螢幕顯示）、右上角紅色 **`KILL SWITCH`** 按鈕。
- **頂部四大指標卡 (`MetricCards`)**：
  1. **總資產 (Total Equity)**：可用餘額 + 未實現浮動損益。
  2. **今日損益 (Daily PnL)**：當日 UTC 淨值變化金額與百分比（若觸發單日虧損熔斷會顯示紅色 `熔斷中` 標籤）。
  3. **未實現損益 (Floating)**：目前持倉即時浮動損益與今日已實現損益。
  4. **目前持倉 (Positions)**：目前持倉數 / 最大同時持倉上限（例如 `1 / 3 倉`）與目前單筆風險比例。
- **左側主視覺區（8 欄寬）**：
  - **4H K 線與指標圖表 (`ChartPanel`)**：主圖（K 線 + 天藍色 `EMA(100)` + 買賣進出場標記）與下方同步縮放的 `RSI(14)` 動能副圖。
  - **帳戶資金曲線 (`EquityCurvePanel`)**：系統每 60 秒與每次開平倉自動記錄的淨值走勢圖。
- **右側控制與即時狀態欄（4 欄寬）**：
  - **策略引擎控制 (`StrategyControls`)**：啟動／暫停按鈕、動態風控與策略參數表單。
  - **即時持倉部位 (`PositionsPanel`)**：顯示各持倉方向（`LONG` / `SHORT`）、開倉均價、最新現價、數量、目前止損價（若移動止損已跨過成本價，會顯示藍色 `已鎖利移動止損` 標籤）。點擊任一持倉卡片可立刻切換左側 K 線圖至該幣種。
  - **系統即時日誌 (`LogConsole`)**：即時滾動顯示引擎初始化、訊號觸發、移動止損上移、風控攔截與錯誤重連紀錄。
- **底部全寬區**：**歷史平倉紀錄表格 (`TradesHistory`)**。

#### 手機版 RWD 佈局（底部 4 個導覽分頁 Tab）
在手機螢幕上，畫面底部固定有 4 個快速切換分頁：
1. **`總覽`**：集中顯示四大資產指標卡、資金曲線、即時持倉（點擊持倉會自動跳轉至該幣種圖表）與系統日誌。
2. **`圖表`**：專為觸控拖曳與雙指縮放優化的高可視度 4H K 線圖與 `RSI(14)` 副圖。
3. **`倉位/紀錄`**（有持倉時圖示右上角會顯示綠色數字徽章）：上方為即時持倉，下方自動轉為**無水平捲動條的手機專用卡片式歷史平倉清單**。
4. **`控制`**：提供引擎啟動／暫停、動態風控參數修改、大顆紅色 **`緊急暫停並一鍵市價全平 (KILL SWITCH)`** 按鈕與系統日誌。

---

### 2.2 引擎狀態燈號與環境標籤說明

頂部列左上方有兩顆並排的膠囊標籤，操作前請務必先確認：

#### A. 引擎心跳狀態燈號
| 燈號文字 | 顏色表現 | 代表意義 |
| :--- | :--- | :--- |
| **`RUNNING`** | 綠色呼吸閃爍 + 心跳時間 | **正常運行中**：每 10 秒更新即時報價與止損監控，並於每根 4H K 線收盤時自動評估新進場訊號與移動止損。 |
| **`PAUSED`** | 黃色恆亮 | **已暫停新開倉**：不再評估任何新進場訊號；但**既有持倉仍持續每 10 秒監控止損與 4H 移動止損保護**。 |
| **`KILLED`** | 紅色恆亮 | **緊急熔斷狀態**：已執行過 Kill Switch，所有倉位已強制平倉且禁止任何新交易，需手動解除。 |
| **`DISCONNECTED`** | 紅色斷線圖示閃爍 | **前後端連線中斷**：網頁連不到後端 `/ws/live`（可能後端未啟動或網路瞬斷），前端會以 1s → 2s → 4s... 最長 15s 自動嘗試重連。 |

#### B. 環境模式標籤（防止看錯環境誤操作）
| 環境標籤 | 顏色表現 | 代表意義 |
| :--- | :--- | :--- |
| **`PAPER`** | 藍色標籤 | **本地模擬盤**：使用真實公開行情，但在本地 SQLite 以虛擬資金模擬撮合，無任何交易所 API 下單。 |
| **`TESTNET`** | 黃色標籤 | **交易所測試網**：強制啟用 `ccxt` Sandbox 模式，使用交易所測試網虛擬合約資金真實發送 API 訂單。 |
| **`LIVE`** | **紅色閃爍警示框** | **真錢實盤模式**：直接連接正式交易所合約帳戶下單，每一筆皆為真實資金！ |

---

### 2.3 策略與風控日常操作

1. **啟動 / 暫停引擎**：
   - 在「策略引擎控制」區塊點擊 **`暫停引擎`**（發送 `POST /api/engine/toggle`），即可隨時阻止系統開新倉（例如重大新聞公布前）。想恢復時點擊 **`啟動引擎`** 即可，無須重啟後端程式。
2. **即時調整風控與策略參數（免重啟熱更新）**：
   - 點選單筆風險快捷鍵（`1.0%`、`1.5%`、`2.0%`、`3.0%`）或直接輸入以下四項欄位：
     - **單筆風險 (%)**：建議維持 `1.0%` ~ `2.5%`（系統限制 `0.1%` ~ `20%`）。系統會自動依止損距離計算下單顆數：$\text{倉位數量} = \frac{\text{當前總淨值} \times \text{單筆風險比例}}{|\text{進場價} - \text{初始止損價}|}$。
     - **每日熔斷上限 (%)**：預設 `6.0%`（範圍 `1%` ~ `50%`）。
     - **最多同時持倉數**：預設 `3`（範圍 `1` ~ `10`）。
     - **ADX(14) 趨勢門檻**：預設 `20`（範圍 `0` ~ `60`，數值越高代表只在強趨勢進場、過濾盤整）。
   - 點擊 **`套用參數設定 (PATCH /api/config)`**，出現綠色「已套用更新」即立刻生效。
3. **查看 4H K 線、指標與買賣標記**：
   - 點擊圖表上方的幣種按鈕（`BTC/USDT`、`ETH/USDT`、`SOL/USDT`、`BNB/USDT`）即可切換圖表。
   - 滑鼠移至 K 線上（或手機觸控長按滑動），圖表上方數值列會即時顯示該根 K 線的 `O / H / L / C`、天藍色 **`EMA(100)`**、紫色 **`RSI(14)`** 與橘黃色 **`ADX(14)`**。
   - 最新一根尚未收線的 K 線會標示 **`FORMING (不參與訊號判定)`**——這是本系統嚴格遵守「**零未來函數 (Zero Look-ahead Bias)**」的設計，策略只會在 4H K 線確認收盤後才判定進出場與移動止損。
   - 圖表上的歷史交易標記：
     - 綠色向上箭頭 `BUY`：多單進場。
     - 紅色向下箭頭 `SELL`：空單進場。
     - 圓點 `EXIT (+金額 / -金額)`：平倉出場點與該筆淨損益。

---

### 2.4 緊急煞車 (Kill Switch) 機制與事後恢復步驟

當遇到極端黑天鵝行情或發現異常時，點擊頂部列右上角（或手機版「控制」分頁底部）的紅色 **`KILL SWITCH`** 按鈕，會跳出二次確認視窗，按下 **`確認緊急全平`** 後系統會依序執行（`POST /api/engine/kill-switch`）：

1. **鎖死引擎**：立刻將引擎狀態切換為 `KILLED`，並啟動 `RiskManager` 全域鎖，阻斷一切後續開倉。
2. **撤銷掛單（`testnet` / `live` 模式）**：對所有持倉與掛單幣種呼叫 `cancel_all_orders()`，撤銷交易所上所有未成交掛單與原生止損單。
3. **市價強制全平**：
   - 在 `testnet` / `live` 模式：自動向交易所查詢最新實際持倉（`fetch_positions`），對每一筆持倉送出反向 **`reduceOnly=True` 市價單**全數平倉。
   - 在 `paper` 模式：抓取最新即時報價，將所有本地模擬持倉立刻以市價結算平倉。
4. **寫入紀錄與推播通知**：將所有平倉紀錄標記為 `KILL_SWITCH` 寫入 SQLite、更新資產快照，並透過 WebSocket 與 Telegram 發送緊急平倉報告。

#### 事後如何安全恢復運作？
1. **先排查原因**：查看儀表板「系統日誌 (`LogConsole`)」；若在 `testnet` 或 `live` 模式，請**先登入交易所 App／網頁後台**，親眼確認所有合約持倉與當前委託單皆已清空歸零。
2. **手動解除熔斷**：確認市場與帳戶安全後，前往儀表板「策略引擎控制」區塊，點擊綠色的 **`解除熔斷並啟動`** 按鈕，引擎燈號即會由 `KILLED` 變回綠燈 `RUNNING`，重新開始監控下一根 4H 收盤訊號。

---

## 3. 模擬盤 / 測試網 / 實盤切換指南 (Mode Switching)

### 3.1 三種運行模式完整對比

| 比較項目 | `paper`（本地模擬盤，預設） | `testnet`（交易所測試網） | `live`（真實資金實盤） |
| :--- | :--- | :--- | :--- |
| **頂部環境標籤** | 藍色 `PAPER` | 黃色 `TESTNET` | **紅色閃爍 `LIVE`** |
| **行情資料來源** | 交易所真實公開即時行情 | 交易所真實公開即時行情 | 交易所真實公開即時行情 |
| **資金來源** | `.env` 設定的 `INITIAL_CAPITAL` 虛擬資金 | 交易所測試網發放的免費測試 USDT | **你在交易所合約帳戶的真實 USDT** |
| **下單與止損執行者** | 本地 `PaperBroker` 模擬撮合（含 0.06% 手續費 + 0.05% 滑價） | `LiveBroker` 強制 `set_sandbox_mode(True)` 送往交易所測試網，並掛出原生 `reduceOnly` 止損單 | `LiveBroker` 直接送往正式交易所撮合，並掛出**交易所原生 `reduceOnly` 止損單** |
| **API Key 需求** | 不需要 | 需要**測試網專用** API Key / Secret | 需要**正式站** API Key / Secret |
| **雙重安全鎖** | 無 | 無 | **必須設定 `LIVE_TRADING_CONFIRM=YES_REAL_MONEY`** |
| **真錢風險等級** | **零風險**（純本地演練） | **零風險**（驗證 API 權限、精準度與原生止損流程） | **高風險（真金白銀盈虧自負）** |

---

### 3.2 一步步切換教學

> **重要提醒**：每次修改 `.env` 的 `BROKER_MODE` 後，都必須**關閉並重新啟動後端程式**才會生效。切換不同模式前，建議先備份或清空舊的 `backend/data/trading.db`（詳見第五章 5.2 節），避免模擬盤的歷史損益與測試網／實盤混在同一張資金曲線上。

#### 階段一：從 `paper` 切換到交易所 `testnet`（強烈建議至少跑 3~7 天）

1. **申請測試網帳號與 API Key**：
   - **Bybit Testnet**（推薦，介面與正式站一致）：
     1. 前往 `https://testnet.bybit.com` 註冊測試網帳號並登入。
     2. 在資產頁面領取免費測試幣（將測試 `USDT` 劃轉至統一交易帳戶／合約帳戶）。
     3. 前往右上角「API 管理」建立新金鑰 -> 選擇系統產生 API 金鑰 -> 勾選「讀寫」與「合約 / 統一交易訂單與持倉」權限 -> 複製 `API Key` 與 `API Secret`。
   - **Binance Futures Testnet**：
     1. 前往 `https://testnet.binancefuture.com` 註冊並登入，帳號預設會附帶測試用 USDT。
     2. 在頁面下方點擊「API Key」分頁，複製產生的測試網 `API Key` 與 `API Secret`。
2. **修改根目錄 `.env` 檔案**：
   ```dotenv
   BROKER_MODE=testnet
   LIVE_TRADING_CONFIRM=

   # 依你申請的測試網填寫 bybit 或 binance
   EXCHANGE_ID=bybit
   API_KEY=填入你的測試網_API_KEY
   API_SECRET=填入你的測試網_API_SECRET

   # 單筆最大開倉名目上限（USDT）
   MAX_POSITION_USDT=1000.0
   ```
3. **重啟後端並確認燈號**：
   - 啟動後端時，終端機會印出：`LiveBroker (bybit/TESTNET) initialized | Balance: $... | Reconciled Positions: ...`。
   - 打開網頁儀表板，確認頂部列顯示黃色的 **`TESTNET`** 標籤，且「總資產」已正確顯示你在測試網的 USDT 餘額。

---

#### 階段二：從 `testnet` 切換到真錢 `live` 實盤

當你在 `testnet` 確認開倉、交易所原生止損掛單、4H 移動止損改單與 Kill Switch 平倉皆運作順暢後，再進行以下步驟切入實盤：

1. **準備正式交易所 API Key**（請先完成下方 3.3 節的安全檢查清單！）。
2. **修改根目錄 `.env` 檔案**：
   ```dotenv
   # 1. 切換為實盤模式
   BROKER_MODE=live

   # 2. 解開實盤雙重安全鎖（少一個字或大小寫不符都會拒絕啟動！）
   LIVE_TRADING_CONFIRM=YES_REAL_MONEY

   # 3. 正式站交易所與 API 金鑰
   EXCHANGE_ID=bybit
   API_KEY=填入你的正式站_API_KEY
   API_SECRET=填入你的正式站_API_SECRET

   # 4. 設定單筆最大開倉金額硬上限（建議初期先設小額，如 100 ~ 300 USDT）
   MAX_POSITION_USDT=200.0
   RISK_PER_TRADE=0.01
   ```
   > **安全防護說明**：
   > - **雙重安全鎖**：若 `BROKER_MODE=live` 但未填寫 `LIVE_TRADING_CONFIRM=YES_REAL_MONEY`，後端在載入設定時就會直接拋出 `LIVE TRADING BLOCKED BY SAFETY INTERLOCK` 並立刻終止程式。
   > - **`MAX_POSITION_USDT` 硬上限**：就算帳戶有 `10,000 USDT`，若將 `MAX_POSITION_USDT` 設為 `200.0`，任何單筆開倉名目價值（$\text{下單顆數} \times \text{價格}$）最多只會下到 `200 USDT` 等值的合約，防止因參數誤設而意外重倉。
3. **重啟後端並確認紅色警示燈**：
   - 打開儀表板，頂部列會出現**紅色閃爍的 `LIVE` 警示標籤**，代表目前已連線真錢帳戶。

---

### 3.3 實盤安全檢查清單 (Pre-flight Checklist)

在正式啟動 `BROKER_MODE=live` 前，請逐項打勾確認：

- [ ] **1. 絕對關閉 API Key「提幣 (Withdrawal)」權限**：在交易所建立 API Key 時，**只能勾選「讀取 (Read)」與「合約交易 (Contract / Futures Trading)」**，絕對不可勾選提幣或轉帳權限。
- [ ] **2. 綁定固定 IP 白名單**：強烈建議在交易所 API Key 設定中填入你執行後端主機／VPS 的固定公網 IP（若家用網路為浮動 IP，切勿將 API Key 外洩，並建議盡早移至固定 IP 的 VPS）。
- [ ] **3. 確認交易所合約持倉模式為「單向持倉模式 (One-Way Mode)」**：
  - 本系統 `LiveBroker` 採用標準單向持倉的 `reduceOnly=True` 止損與平倉指令。請登入交易所合約介面（設定 -> 持倉模式），確認為 **「單向持倉 (One-Way Mode)」**，**不可**設為「雙向持倉／對沖模式 (Hedge Mode)」，否則交易所會報 `positionIdx` / `positionSide` 不符而拒單。
- [ ] **4. 預先設定合理的槓桿倍數與保證金模式**：
  - 系統不會擅自竄改你在交易所設定的槓桿倍數。請先在交易所網頁／App 將交易幣種（`BTCUSDT`、`ETHUSDT`、`SOLUSDT`、`BNBUSDT`）設為全倉（Cross）或逐倉（Isolated），並將槓桿調至保守倍數（建議 **2x ~ 5x** 即可，切勿開 50x/100x 高槓桿以免插針強平早於止損單觸發）。
- [ ] **5. 確認每筆交易金額大於交易所最小下單門檻**：
  - 交易所對各幣種皆有最小下單量（例如 BTC 約 `0.001 BTC`、最低名目價值 `5 ~ 100 USDT`）。若 `MAX_POSITION_USDT` 或帳戶本金過小導致換算顆數低於交易所 `min_amount` / `min_cost`，`LiveBroker` 會安全攔截並記錄 `Order rejected before submission`。
- [ ] **6. 檢查啟動時的持倉同步 (Reconciliation) 日誌**：
  - 啟動後端時，請看終端機或網頁 `LogConsole` 的 `ENGINE_INIT` 與 `Reconciled Positions` 數量，確認與交易所目前實際持倉完全一致。

---

## 4. 可擴充項目與二次開發指南 (Extensibility)

本專案嚴格遵循**策略同構 (Strategy Parity)** 與模組解耦原則：同一套策略類別不需要改任何一行程式碼，就能同時跑在 `BacktestBroker`（歷史回測）、`PaperBroker`（模擬盤）與 `LiveBroker`（測試網／實盤）。

### 4.1 新增自訂策略（繼承 `BaseStrategy`）

所有策略都位於 `backend/strategies/` 目錄下，並繼承 `backend/strategies/base.py` 的 `BaseStrategy`。

#### 第一步：建立新策略檔案（例如 `backend/strategies/my_breakout.py`）
實作 `calculate_indicators(df)` 與 `generate_signal(df)` 兩個方法，並務必呼叫 `self.get_closed_candles(df)` 確保只讀取已收盤 K 線：

```python
from __future__ import annotations
import pandas as pd
from backend.config import settings
from backend.core.models import Signal
from backend.strategies.base import BaseStrategy


class MyBreakoutStrategy(BaseStrategy):
    def __init__(self, lookback: int = 20, atr_period: int = 14) -> None:
        self.lookback = lookback
        self.atr_period = atr_period

    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if out.empty:
            return out

        # 計算前 N 根最高/最低通道（shift(1) 避免當根包含自己）
        out["donchian_high"] = out["high"].rolling(self.lookback).max().shift(1)
        out["donchian_low"] = out["low"].rolling(self.lookback).min().shift(1)

        # 計算 ATR(14) 供引擎移動止損與初始止損使用（欄位命名 atr_14 可與引擎移動止損無縫接軌）
        prev_close = out["close"].shift(1)
        tr = pd.concat(
            [
                out["high"] - out["low"],
                (out["high"] - prev_close).abs(),
                (out["low"] - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        out["atr_14"] = tr.ewm(alpha=1.0 / self.atr_period, adjust=False, min_periods=self.atr_period).mean()
        return out

    def generate_signal(self, df: pd.DataFrame) -> Signal:
        # 關鍵：只取已確認收盤的 K 線（排除正在跳動的未收盤 K 線）
        closed_df = self.get_closed_candles(df)
        symbol = str(closed_df["symbol"].iloc[-1]) if not closed_df.empty else settings.default_symbol

        if len(closed_df) < self.lookback + 2:
            return Signal(symbol=symbol, action="HOLD", entry_price=0.0, reason="Warmup", timestamp=0)

        if "donchian_high" not in closed_df.columns:
            closed_df = self.calculate_indicators(closed_df)

        curr = closed_df.iloc[-1]
        ts = int(curr["timestamp"])
        close_px = float(curr["close"])
        atr = float(curr["atr_14"]) if not pd.isna(curr["atr_14"]) else 0.0

        if pd.isna(curr["donchian_high"]) or atr <= 0:
            return Signal(symbol=symbol, action="HOLD", entry_price=close_px, reason="Warmup", timestamp=ts)

        if close_px > float(curr["donchian_high"]):
            return Signal(
                symbol=symbol,
                action="BUY",
                entry_price=close_px,
                stop_loss=close_px - 2.0 * atr,
                take_profit=None,          # 設為 None 即可啟用 ATR 移動止損，或填入固定止盈價
                trailing_stop_mult=2.5,
                reason=f"Breakout above {self.lookback}-bar high",
                timestamp=ts,
            )

        return Signal(symbol=symbol, action="HOLD", entry_price=close_px, reason="No signal", timestamp=ts)
```

#### 第二步：掛載到回測與即時交易引擎
- **先跑歷史回測驗證**：在 `backend/run_backtest.py` 的 `_run_full_suite()` 中，將 `strategy = EmaRsiAtrStrategy()` 替換為 `strategy = MyBreakoutStrategy()`。
- **掛載至即時引擎**：在 `backend/core/engine.py` 的 `TradingEngine.__init__`（或 `backend/main.py` 建立 `TradingEngine(strategy=MyBreakoutStrategy())` 時）傳入新策略實例即可。
  > 註：若前端 K 線圖仍想顯示藍色均線與紫色 RSI 副圖，可在自訂策略的 `calculate_indicators()` 中一併保留 `ema_100` 與 `rsi_14` 欄位（未計算時前端會自動隱藏該線條而不會當機）。

---

### 4.2 增減交易幣種與 K 線週期

你可以在**完全不改程式碼**的情況下透過 `.env` 覆寫，或直接修改 `backend/config.py` 的預設值（第 61~66 行）：

- **方法 A：直接在 `.env` 新增設定（Pydantic 支援 JSON 陣列格式）**
  ```dotenv
  DEFAULT_SYMBOLS=["BTC/USDT","ETH/USDT","SOL/USDT","BNB/USDT","XRP/USDT"]
  DEFAULT_TIMEFRAME=1h
  ```
- **方法 B：修改 `backend/config.py` 預設清單**
  ```python
  default_symbols: list[str] = Field(
      default=["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"],
      description="Target multi-symbol portfolio universe",
  )
  default_timeframe: str = Field(default="4h", description="Default OHLCV timeframe")
  ```
  支援所有 `ccxt` 標準週期字串（例如 `15m`、`1h`、`4h`、`1d`），修改後重啟後端，前端頂部標籤與幣種切換按鈕會自動跟著後端 `/api/status` 回傳的清單動態產生！

---

### 4.3 更換交易所

本系統底層行情抓取（`backend/core/data_feed.py`）與實盤下單（`backend/brokers/live_broker.py`）皆透過 `ccxt` / `ccxt.async_support` 統一介面實作：
- 只需在 `.env` 修改 `EXCHANGE_ID=`：
  - `EXCHANGE_ID=binance`（幣安 U 本位永續合約）
  - `EXCHANGE_ID=bybit`（Bybit V5 USDT 永續合約）
- 若切換至其他 `ccxt` 支援的線性合約交易所（如 `okx`、`bitget`），請先用 `BROKER_MODE=testnet` 驗證該交易所對 `create_order(..., params={"stopLossPrice": ..., "reduceOnly": True})` 的相容性後再投入實盤。

---

### 4.4 資料庫無痛升級（從 SQLite 切換至 MySQL）

專案在 `backend/db/schemas.py` 與 `backend/db/database.py` 已採用 SQLAlchemy 2.0 非同步 ORM 跨資料庫設計（非 SQLite 時會自動開啟 `pool_pre_ping=True` 與 `pool_recycle=1800` 防斷線重連）：

1. 在虛擬環境安裝非同步 MySQL 驅動程式：
   ```powershell
   .\.venv\Scripts\pip.exe install aiomysql cryptography
   ```
2. 在你的 MySQL 伺服器建立一個空資料庫：
   ```sql
   CREATE DATABASE crypto_bot CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   ```
3. 修改 `.env` 中的 `DATABASE_URL`：
   ```dotenv
   DATABASE_URL=mysql+aiomysql://使用者帳號:密碼@127.0.0.1:3306/crypto_bot
   ```
4. 重新啟動後端，系統啟動時的 `init_db()` 會自動在 MySQL 建立 `trades`、`equity_snapshots` 與 `system_logs` 三張資料表與索引，無須手動執行建表 SQL。

---

### 4.5 24/7 上雲部署建議（VPS 後端 + 靜態託管前端）

若要全年無休 24 小時穩定自動交易，建議從家用電腦遷移至雲端：

1. **後端部署至常駐 Linux VPS（如 AWS Lightsail、GCP、DigitalOcean、Vultr 東京或新加坡機房）**：
   - 使用 `systemd` 或 Docker 設定開機自啟與崩潰自動重啟（`Restart=always`）。
   - **時間同步**：確保 VPS 開啟 `chrony` 或 `systemd-timesyncd`（NTP 校時），避免交易所 API 因時間戳誤差（`Timestamp for this request is outside of the recvWindow`）而拒單。
   - **機密保護**：將 `.env` 權限鎖定為 `chmod 600 .env`，並把 VPS 的固定公網 IP 綁進交易所 API Key 的 IP 白名單。
2. **單機一體部署 vs 前後端分離（Vercel）注意事項**：
   - **最簡單安全做法（推薦個人自用）**：直接在 VPS 上執行 `npm run build`，讓 FastAPI 一併託管前端，並搭配 **Tailscale（私人加密內網 VPN）** 或 **Nginx Basic Auth + HTTPS** 連線看盤，如此完全不必將 `/api/engine/kill-switch` 與 `/api/config` 暴露在公開網際網路上。
   - **若要將前端獨立部署至 Vercel / Cloudflare Pages**：
     - `frontend/src/lib/api.ts` 已內建支援環境變數：在 Vercel 專案設定中新增 `VITE_API_URL=https://api.你的網域.com`（以及選填 `VITE_WS_URL=wss://api.你的網域.com/ws/live`）。
     - **HTTPS / WSS 強制要求**：Vercel 網頁走 `https://`，瀏覽器會阻擋不安全的 `http://` 與 `ws://`（Mixed Content 錯誤），因此你的 VPS 後端前面**必須**掛一層 Nginx 或 Caddy 反向代理提供 `HTTPS` 與 `WSS`（記得在 Nginx 加入 `Upgrade` 與 `Connection "upgrade"` WebSocket 標頭）。
     - **CORS 與存取控管**：在後端 `.env` 將 `CORS_ORIGINS=["https://你的專案.vercel.app"]` 收斂至你的前端網址，並務必在反向代理層加上存取驗證（如 Cloudflare Access 或 Basic Auth），防止陌生人呼叫你的 API。

---

## 5. 常用工具與故障排除 (CLI & Troubleshooting)

### 5.1 專案內建可執行工具與測試指令總表

請在專案根目錄（`c:\crypto-bot`）下使用虛擬環境 Python 執行：

#### 1. 多幣種歷史回測工具 (`backend/run_backtest.py`)
自動下載（並快取於 `backend/data/*.parquet` 與 `*.csv`）近兩年歷史 K 線，同時輸出單幣種（`4h` vs `1h`）與 4 幣共享資金池投資組合的完整績效報表（總報酬、勝率、獲利因子 PF、最大回撤 MDD、風報比與交易明細）：

```powershell
# 使用預設參數執行 2 年 (730 天) 4 幣投資組合回測
.\.venv\Scripts\python.exe backend/run_backtest.py

# 自訂幣種、天數、初始資金與單筆風險比例，並強制重新從交易所下載最新歷史資料
.\.venv\Scripts\python.exe backend/run_backtest.py --symbols BTC/USDT ETH/USDT --days 365 --capital 20000 --risk-per-trade 0.015 --refresh
```
支援參數一覽：
- `--exchange`：交易所代碼（預設 `binance`）
- `--symbols`：回測幣種清單（空白分隔，預設 `BTC/USDT ETH/USDT SOL/USDT BNB/USDT`）
- `--days`：回測天數（預設 `730`）
- `--cache-format`：本地快取格式 `parquet`（預設）或 `csv`
- `--capital`：初始本金（預設讀取 `INITIAL_CAPITAL` `10000.0`）
- `--risk-per-trade`：單筆風險比例（預設讀取 `RISK_PER_TRADE` `0.02`）
- `--daily-max-loss`：單日虧損熔斷比例（預設讀取 `MAX_DAILY_LOSS_PCT` `0.06`）
- `--max-positions`：最大同時持倉數（預設讀取 `MAX_CONCURRENT_POSITIONS` `3`）
- `--sample-trades`：終端機列印最近幾筆交易範例（預設 `10`）
- `--refresh`：忽略本地快取，強制向交易所重新抓取歷史 K 線

#### 2. 各階段自動化驗證測試腳本
```powershell
# Phase 1 單元測試：驗證指標零未來函數、未收盤 K 線過濾、ADX 濾網、倉位計算與移動止損邏輯
.\.venv\Scripts\python.exe -m unittest backend.tests.test_phase1 -v

# Phase 2 整合測試：In-process 驗證 FastAPI REST API、WebSocket 推播、PaperBroker 斷電重啟恢復與 Telegram 降級（內建 28 秒防卡死保護）
.\.venv\Scripts\python.exe backend/test_phase2.py

# Phase 4 實盤安全與 Mock 下單測試：驗證實盤雙重安全鎖、Testnet Sandbox、精準度轉換、MAX_POSITION_USDT 上限、原生 reduceOnly 止損與移動止損改單、啟動對帳及 Kill Switch（內建 20 秒防卡死保護）
.\.venv\Scripts\python.exe test_phase4.py
```

---

### 5.2 常見問題排解 (Troubleshooting)

#### Q1：我想把模擬盤 (`paper`) 的歷史交易與資金曲線全部清空重來，該怎麼做？
本系統使用 SQLite 的 **WAL (Write-Ahead Logging)** 高效能模式，因此資料庫最多會有 **3 個相關檔案**。請依序執行：
1. **先關閉後端程式**（在執行後端的終端機按 `Ctrl + C` 停止）。
2. 若想保留舊紀錄，先將 `backend/data/trading.db` 複製到別處備份。
3. 刪除 `backend/data/` 目錄下的以下三個檔案（**請三個一併刪除，不可只刪 `.db` 而留下 `-wal`**，否則會造成資料庫損毀）：
   ```powershell
   Remove-Item backend\data\trading.db, backend\data\trading.db-wal, backend\data\trading.db-shm -ErrorAction SilentlyContinue
   ```
   > 註：同目錄下的 `.parquet` 與 `.csv` 是歷史 K 線快取，保留即可，不必刪除。
4. 重新啟動後端，系統會自動建立全新的空白資料庫，模擬盤本金也會回到 `INITIAL_CAPITAL`（預設 `$10,000.00`）。

#### Q2：如果半夜遇到交易所 API 逾時、網路瞬斷或維護，系統會卡死或失去止損保護嗎？
不會，系統具備三層防護機制：
1. **嚴格 10 秒 Timeout**：所有對外請求（`DataFeed`、`LiveBroker` 與 `TelegramNotifier`）皆強制設定 `10 秒` 逾時上限，絕不會無限期卡住事件迴圈。
2. **指數退避自動重連 (Exponential Backoff)**：當 `TradingEngine` 偵測到網路或 API 例外時，會自動以 `2秒 → 4秒 → 8秒 → 16秒 → 32秒 → 最高 60秒` 的間隔循環重試，寫入 `RECONNECT_BACKOFF` 日誌，並在第 `1`、`5`、`15` 次連續失敗時發送 Telegram 警報；一旦網路恢復即自動歸零計數器並繼續運作。
3. **交易所端原生止損單保護**：在 `testnet` 與 `live` 模式下，開倉當下就已在交易所伺服器掛好 `reduceOnly` 的原生 Stop-Market 止損單——**就算你的電腦斷電或網路完全中斷，只要價格觸及止損價，交易所撮合引擎依然會自動幫你執行止損平倉**；等你的後端重新連上啟動時，`LiveBroker.initialize()` 會自動透過 `fetch_positions()` 對帳並將本地 SQLite 同步至最新狀態。

#### Q3：前端左上角一直顯示紅色的 `DISCONNECTED`（連不到 WebSocket）怎麼檢查？
請依序檢查以下 4 點：
1. **確認後端是否已啟動**：打開瀏覽器測試 `http://127.0.0.1:8000/api/status`，若打不開代表後端尚未啟動或啟動失敗（例如設了 `BROKER_MODE=live` 卻沒填安全確認碼，請看後端終端機報錯訊息）。
2. **檢查瀏覽器網址是否誤用了 `0.0.0.0`**：後端啟動訊息雖顯示綁定 `0.0.0.0:8000`（代表允許所有網卡連入），但在本機瀏覽器請務必輸入 **`http://127.0.0.1:8000`** 或 **`http://localhost:5173`**，切勿在瀏覽器開啟 `http://0.0.0.0:8000`。
3. **手機跨 Wi-Fi 連線失敗**：
   - 確認手機沒有連到訪客 Wi-Fi（Guest Wi-Fi 通常開啟了 AP Isolation 隔離裝置互連）或開啟了手機行動數據／VPN。
   - 確認 Windows 防火牆已允許 `8000`（或 `5173`）連接埠連入（參見第一章 1.5 節）。
4. **雲端前後端分離部署時**：打開瀏覽器 `F12` Console，若看到 `Mixed Content` 或 `SecurityError`，代表前端為 `https://` 但 `VITE_API_URL` / `VITE_WS_URL` 填成了未加密的 `http://` 或 `ws://`，請改為經過 SSL 憑證反向代理的 `https://` 與 `wss://`。
