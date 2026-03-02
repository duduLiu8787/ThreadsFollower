# ThreadsFollower

Monitor Threads accounts for new posts and replies, capture mobile-style screenshots, and push notifications via Telegram.

監控指定的 Threads 帳號，自動擷取新貼文與回覆的手機版截圖，並透過 Telegram 推送通知。

## Features / 功能

- **Post & reply scraping** — Monitors both the Posts and Replies tabs of target accounts.
  自動抓取目標帳號的貼文與回覆。
- **Mobile screenshots** — Captures clean, cropped screenshots in iPhone format (430×932).
  以 iPhone 格式截取乾淨的手機版截圖。
- **Telegram notifications** — Sends screenshots to a Telegram chat with rate limiting and retry.
  將截圖推送至 Telegram，內建速率限制與自動重試。
- **Deduplication** — Tracks processed posts in `sent_posts.json` to avoid duplicate sends.
  透過 `sent_posts.json` 記錄已處理的貼文，避免重複推送。
- **Concurrency protection** — File lock prevents multiple instances from running simultaneously.
  檔案鎖機制防止多個實例同時執行。

## Requirements / 環境需求

- Python 3.10+
- Chromium (installed automatically by Playwright)

## Installation / 安裝

```bash
git clone https://github.com/duduLiu8787/ThreadsFollower.git
cd ThreadsFollower
chmod +x quickstart.sh
./quickstart.sh
```

This will create a virtual environment, install dependencies, download Chromium, and generate a `.env` file from the template.

執行 `quickstart.sh` 會自動建立虛擬環境、安裝依賴、下載 Chromium，並從範本產生 `.env` 設定檔。

## Configuration / 設定

Edit `.env` with your settings:

```env
# Target accounts (comma-separated, with @)
TARGETS=@user1,@user2

# Telegram bot settings
TELEGRAM_ENABLED=true
TELEGRAM_TOKEN=<your-bot-token>
TELEGRAM_CHAT_ID=<your-chat-id>
```

| Variable | Description |
|---|---|
| `TARGETS` | Comma-separated Threads usernames to monitor 要監控的帳號，逗號分隔 |
| `TELEGRAM_ENABLED` | Set to `true` to enable Telegram notifications 設為 `true` 啟用推送 |
| `TELEGRAM_TOKEN` | Telegram Bot API token（從 [@BotFather](https://t.me/BotFather) 取得） |
| `TELEGRAM_CHAT_ID` | Target chat or channel ID 目標聊天室或頻道 ID |

## Usage / 使用方式

### Manual run / 手動執行

```bash
source venv/bin/activate
python3 main.py
```

### Cron scheduling / 定時排程

Run every 5 minutes（每 5 分鐘執行一次）:

```cron
*/5 * * * * cd /path/to/ThreadsFollower && venv/bin/python main.py >> logs/cron.log 2>&1
```

The built-in file lock ensures that overlapping runs are safely skipped.

內建的檔案鎖會確保重疊的排程自動跳過，不會重複執行。

## License / 授權

This project is licensed under the [GPL-3.0 License](LICENSE).

本專案採用 [GPL-3.0 授權條款](LICENSE)。
