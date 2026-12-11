"""Configure private Telegram credentials without printing or sending messages."""
import getpass
import os
import secrets
from pathlib import Path
import httpx
from dotenv import set_key

ROOT = Path(__file__).resolve().parent

def configure():
    print("1: Telegram cảnh báo té ngã (AI); 2: Telegram nhắc thuốc (BE)")
    choice = input("Chọn 1 hoặc 2: ").strip()
    if choice not in {"1", "2"}:
        raise SystemExit("Lựa chọn không hợp lệ.")
    token = getpass.getpass("Bot token (ẩn khi nhập): ").strip()
    if not token:
        raise SystemExit("Chưa nhập token; không thay đổi cấu hình.")
    try:
        response = httpx.post("https://api.telegram.org/bot" + token + "/getMe", timeout=15)
        result = response.json()
    except Exception:
        raise SystemExit("Không kết nối được Telegram; không thay đổi cấu hình.") from None
    if not result.get("ok"):
        raise SystemExit("Token không hợp lệ; không thay đổi cấu hình.")
    username = result["result"].get("username", "")
    print("Đã xác thực bot @" + username + ". Chưa gửi tin nhắn.")
    path = ROOT / ("AI" if choice == "1" else "BE") / ".env"
    if choice == "1":
        chat = getpass.getpass("Chat ID nhận cảnh báo (ẩn khi nhập): ").strip()
        if not chat or not chat.lstrip("-").isdigit():
            raise SystemExit("Chat ID phải là số; không thay đổi cấu hình.")
        values = {"FALLGUARD_TELEGRAM_BOT_TOKEN": token,
                  "FALLGUARD_TELEGRAM_CHAT_ID": chat,
                  "FALLGUARD_TELEGRAM_ENABLED": "true",
                  "FALLGUARD_TELEGRAM_POLLING": "true"}
    else:
        values = {"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_BOT_USERNAME": username,
                  "TELEGRAM_WEBHOOK_SECRET": secrets.token_hex(32)}
    for key, value in values.items():
        set_key(str(path), key, value)
    os.chmod(path, 0o600)
    print("Đã lưu kín cấu hình. Khởi động lại run-configured.py để áp dụng.")
    if choice == "2":
        print("Sau khi khởi động, liên kết Telegram ở trang Kết nối thông báo.")
    print("Khi chạy run-configured.py, bot AI được dùng chung cho nhắc thuốc và té ngã. Không chạy thêm polling riêng cho cùng bot.")

if __name__ == "__main__":
    configure()
