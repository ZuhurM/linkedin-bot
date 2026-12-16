"""Ключ Anthropic из Связки ключей macOS.

В config.py ключ лежал открытым текстом, причём на Рабочем столе, который
синхронизируется с iCloud. Положить или заменить ключ:

    security add-generic-password -U -a "$USER" -s linkedin-bot-anthropic -w
"""
import getpass
import subprocess

SERVICE = "linkedin-bot-anthropic"


def anthropic_api_key() -> str:
    """Ключ из Связки; пустая строка, если записи нет или это не macOS."""
    try:
        r = subprocess.run(
            ["security", "find-generic-password", "-a", getpass.getuser(),
             "-s", SERVICE, "-w"],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""
