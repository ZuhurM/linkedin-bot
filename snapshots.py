"""HTML страницы в момент, когда проверка бота на ней отказала.

Тесты разметки (tests/test_dom.py) идут на поддельных страницах и остаются
зелёными, даже когда LinkedIn меняет настоящую вёрстку: поломку видно только
по логу прогона, а разобрать её не по чему. Здесь бот сам сохраняет страницу
там, где проверка не прошла (не найдено поле ввода, чат не подтверждён,
отправка не подтверждена), — настоящую разметку можно разобрать офлайн и,
обезличив, добавить в тесты, без лишних заходов в LinkedIn.

В снимках настоящие имена и переписки: папка в .gitignore, хранятся только
последние SNAPSHOTS_KEEP файлов.
"""
import re
from datetime import datetime
from pathlib import Path

try:
    import config as _cfg
except ImportError:   # тесты без config.py
    _cfg = None

SNAPSHOTS_DIR = Path(getattr(_cfg, "SNAPSHOTS_DIR", "snapshots"))
SNAPSHOTS_KEEP = getattr(_cfg, "SNAPSHOTS_KEEP", 30)


def _slug(reason: str) -> str:
    """Короткое имя файла из причины: латиница/кириллица, цифры, дефисы."""
    s = re.sub(r"[^\w]+", "-", (reason or "").lower()).strip("-")
    return s[:50] or "snapshot"


def save_snapshot(page, reason: str):
    """Сохраняет страницу и её фреймы; путь к файлу или None.

    Никогда не бросает исключений: снимок — подспорье для разбора, и его
    сбой не должен ломать отправку или прогон.
    """
    try:
        parts = [page.content()]
        main = getattr(page, "main_frame", None)
        for frame in list(getattr(page, "frames", []) or []):
            if frame is main:
                continue
            url = getattr(frame, "url", "") or ""
            if url in ("", "about:blank"):
                continue
            try:
                parts.append(f"\n<!-- ===== фрейм: {url} ===== -->\n{frame.content()}")
            except Exception:
                continue
        now = datetime.now()
        url = getattr(page, "url", "") or ""
        header = (f"<!-- снимок бота: {now:%Y-%m-%d %H:%M:%S}\n"
                  f"     причина: {reason}\n     адрес: {url} -->\n")
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        path = SNAPSHOTS_DIR / f"{now:%Y-%m-%d_%H-%M-%S-%f}_{_slug(reason)}.html"
        path.write_text(header + "".join(parts), encoding="utf-8")
        _prune()
        return str(path)
    except Exception:
        return None


# Имена снимков: 2026-12-19_10-30-00-123456_<причина>.html. Чистка трогает
# только их — в общей папке чужие .html остаются целы.
_OWN = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_*.html"


def _prune():
    """Оставляет только последние SNAPSHOTS_KEEP снимков."""
    files = sorted(SNAPSHOTS_DIR.glob(_OWN))
    for old in files[:-SNAPSHOTS_KEEP] if SNAPSHOTS_KEEP > 0 else files:
        try:
            old.unlink()
        except OSError:
            pass
