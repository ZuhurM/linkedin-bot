#!/usr/bin/env python3
import time, random
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright

from config import (MAX_MESSAGES_PER_DAY, MAX_ACTIONS_PER_RUN, MIN_DELAY_SECONDS,
                    MAX_DELAY_SECONDS, WORK_HOURS_START, WORK_HOURS_END, COOKIES_FILE,
                    MAX_CONNECTS_PER_WEEK, matches_direction)
from linkedin_search import get_browser_context, login, load_cookies, is_logged_in, collect_all_jobs, get_recruiters_from_job, find_company_contacts
from message_gen import (generate_message, generate_referral_message,
                         generate_followup_message, score_job_relevance)
from linkedin_sender import (send_connection_request, fetch_conversation_names,
                             already_in_conversations, get_connection_degree,
                             send_via_message, dismiss_popups, human_delay,
                             is_blocked)
from logger import (init_log, write_log, get_today_count, get_messaged_urls,
                    get_pending_connect_urls, get_pending_connect_records,
                    get_connects_last_week, print_summary)


def follow_up_accepted(page, remaining: int, sent_urls: set, known_convos) -> int:
    """Пишет тем, кто ПРИНЯЛ наш запрос в контакты. Возвращает число попыток.

    Раньше такие люди навсегда оседали в очереди: connect ушёл, а сообщение
    так и не отправлялось. Принятие определяем по бейджу '1st' — полагаться
    на видимую кнопку Message нельзя, она есть и у 2nd-degree с Open Profile.
    """
    records = get_pending_connect_records()
    # Контакты из очереди привязаны к вакансии, по которой им писали. После
    # смены направления там остаётся хвост чужих вакансий — по ним писать
    # нельзя: уйдёт резюме не под ту роль.
    skipped = [r for r in records if not matches_direction(r.get("job_title", ""))]
    records = [r for r in records if matches_direction(r.get("job_title", ""))]
    # do_not_contact.txt: даже если такой человек примет приглашение, писать
    # ему нельзя — оно ушло по ошибке.
    records = [r for r in records if not is_blocked(r["url"])]
    if skipped:
        print(f"\n⏭  Пропускаю {len(skipped)} контакт(ов) из очереди — вакансия "
              f"не по текущему направлению:")
        for r in skipped:
            print(f"     • {r['name'][:26]:28} — {r.get('job_title','')[:44]}")
    if not records:
        return 0

    print(f"\n🤝 Проверяю принятые приглашения ({len(records)} в очереди)...")
    delivered = 0        # доставленные письма — из них складывается лимит
    tried = 0            # все попытки — предохранитель от зацикливания

    for rec in records:
        if delivered >= remaining:
            print("   ⏹  Лимит на сегодня исчерпан — остальных проверю в следующий раз")
            break
        if tried >= remaining * 3:
            print("   ⏹  Слишком много неудачных попыток подряд — остальных в следующий раз")
            break
        # Очередь строится по логу, а лог может врать (мы его уже теряли).
        # Живой список диалогов — источник поважнее.
        if already_in_conversations(rec["name"], known_convos):
            print(f"   ⏭  {rec['name'][:32]} — переписка уже есть, пропускаю")
            sent_urls.add(rec["url"])
            continue

        try:
            page.goto(rec["url"], wait_until="domcontentloaded", timeout=20000)
            human_delay(2, 3)
            dismiss_popups(page)

            degree = get_connection_degree(page)
            if degree != "1st":
                print(f"   ⏳ {rec['name'][:32]} — ещё не принял ({degree or 'статус не определён'})")
                continue

            print(f"   ✅ {rec['name'][:32]} принял запрос — отправляю сообщение")
            job_url = rec.get("job_url", "")
            message = generate_followup_message(
                contact_name=rec["name"],
                company=rec.get("company", ""),
                job_title=rec.get("job_title", ""),
                job_url="" if job_url in ("", "—") else job_url,
            )
            result = send_via_message(page, rec["url"], message)
            if result["success"]:
                # Дневной лимит — про ДОСТАВЛЕННЫЕ письма. Неудачная попытка
                # (таймаут перехода, слетевший фрейм) не должна съедать слот:
                # так прогон останавливался на 4 отправленных из 5.
                delivered += 1
            tried += 1

            write_log(
                {"company": rec.get("company", "—"), "title": rec.get("job_title", "—"),
                 "url": rec.get("job_url", "—"), "location": "—",
                 "recruiter_name": rec["name"], "recruiter_url": rec["url"]},
                message, result["success"], result["reason"], result.get("action", ""),
            )
            if result["success"]:
                sent_urls.add(rec["url"])
                print(f"      ✅ {result['reason']}")
            else:
                print(f"      ❌ {result['reason']}")

            if delivered < remaining:
                delay = random.randint(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
                print(f"      ⏳ Пауза {delay//60} мин {delay%60} сек...")
                time.sleep(delay)
        except Exception as e:
            tried += 1
            print(f"   ⚠️ {rec['name'][:32]}: {str(e)[:90]}")

    return delivered


def main():
    print("=" * 55)
    print("  🤖 LinkedIn Outreach Bot")
    print(f"  {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    print("=" * 55)

    hour = datetime.now().hour
    if not (WORK_HOURS_START <= hour < WORK_HOURS_END):
        print(f"⏰ Сейчас {datetime.now().strftime('%H:%M')} — вне рабочего времени ({WORK_HOURS_START}:00–{WORK_HOURS_END}:00)")
        return

    init_log()
    today_count = get_today_count()
    # Дневной лимит считает только ДОСТАВЛЕННЫЕ сообщения; connect-запросы
    # ограничены отдельным потолком обращений за прогон.
    messages_left = MAX_MESSAGES_PER_DAY - today_count
    if messages_left <= 0:
        print(f"✋ Дневной лимит сообщений достигнут ({MAX_MESSAGES_PER_DAY}). Запусти завтра.")
        return
    print(f"📨 Сообщений можно отправить: {messages_left} из {MAX_MESSAGES_PER_DAY}")
    print(f"🛡  Потолок обращений за прогон: {MAX_ACTIONS_PER_RUN}")

    # Недельный потолок приглашений — отдельный от дневного лимита сообщений.
    connects_week = get_connects_last_week()
    connects_left = MAX_CONNECTS_PER_WEEK - connects_week
    print(f"🤝 Connect за 7 дней: {connects_week} из {MAX_CONNECTS_PER_WEEK} "
          f"(осталось {max(connects_left, 0)})")
    if connects_left <= 0:
        print("   ⚠️ Недельный лимит приглашений исчерпан — только письма, "
              "connect отправляться не будет")

    messaged_urls = get_messaged_urls()
    pending_urls = get_pending_connect_urls()
    sent_urls = messaged_urls | pending_urls
    print(f"📋 Написано сообщений: {len(messaged_urls)} | ожидают принятия connect: {len(pending_urls)}\n")

    with sync_playwright() as playwright:
        browser, context = get_browser_context(playwright)
        page = context.new_page()

        # Авторизация
        if Path(COOKIES_FILE).exists():
            load_cookies(context)
            print("🍪 Загружаем сохранённые cookies...")
            if not is_logged_in(page):
                print("   Cookies устарели, входим заново...")
                login(page, context)
        else:
            login(page, context)

        # Список тех, с кем уже есть переписка — одной страницей на прогон.
        # Раньше это проверялось для каждого контакта заходом на профиль и
        # кликом по Message, но там открывается ПУСТОЕ окно написания без
        # истории, поэтому проверка врала и человек получал второе письмо.
        print("\n💬 Собираю список существующих переписок...")
        known_convos = fetch_conversation_names(page)
        print(f"   найдено диалогов: {len(known_convos)}")

        # Без этого списка любая отправка — лотерея: не зная, кому уже
        # писали, бот пишет повторно (так вышло дважды). Лучше не сделать
        # ничего, чем прислать человеку второе письмо.
        if not known_convos.ok:
            print("\n🛑 Список переписок не собран — прогон остановлен.")
            print("   Отправлять письма вслепую нельзя: рискуем написать повторно.")
            browser.close()
            return

        # Сначала дожимаем тех, кто уже принял запрос: у них шанс на ответ
        # выше, чем у нового холодного контакта.
        used = follow_up_accepted(page, messages_left, sent_urls, known_convos)
        messages_left -= used
        if messages_left <= 0:
            print("\n✅ Дневной лимит сообщений израсходован на дожим принявших.")
            browser.close()
            print("\n" + "=" * 55)
            print_summary()
            print("=" * 55)
            return

        # Сбор вакансий
        print("\n🔍 Собираю вакансии...")
        all_jobs = collect_all_jobs(page, max_per_query=15)
        if not all_jobs:
            print("❌ Вакансии не найдены.")
            browser.close()
            return

        # Ранжирование
        print("\n🤖 Оцениваю релевантность через Claude...")
        ranked_jobs = score_job_relevance(all_jobs)
        print(f"✅ Топ вакансий для обработки: {len(ranked_jobs)}")

        messages_sent = 0   # доставленные сообщения — против дневного лимита
        actions = 0         # любые обращения — против предохранителя прогона

        def budget_left():
            return messages_sent < messages_left and actions < MAX_ACTIONS_PER_RUN

        off_direction = [j for j in ranked_jobs if not matches_direction(j["title"])]
        ranked_jobs = [j for j in ranked_jobs if matches_direction(j["title"])]
        if off_direction:
            print(f"⏭  Отсеяно не по направлению: {len(off_direction)} вакансий "
                  f"(например: {off_direction[0]['title'][:44]})")
        print(f"🎯 К обработке подходит: {len(ranked_jobs)}")

        for job in ranked_jobs:
            if not budget_left():
                print(f"\n✅ Бюджет прогона исчерпан: сообщений {messages_sent}/"
                      f"{messages_left}, обращений {actions}/{MAX_ACTIONS_PER_RUN}")
                break

            print(f"\n📋 {job['title']} — {job['company']}")
            print("   📄 Загружаю вакансию и ищу рекрутеров...")

            recruiters = get_recruiters_from_job(page, job)

            if not recruiters:
                print("   ⏭️  Рекрутеров на странице нет — ищу HR в компании...")
                company_contacts = find_company_contacts(page, job)
                if not company_contacts:
                    print("   ⏭️  HR в компании не найден — пропускаю")
                    continue
                # Фильтруем уже написанных
                company_contacts = [c for c in company_contacts
                                    if c["url"] not in sent_urls and not is_blocked(c["url"])]
                if not company_contacts:
                    print("   ⏭️  Всем найденным HR уже писали — пропускаю")
                    continue

                print(f"   👥 HR найдено: {len(company_contacts)}")

                for contact in company_contacts:
                    if not budget_left():
                        break

                    print(f"\n   → {contact['name']} ({contact.get('role','')}) [{contact.get('contact_type','')}]")

                    if already_in_conversations(contact["name"], known_convos):
                        print(f"   ⏭️  Уже есть переписка — пропускаю")
                        sent_urls.add(contact["url"])
                        continue

                    # Для всех компанийских контактов — реферальное сообщение
                    try:
                        message = generate_referral_message(
                            contact_name=contact["name"],
                            company=job["company"],
                            job_url=job["url"],
                            job_title=job.get("title", ""),
                            job_description=job.get("description", ""),
                            contact_role=contact.get("role", ""),
                            contact_type=contact.get("contact_type", "referral"),
                        )
                    except Exception as e:
                        print(f"   ❌ Ошибка генерации: {e}")
                        continue


                    print(f"   📝 сообщение ({len(message)} симв.): {message[:70]}...")
                    print(f"   📨 Отправляю...")

                    result = send_connection_request(page, contact["url"], message,
                                                    allow_connect=connects_left > 0)
                    actions += 1
                    if result["success"]:
                        if result.get("action") == "message":
                            messages_sent += 1
                        elif result.get("action") == "connect":
                            connects_left -= 1

                    job_for_log = dict(job)
                    job_for_log["recruiter_name"] = contact["name"]
                    job_for_log["recruiter_url"] = contact["url"]
                    write_log(job_for_log, message, result["success"], result["reason"], result.get("action", ""))
                    if result["success"]:
                        # sent_urls — «не трогаем дальше в этом прогоне»: и
                        # написанные, и те, кому ушёл connect (писать им можно
                        # будет только после принятия). Разделение на
                        # «написан» / «ждёт принятия» — в logger.py.
                        sent_urls.add(contact["url"])
                        print(f"   ✅ {result['reason']}")
                    else:
                        print(f"   ❌ {result['reason']}")

                    if budget_left():
                        delay = random.randint(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
                        print(f"   ⏳ Пауза {delay//60} мин {delay%60} сек...")
                        time.sleep(delay)

                continue  # переходим к следующей вакансии

            # Фильтруем уже написанных
            new_recruiters = [r for r in recruiters
                              if r["url"] not in sent_urls and not is_blocked(r["url"])]
            if not new_recruiters:
                print(f"   ⏭️  Всем {len(recruiters)} рекрутерам уже писали — пропускаю")
                continue

            print(f"   👥 Найдено рекрутеров: {len(recruiters)}, новых: {len(new_recruiters)}")

            for recruiter in new_recruiters:
                if not budget_left():
                    break

                print(f"\n   → {recruiter['name']}")
                if already_in_conversations(recruiter["name"], known_convos):
                    print(f"   ⏭️  Уже есть переписка — пропускаю")
                    sent_urls.add(recruiter["url"])
                    continue

                # Всегда готовим ПОЛНОЕ письмо. Раньше при кнопке Connect
                # генерировался 200-символьный огрызок под записку, и если
                # ветка письма всё-таки срабатывала, человек получал его
                # вместо нормального текста. Записки к connect мы больше не
                # прикладываем, так что короткий вариант не нужен.
                print("   💬 Генерирую сообщение...")

                try:
                    message = generate_message(
                        job_title=job["title"],
                        company=job["company"],
                        recruiter_name=recruiter["name"],
                        job_description=job.get("description", ""),
                        contact_role=recruiter.get("role", ""),
                        job_url=job["url"],
                    )
                except Exception as e:
                    print(f"   ❌ Ошибка генерации: {e}")
                    continue


                print(f"   📝 сообщение ({len(message)} симв.): {message[:70]}...")
                print(f"   📨 Отправляю...")

                result = send_connection_request(page, recruiter["url"], message,
                                                allow_connect=connects_left > 0)
                actions += 1
                if result["success"]:
                    if result.get("action") == "message":
                        messages_sent += 1
                    elif result.get("action") == "connect":
                        connects_left -= 1

                # Логируем с именем рекрутера
                job_for_log = dict(job)
                job_for_log["recruiter_name"] = recruiter["name"]
                job_for_log["recruiter_url"] = recruiter["url"]
                write_log(job_for_log, message, result["success"], result["reason"], result.get("action", ""))
                if result["success"]:
                    sent_urls.add(recruiter["url"])
                    print(f"   ✅ {result['reason']}")
                else:
                    print(f"   ❌ {result['reason']}")

                # Пауза между отправками
                if budget_left():
                    delay = random.randint(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
                    print(f"   ⏳ Пауза {delay//60} мин {delay%60} сек...")
                    time.sleep(delay)

        browser.close()

    print("\n" + "=" * 55)
    print_summary()
    print("=" * 55)


if __name__ == "__main__":
    main()
