"""Итог прогона в Telegram — необязательное уведомление.

Не критично для работы бота: токен/чат не заданы или Telegram недоступен —
прогон это не останавливает, как и несохранившиеся cookies (см.
linkedin_search.save_cookies). Без лишней зависимости: urllib из стандартной
библиотеки, а не requests.
"""
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT_SECONDS = 10


def send(token: str, chat_id: str, text: str) -> bool:
    """Отправляет текстовое сообщение. True — Telegram подтвердил доставку.

    Пустые token/chat_id — не ошибка, а "не настроено": тихо ничего не
    делаем, печатать предупреждение не о чем.
    """
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return 200 <= resp.status < 300
    except Exception as e:
        print(f"   ⚠️ Итог в Telegram не отправился: {str(e)[:100]}")
        return False
