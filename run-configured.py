"""Local launcher: load AI settings before creating the database/model."""
from pathlib import Path
from dotenv import load_dotenv, dotenv_values
import os
import subprocess
import sys
from run_local import main
from shared_telegram import configure_shared_telegram

root = Path(__file__).resolve().parent
load_dotenv(root / "AI" / ".env", override=False)
os.environ.setdefault("MPLCONFIGDIR", str(root / "AI" / "runtime" / "matplotlib"))
if __name__ == "__main__":
    if "--telegram-env" in sys.argv:
        index = sys.argv.index("--telegram-env")
        if index + 1 >= len(sys.argv):
            raise SystemExit("--telegram-env requires a local .env path")
        source = Path(sys.argv[index + 1]).expanduser().resolve()
        if not source.is_file():
            raise SystemExit("Telegram configuration file does not exist")
        for key, value in dotenv_values(source).items():
            if key.startswith("FALLGUARD_TELEGRAM_") and value:
                os.environ[key] = value
        del sys.argv[index:index + 2]
        print("Loaded external AI Telegram configuration (credentials hidden).", flush=True)
    if "--local-only" not in sys.argv and configure_shared_telegram(os.environ):
        print("Telegram dùng chung: nhắc thuốc và cảnh báo té ngã (một tiến trình nhận tin).", flush=True)
    subprocess.run(["docker", "start", "healthguard-postgres"], check=True,
                   stdout=subprocess.DEVNULL)
    subprocess.run(["docker", "compose", "up", "-d"], cwd=root / "AI", check=True)
    raise SystemExit(main())
