# app.py
import logging
import os
import threading

from dotenv import load_dotenv

load_dotenv(".env.local")
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger(__name__)

from flask import Flask

from bot import run_bot

app = Flask(__name__)


@app.route('/')
def home():
    return "MintGlow bot is running!"


@app.route('/health')
def health():
    # Этот эндпоинт пингуется внешним монитором (UptimeRobot и т.п.),
    # чтобы Render Free не усыплял сервис через 15 минут простоя.
    return "OK", 200


def run_flask():
    port = int(os.environ.get("PORT", 5000))
    log.info("Flask стартует на 0.0.0.0:%d", port)
    app.run(
        host="0.0.0.0",
        port=port,
        threaded=True,
        use_reloader=False,  # иначе Flask перезапустит bot.py вторым процессом
    )


if __name__ == "__main__":
    # daemon=True — если бот (главный поток) упадёт, процесс завершится,
    # и Render перезапустит сервис. Это правильное поведение.
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    run_bot()
