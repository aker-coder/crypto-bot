# 免費雲端部署指南 (`DEPLOY_FREE.md`)

本指南採用 **零成本 24/7 架構**：
- **後端 (FastAPI + 交易引擎 + SQLite)**：部署於免費 Linux 雲端主機（如 Oracle Cloud Always Free VM 或 Azure Free Tier Ubuntu VM），透過 Docker `restart: unless-stopped` 24/7 常駐運行。
- **HTTPS / WSS 加密通道**：透過內建的 `cloudflared` Quick Tunnel 將 `http://backend:8000` 免費轉為 `https://` 與 `wss://`（無須購買網域，也無須開放雲端主機 `8000` 防火牆埠）。
- **前端 (React + Vite PWA)**：部署於 **Vercel** 免費方案。

---

## 1. Linux 雲端主機安裝 Docker 並啟動後端

SSH 登入你的 Ubuntu 雲端主機後，依序執行以下指令：

```bash
# 1. 一鍵安裝 Docker Engine 與 Docker Compose Plugin
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
newgrp docker

# 2. 下載專案並進入目錄
git clone <你的_GITHUB_REPO_網址> crypto-bot
cd crypto-bot

# 3. 建立環境變數檔與持久化資料夾
cp .env.example .env
mkdir -p data
```

編輯 `.env` 填入基本設定（預設 `BROKER_MODE=paper` 模擬盤即可直接測試）：

```bash
nano .env
```

```env
BROKER_MODE=paper
ALLOWED_ORIGINS=*
# 若有 Telegram 通知可選填：
# TELEGRAM_BOT_TOKEN=...
# TELEGRAM_CHAT_ID=...
```

啟動後端容器（若需同時啟動 Cloudflare Quick Tunnel，請加上 `--profile tunnel`）：

```bash
# 方式 A（推薦，免網域）：同時啟動後端 + Cloudflare Quick Tunnel
docker compose --profile tunnel up -d --build

# 方式 B（已有自有網域/反向代理）：僅啟動後端
docker compose up -d --build
```

確認容器運作狀態（SQLite 資料庫會自動持久化於主機 `./data/trading.db`）：

```bash
docker compose ps
ls -lh ./data
```

---

## 2. 取得 Cloudflare Tunnel 的 HTTPS / WSS 網址

以 `--profile tunnel` 啟動後，執行以下指令查看 Cloudflare 自動配發的公開 HTTPS 網址：

```bash
docker compose logs cloudflared | grep -E "https://.*trycloudflare.com"
```

你會在輸出中看到類似下方的網址：

```text
https://random-words-example.trycloudflare.com
```

- **你的後端 API 網址 (`VITE_API_URL`)**：`https://random-words-example.trycloudflare.com`
- **你的後端 WebSocket 網址 (`VITE_WS_URL`)**：`wss://random-words-example.trycloudflare.com/ws/live`

可以先在瀏覽器打開 `https://random-words-example.trycloudflare.com/api/status`，確認能看到引擎 JSON 狀態回傳。

> **提示**：免費免註冊的 Quick Tunnel (`*.trycloudflare.com`) 在 `cloudflared` 容器重啟時網址會重新產生。若重啟後網址變更，只需到 Vercel 更新環境變數並 **Redeploy** 即可（或日後改用免費 Cloudflare Zero Trust 固定 Token Tunnel）。

---

## 3. 在 Vercel 匯入 `frontend/` 並設定環境變數

1. 將專案推送至 GitHub，登入 [Vercel](https://vercel.com/) 點選 **Add New... -> Project** 並匯入此 Repository。
2. 在專案設定頁面修改 **Root Directory**：
   - 點選 **Edit**，選擇 `frontend` 資料夾（Framework Preset 會自動識別為 **Vite**，且 `frontend/vercel.json` 已內建 SPA 路由重導向）。
3. 展開 **Environment Variables**，新增以下兩組變數（將網域替換為第 2 步取得的 Tunnel 網址，**結尾請勿加上斜線 `/`**：

| Name | Value 範例 |
| :--- | :--- |
| `VITE_API_URL` | `https://random-words-example.trycloudflare.com` |
| `VITE_WS_URL` | `wss://random-words-example.trycloudflare.com/ws/live` |

4. 點選 **Deploy**，等待約 30 秒即可取得你的 Vercel 前端網址（例如 `https://crypto-bot-xxx.vercel.app`）。

---

## 4. （建議）收緊後端 CORS 白名單

取得正式 Vercel 網址後，回到 Linux 雲端主機編輯 `.env`，將 `ALLOWED_ORIGINS` 限定為你的 Vercel 網域：

```env
ALLOWED_ORIGINS=https://crypto-bot-xxx.vercel.app,https://*.vercel.app
```

重新載入後端容器讓新的 CORS 設定生效（`./data/trading.db` 資料不會遺失）：

```bash
docker compose --profile tunnel up -d backend
```
