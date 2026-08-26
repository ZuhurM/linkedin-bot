"""
Проверка переписанного search_jobs — только чтение, ничего не отправляет.
"""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

from linkedin_search import get_browser_context, load_cookies, search_jobs
from config import COOKIES_FILE, SEARCH_QUERIES, SEARCH_LOCATIONS

with sync_playwright() as pw:
    browser, context = get_browser_context(pw)
    if Path(COOKIES_FILE).exists():
        load_cookies(context)
    page = context.new_page()

    jobs = search_jobs(page, SEARCH_QUERIES[0], SEARCH_LOCATIONS[0], max_results=40)

    print(f"\n{'='*70}")
    print(f"  ИТОГО: {len(jobs)} вакансий")
    print(f"{'='*70}")
    for i, j in enumerate(jobs, 1):
        print(f"{i:3}. {j['title'][:44]:44} | {j['company'][:22]:22} | {j['location'][:24]}")
        print(f"     {j['url']}")

    ids = [j["url"] for j in jobs]
    print(f"\nуникальных URL: {len(set(ids))} из {len(ids)}")

    browser.close()
