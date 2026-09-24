#!/usr/bin/env python3
"""
СУХОЙ ПРОГОН — показывает, какие сообщения бот отправил бы, ничего не отправляя.

Ходит только на чтение: страницы вакансий и поиск людей. Никаких connect,
сообщений и заявок. Профили людей даже не открываются.

Запуск:  python dry_run.py [сколько_вакансий]
"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

from config import COOKIES_FILE, DIRECTIONS, direction_of
from linkedin_search import (
    get_browser_context, login, load_cookies, is_logged_in,
    collect_all_jobs, get_recruiters_from_job, find_company_contacts,
)
from message_gen import (
    generate_message, generate_referral_message, score_job_relevance,
    first_name_of, assess_fit,
)
from logger import get_messaged_urls, get_pending_connect_urls

JOBS_TO_SHOW = int(sys.argv[1]) if len(sys.argv) > 1 else 4
OUT_FILE = Path("dry_run_output.txt")

_buf = []


def out(line=""):
    print(line)
    _buf.append(line)


def show_block(title, body):
    out()
    out("-" * 72)
    out(f"  {title}")
    out("-" * 72)
    out(body)


def main():
    already = get_messaged_urls() | get_pending_connect_urls()

    out("=" * 72)
    out("  СУХОЙ ПРОГОН — сообщения НЕ отправляются")
    out("=" * 72)

    with sync_playwright() as pw:
        browser, context = get_browser_context(pw)
        page = context.new_page()

        if Path(COOKIES_FILE).exists():
            load_cookies(context)
            if not is_logged_in(page):
                login(page, context)
        else:
            login(page, context)

        jobs = collect_all_jobs(page, max_per_query=15)
        if not jobs:
            out("Вакансии не найдены.")
            browser.close()
            return

        jobs = score_job_relevance(jobs)[:JOBS_TO_SHOW]
        out(f"\nБерём топ-{len(jobs)} вакансий по релевантности.\n")

        for n, job in enumerate(jobs, 1):
            out()
            out("=" * 72)
            out(f"  ВАКАНСИЯ {n}: {job['title']} — {job['company']}")
            out(f"  {job['url']}")
            out("=" * 72)

            recruiters = get_recruiters_from_job(page, job)
            desc = job.get("description", "")
            out(f"описание вакансии: {len(desc)} симв.")
            if desc:
                out(f"начало: {' '.join(desc.split())[:180]}...")
            if job.get("closed"):
                out("→ вакансия закрыта (No longer accepting applications), бот её пропустит")
                continue
            # Направление задаёт резюме, питч и критерии проверки
            d = DIRECTIONS[direction_of(job["title"]) or "ba"]
            out(f"направление: {d['role']} (резюме {d['cv']})")
            fit = assess_fit(job["title"], job["company"], desc, d["pitch"], d["role"])
            out(f"соответствие опыту: {fit['verdict']} — {fit['reason']}")
            if fit["verdict"] == "mismatch":
                out("→ бот эту вакансию пропустит")
                continue

            if recruiters:
                out(f"\nлюди из блока hiring team: {len(recruiters)}")
                for r in recruiters[:2]:
                    mark = "  [уже в очереди]" if r["url"] in already else ""
                    out(f"\n▸ {first_name_of(r['name'])} — {r.get('role','')}{mark}")
                    out(f"  {r['url']}")

                    # Записки к connect больше нет: письмо одно, уходит сразу
                    # или после принятия приглашения.
                    show_block("ПИСЬМО РЕКРУТЕРУ (+ резюме)",
                               generate_message(
                                   job_title=job["title"], company=job["company"],
                                   recruiter_name=r["name"], job_description=desc,
                                   contact_role=r.get("role", ""), job_url=job["url"],
                                   pitch=d["pitch"], role=d["role"]))
            else:
                contacts = find_company_contacts(page, job)
                if not contacts:
                    out("\nни рекрутеров, ни контактов в компании не найдено")
                    continue
                out(f"\nконтакты в компании: {len(contacts)}")
                for c in contacts:
                    mark = "  [уже в очереди]" if c["url"] in already else ""
                    kind = "HR" if c.get("contact_type") == "hr" else "коллега (реферал)"
                    out(f"\n▸ {first_name_of(c['name'])} — {kind}{mark}")
                    out(f"  {c['url']}")

                    show_block("ПРОСЬБА О РЕФЕРАЛЕ",
                               generate_referral_message(
                                   contact_name=c["name"], company=job["company"],
                                   job_url=job["url"], job_title=job["title"],
                                   job_description=desc,
                                   contact_role=c.get("role", ""),
                                   contact_type=c.get("contact_type", "referral"),
                                   pitch=d["pitch"], role=d["role"]))

        browser.close()

    out()
    out("=" * 72)
    out("  Ничего не отправлено.")
    out("=" * 72)
    OUT_FILE.write_text("\n".join(_buf), encoding="utf-8")


if __name__ == "__main__":
    main()
