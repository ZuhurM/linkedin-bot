#!/usr/bin/env python3
import fcntl
import json
import os
import subprocess
import sys
import time, random
from collections import Counter
from itertools import zip_longest
from datetime import date, datetime
from pathlib import Path
from playwright.sync_api import sync_playwright

import telegram_notify
import config as _cfg
from config import (MAX_MESSAGES_PER_DAY, MAX_ACTIONS_PER_RUN, MIN_DELAY_SECONDS,
                    MAX_DELAY_SECONDS, WORK_HOURS_START, WORK_HOURS_END, COOKIES_FILE,
                    MAX_CONNECTS_PER_WEEK, matches_direction, is_below_level,
                    is_title_mismatch, DIRECTIONS, direction_of, is_blocked_company)

# Настройки, появившиеся позже config.py у пользователя, — со значением по
# умолчанию, чтобы старый конфиг не ломал запуск.
MAX_FAIL_STREAK = getattr(_cfg, "MAX_FAIL_STREAK", 5)
# Итог прогона в Telegram — необязательно; пустые значения просто его отключают.
TELEGRAM_BOT_TOKEN = getattr(_cfg, "TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = getattr(_cfg, "TELEGRAM_CHAT_ID", "")
EXCLUDE_REMOTE_JOBS = getattr(_cfg, "EXCLUDE_REMOTE_JOBS", False)
# Потолки объёма за прогон (см. «Щадящий режим» в конфиге).
MAX_JOBS_PER_RUN = getattr(_cfg, "MAX_JOBS_PER_RUN", 15)
MAX_PEOPLE_SEARCHES_PER_RUN = getattr(_cfg, "MAX_PEOPLE_SEARCHES_PER_RUN", 12)


def is_remote(job: dict) -> bool:
    """Удалённая ли вакансия — по пометке в локации карточки.

    Карточка пишет "Dubai, United Arab Emirates (Remote)" или "EMEA (Remote)".
    Если локация не распарсилась, пометки нет — вакансию оставляем.
    """
    return "remote" in (job.get("location") or "").lower()
from linkedin_search import (get_browser_context, login, load_cookies, save_cookies,
                             is_logged_in, collect_all_jobs, load_job_page,
                             hiring_team_from_page, find_company_contacts,
                             SessionLost, check_session, people_searches_done,
                             reset_people_searches, PEOPLE_SEARCHES_PER_JOB)
from message_gen import (generate_message, generate_referral_message,
                         generate_followup_message, score_job_relevance, assess_fit,
                         FIT_RULES_REV, ModelUnavailable, check_model, clean_full_name)
from linkedin_sender import (send_connection_request, fetch_conversation_names,
                             already_in_conversations, get_connection_degree,
                             send_via_message, dismiss_popups, human_delay,
                             is_blocked, fetch_pending_invitations, get_btn_type,
                             conversation_preview, reply_kind)
from logger import (init_log, write_log, get_today_count, get_messaged_urls,
                    get_pending_connect_urls, get_pending_connect_records,
                    get_connects_last_week, print_summary, get_final_failure_urls,
                    get_unconfirmed_connect_records, get_delivered_letters, get_replies,
                    load_jobs_state, mark_job, skip_job_reason, get_job_fit, set_job_fit,
                    rejected_repeats, is_rejected_repeat, backup_data_files)


def job_status(page, job_url: str, title: str, company: str,
               direction: str = "ba") -> dict:
    """Можно ли писать о вакансии при дожиме: {"closed", "verdict", "reason"}.

    Страницу открываем всегда, даже если вердикт по опыту уже в памяти:
    между приглашением и его принятием проходят дни, и вакансия успевает
    закрыться. Письмо о закрытой вакансии получатель откроет — и увидит
    «No longer accepting applications».

    Вердикт по опыту — из памяти или свежей проверкой: человек мог принять
    приглашение по вакансии, отобранной ещё до проверки соответствия.
    """
    if not job_url or job_url == "—":
        return {"closed": False, "verdict": "unknown", "reason": "вакансия не записана"}
    job = {"url": job_url, "title": title, "company": company}
    if not load_job_page(page, job):
        cached = get_job_fit(job_url, FIT_RULES_REV) or {
            "verdict": "unknown", "reason": "страница вакансии не загрузилась"}
        return dict(cached, closed=False)
    if job.get("closed"):
        mark_job(job_url, "closed", title, company)
        return {"closed": True, "verdict": "unknown", "reason": "вакансия закрыта"}
    # Junior/стажировка — тоже причина не писать: шаг назад по уровню.
    if is_below_level(title):
        return {"closed": False, "verdict": "mismatch",
                "reason": "вакансия ниже текущего уровня (junior/стажировка)"}
    fit = get_job_fit(job_url, FIT_RULES_REV)
    if not fit:
        d = DIRECTIONS.get(direction) or DIRECTIONS["ba"]
        fit = assess_fit(title, company, job.get("description", ""),
                         d["pitch"], d["role"])
        if fit["verdict"] != "unknown":
            set_job_fit(job_url, fit["verdict"], fit["reason"], title, company,
                        FIT_RULES_REV)
    return dict(fit, closed=False)


# Проверка принятия — это заход на профиль, и дожим обходил всю очередь
# каждый прогон: больше всего просмотров профилей за прогон шло именно на
# него. По логу на 28.09 все 27 принявших приняли за 1–12 дней, половина —
# на следующий день, позже 12 дней — никто. Поэтому 21 день проверяем
# каждый прогон, дальше — раз в неделю, после 60 дней — не проверяем:
# вакансия к тому времени почти наверняка закрыта.
FOLLOW_UP_DAILY_DAYS = 21
FOLLOW_UP_GIVE_UP_DAYS = 60
# Сколько профилей из очереди открывать за один прогон (в конфиге
# FOLLOW_UP_CHECKS_PER_RUN). Обычно их единицы:
# открываются только те, кого нет среди висящих приглашений. Но 16.11 после
# отзыва сорока приглашений разом бот открыл 42 профиля за четыре минуты, по
# одному каждые шесть секунд, — а через двадцать минут LinkedIn завершил
# сессию. Остальные ждут следующего прогона: с ними ничего не случится.
FOLLOW_UP_CHECKS_PER_RUN = getattr(_cfg, "FOLLOW_UP_CHECKS_PER_RUN", 5)


def _invite_age(rec: dict, today: date):
    """Сколько дней приглашению; None — дата неизвестна."""
    try:
        return (today - date.fromisoformat(rec.get("invited", ""))).days
    except ValueError:
        return None


def due_for_check(rec: dict, today: date) -> bool:
    """Проверять ли сегодня, принял ли человек приглашение.

    Расписание для случая, когда список отправленных приглашений собрать не
    удалось и принятие приходится узнавать заходом на профиль.
    """
    age = _invite_age(rec, today)
    if age is None:
        return True                 # дату не знаем — проверяем, как раньше
    if age < FOLLOW_UP_DAILY_DAYS:
        return True
    if age >= FOLLOW_UP_GIVE_UP_DAYS:
        return False
    return age % 7 == 0             # у каждого свой день недели — нагрузка ровная


def follow_up_accepted(page, remaining: int, sent_urls: set, known_convos,
                       report: "RunReport" = None) -> tuple:
    """Пишет тем, кто ПРИНЯЛ наш запрос в контакты.

    Возвращает (доставлено писем, всего попыток): первое идёт в дневной
    лимит писем, второе — в потолок обращений за прогон.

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
    unconfirmed = get_unconfirmed_connect_records()
    if not records and not unconfirmed:
        return 0, 0

    # Кому приглашение ещё висит — одной страницей вместо захода на каждый
    # профиль (раньше 44–51 профиль за прогон). Те, кто в списке, точно не
    # приняли — их не трогаем. Кого в списке нет, тот принял или приглашение
    # отозвано: это решит его профиль. Если список собран не целиком,
    # отсутствие в нём ничего не значит — тогда прежнее расписание.
    print("\n📬 Собираю список отправленных приглашений...")
    pending = fetch_pending_invitations(page)
    if pending.ok:
        print(f"   висят без ответа: {len(pending)} — собраны все")
    else:
        print(f"   ⚠️ собрано {len(pending)} из {pending.total if pending.total is not None else '?'}"
              f" — остальных проверю по профилям, как раньше")

    # Профиль не показал Pending, а приглашение ушло: человек среди висящих.
    # Возвращаем его в очередь — иначе, приняв приглашение, он не получил
    # бы письма. Присутствию в списке верим и при неполном списке.
    for row in unconfirmed:
        if row["recruiter_url"] not in pending:
            continue
        print(f"   🤝 {row['recruiter'][:32]} — приглашение всё-таки ушло "
              f"(есть среди висящих), ставлю в очередь")
        write_log({"company": row.get("company", "—"), "title": row.get("job_title", "—"),
                   "url": row.get("job_url", "—"), "location": row.get("location", "—"),
                   "recruiter_name": row["recruiter"], "recruiter_url": row["recruiter_url"],
                   "contact_type": row.get("contact_type", ""),
                   "direction": row.get("direction", "")},
                  # «⏸ ожидает», а не новый connect: приглашение отправлено
                  # раньше, в недельный лимит сегодняшним днём оно не идёт
                  row.get("message", ""), True,
                  "Приглашение найдено среди висящих — отправлено, хотя профиль не показал "
                  "Pending", "pending")
        # sent_urls собран до сверки: без этого фаза вакансий сочтёт его новым
        sent_urls.add(row["recruiter_url"])
    if not records:
        return 0, 0
    waiting = [r for r in records if r["url"] in pending]
    records = [r for r in records if r["url"] not in pending]
    today = date.today()
    if pending.ok:
        def due(r):
            age = _invite_age(r, today)
            return age is None or age < FOLLOW_UP_GIVE_UP_DAYS
    else:
        def due(r):
            return due_for_check(r, today)
    resting = [r for r in records if not due(r)]
    records = [r for r in records if due(r)]
    if not records:
        print(f"\n🤝 Новых принятий нет: из очереди висят {len(waiting)}"
              + (f", ещё {len(resting)} отложены" if resting else ""))
        return 0, 0

    print(f"\n🤝 Проверяю {len(records)} — их нет среди висящих приглашений "
          f"(висят ещё {len(waiting)}" + (f", отложены {len(resting)}" if resting else "")
          + ")...")
    if len(records) > FOLLOW_UP_CHECKS_PER_RUN:
        # Свежие приглашения — первыми: принимают в основном в первые дни,
        # а у давних скорее отозвано, и письма там никто не ждёт.
        def age_key(r):
            age = _invite_age(r, today)
            return (age is None, age or 0)
        records.sort(key=age_key)
        print(f"   ⏸  За прогон открываю не больше {FOLLOW_UP_CHECKS_PER_RUN} профилей — "
              f"остальных {len(records) - FOLLOW_UP_CHECKS_PER_RUN} проверю в следующие прогоны")
        records = records[:FOLLOW_UP_CHECKS_PER_RUN]
    delivered = 0        # доставленные письма — из них складывается лимит
    tried = 0            # все попытки — предохранитель от зацикливания
    opened = 0           # открытые профили — между ними пауза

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
            if opened:
                human_delay(4, 8)   # профили подряд без паузы — почерк скрипта
            opened += 1
            page.goto(rec["url"], wait_until="domcontentloaded", timeout=20000)
            human_delay(2, 3)
            # Без этого после потери сессии дожим обходил бы всю очередь
            # (56 профилей) по стене входа: у каждого «ещё не принял».
            check_session(page)
            dismiss_popups(page)

            degree = get_connection_degree(page)
            if degree != "1st":
                # Среди висящих приглашений его нет, в контактах — тоже:
                # приглашение отозвано или отклонено. Писать нечем, а заходить
                # на профиль каждый прогон незачем — снимаем с очереди.
                # Условия: список висящих собран целиком; профиль прочитан
                # (степень связи видна — недогруженная страница не показала
                # бы ничего); и профиль не показывает Pending — это страховка
                # на случай, если человек сменил адрес профиля и в списке
                # висящих значится под другим. Кнопку Connect не требуем:
                # 08.10 у восьми таких профилей она была спрятана в меню
                # More, и их открывали бы каждый прогон.
                if (pending.ok and degree in ("2nd", "3rd+")
                        and get_btn_type(page) != "pending"):
                    print(f"   🗄  {rec['name'][:32]} — приглашение больше не висит "
                          f"(отозвано или отклонено), снимаю с очереди")
                    write_log(
                        {"company": rec.get("company", "—"), "title": rec.get("job_title", "—"),
                         "url": rec.get("job_url", "—"), "location": "—",
                         "recruiter_name": rec["name"], "recruiter_url": rec["url"],
                         "contact_type": rec.get("contact_type", ""),
                         "direction": rec.get("direction", "")},
                        "", True, "Приглашение больше не висит — отозвано или отклонено",
                        "closed")
                    sent_urls.add(rec["url"])
                    continue
                print(f"   ⏳ {rec['name'][:32]} — ещё не принял ({degree or 'статус не определён'})")
                continue

            # Между приглашением и принятием проходят дни: вакансия могла
            # закрыться, а могла быть отобрана ещё до проверки соответствия.
            # Писать о ней, когда опыта явно не хватает, — повторить историю
            # с Luxoft (CAMS, 10+ лет): человек сам укажет, что резюме не то.
            # Направление берём из лога; у старых строк его нет — определяем
            # по названию вакансии.
            direction = (rec.get("direction") or direction_of(rec.get("job_title", ""))
                         or "ba")
            d = DIRECTIONS[direction]
            fit = job_status(page, rec.get("job_url", ""), rec.get("job_title", ""),
                             rec.get("company", ""), direction)
            if fit["closed"]:
                # Раньше такие оставались в очереди и проверялись каждый
                # прогон впустую: вакансия закрыта навсегда, писать о ней
                # нечего.
                print(f"   🗄  {rec['name'][:32]} принял запрос, но вакансия "
                      f"«{rec.get('job_title', '')[:40]}» закрыта — не пишу, "
                      f"снимаю с очереди")
                write_log(
                    {"company": rec.get("company", "—"), "title": rec.get("job_title", "—"),
                     "url": rec.get("job_url", "—"), "location": "—",
                     "recruiter_name": rec["name"], "recruiter_url": rec["url"],
                     "contact_type": rec.get("contact_type", ""), "direction": direction},
                    "", True, "Вакансия закрыта (No longer accepting applications)",
                    "closed")
                sent_urls.add(rec["url"])
                continue
            if fit["verdict"] == "mismatch":
                print(f"   🗄  {rec['name'][:32]} принял запрос, но по вакансии "
                      f"«{rec.get('job_title', '')[:40]}» опыта явно не хватает "
                      f"({fit['reason']}) — не пишу, снимаю с очереди")
                write_log(
                    {"company": rec.get("company", "—"), "title": rec.get("job_title", "—"),
                     "url": rec.get("job_url", "—"), "location": "—",
                     "recruiter_name": rec["name"], "recruiter_url": rec["url"],
                     "contact_type": rec.get("contact_type", ""), "direction": direction},
                    "", True, f"Вакансия не по опыту: {fit['reason']}", "closed")
                sent_urls.add(rec["url"])
                continue
            if fit["verdict"] == "unknown":
                # Страница вакансии не загрузилась или Claude не ответил:
                # закрыта ли она и хватает ли опыта, неизвестно. Письмо с
                # резюме по непроверенной вакансии не шлём — человек принял
                # приглашение и подождёт до следующего прогона.
                print(f"   ⏸  {rec['name'][:32]} принял запрос, но вакансию проверить "
                      f"не удалось ({fit['reason']}) — письмо отложу до следующего прогона")
                continue

            print(f"   ✅ {rec['name'][:32]} принял запрос — отправляю сообщение "
                  f"[{d['role']}]")
            job_url = rec.get("job_url", "")
            # Рекрутеру вакансии — про роль и разговор; HR и коллеге — про
            # реферал. Старые строки лога без contact_type считаем рефералом.
            message = generate_followup_message(
                contact_name=rec["name"],
                company=rec.get("company", ""),
                job_title=rec.get("job_title", ""),
                job_url="" if job_url in ("", "—") else job_url,
                contact_type=rec.get("contact_type") or "referral",
                pitch=d["pitch"], role=d["role"],
            )
            result = send_via_message(page, rec["url"], message, cv_path=d["cv"])
            if result["success"]:
                # Дневной лимит — про ДОСТАВЛЕННЫЕ письма. Неудачная попытка
                # (таймаут перехода, слетевший фрейм) не должна съедать слот:
                # так прогон останавливался на 4 отправленных из 5.
                delivered += 1
            tried += 1

            write_log(
                {"company": rec.get("company", "—"), "title": rec.get("job_title", "—"),
                 "url": rec.get("job_url", "—"), "location": "—",
                 "recruiter_name": rec["name"], "recruiter_url": rec["url"],
                 "contact_type": rec.get("contact_type", ""), "direction": direction},
                message, result["success"], result["reason"], result.get("action", ""),
            )
            if result["success"]:
                sent_urls.add(rec["url"])
                print(f"      ✅ {result['reason']}")
                if report is not None:
                    report.sent.append({
                        "name": rec["name"], "company": rec.get("company", "—"),
                        "contact_type": rec.get("contact_type") or "referral",
                        "action": "message"})
            else:
                if result.get("uncertain"):
                    sent_urls.add(rec["url"])   # письмо могло уйти — не повторять
                print(f"      ❌ {result['reason']}")

            if delivered < remaining:
                delay = random.randint(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
                print(f"      ⏳ Пауза {delay//60} мин {delay%60} сек...")
                time.sleep(delay)
        except Exception as e:
            tried += 1
            print(f"   ⚠️ {rec['name'][:32]}: {str(e)[:90]}")

    return delivered, tried


# Сколько дней напоминать об ответе, на который ты ещё не написал. Дольше —
# шум: на отказ («не могу рекомендовать») отвечать незачем, а он висел бы
# в сводке каждого прогона.
REPLY_REMINDER_DAYS = 7

_CONTACT_WORD = {"recruiter": "рекрутер", "hr": "HR", "referral": "коллега"}


def record_replies(known_convos, report: "RunReport" = None) -> None:
    """Отмечает в журнале, кто ответил на письмо, и печатает, кто ждёт ответа.

    До 15.11 бот не знал, отвечают ли на его письма: из 113 писем разговор
    завязался примерно в 29, и узнать это можно было только руками. А
    список переписок бот читает каждый прогон — последнее сообщение каждого
    диалога там же, отдельных страниц открывать не нужно.

    Две отметки (см. reply_kind): «ответил» — последнее слово за
    собеседником; «был разговор» — после письма бота ты писал сам. Ставятся
    один раз на человека; «был разговор» сменяется на «ответил», если
    позже увиден сам ответ.
    """
    letters = get_delivered_letters()
    if not letters:
        return
    marked = get_replies()

    def person(rec):
        return clean_full_name(rec["name"]) or rec["name"]

    # Два адресата с одним именем: чей диалог в списке — не понять.
    same_name = Counter(person(r).lower() for r in letters.values())
    today = date.today()
    replied, talked, waiting = [], [], []
    for url, rec in letters.items():
        name = person(rec)
        if same_name[name.lower()] > 1:
            continue
        preview = conversation_preview(name, known_convos)
        if preview is None:
            continue
        kind = reply_kind(preview, rec["message"])
        seen = marked.get(url)
        if seen and (seen["kind"] == "reply" or kind != "theirs"):
            # Уже отмечен. Если последнее слово всё ещё за ним — напомнить.
            try:
                age = (today - date.fromisoformat(seen["date"])).days
            except ValueError:
                age = REPLY_REMINDER_DAYS + 1
            if kind == "theirs" and age <= REPLY_REMINDER_DAYS:
                waiting.append(rec)
            continue
        if not kind:
            continue
        theirs = kind == "theirs"
        write_log({"company": rec["company"] or "—", "title": rec["job_title"] or "—",
                   "url": rec["job_url"] or "—", "location": "—",
                   "recruiter_name": rec["name"], "recruiter_url": url,
                   "contact_type": rec["contact_type"], "direction": rec["direction"]},
                  preview[:300] if theirs else "", True,
                  "Последнее сообщение в переписке — от собеседника" if theirs else
                  "После письма бота в переписке есть твоё сообщение — разговор шёл; "
                  "сам ответ в списке переписок не виден",
                  "reply" if theirs else "talk")
        (replied if theirs else talked).append((rec, preview))

    def label(rec):
        kind = _CONTACT_WORD.get(rec["contact_type"])
        return (f"{person(rec)} — {rec['company'][:30]}, {rec['job_title'][:40]}"
                + (f" [{kind}]" if kind else ""))

    if replied:
        print(f"\n💬 Новые ответы на письма: {len(replied)}")
        for rec, preview in replied:
            print(f"   • {label(rec)}")
            print(f"     «{preview[:160]}»")
        if report is not None:
            for rec, preview in replied:
                report.replies.append({"name": person(rec), "company": rec["company"],
                                       "preview": preview})
    if talked:
        print(f"\n💬 С этими людьми ты уже переписываешься сам ({len(talked)}), отметил как "
              f"разговор: " + ", ".join(person(rec) for rec, _ in talked))
    if waiting:
        print(f"\n⏰ Ответили раньше, ты им пока не написал: "
              + ", ".join(f"{person(rec)} ({rec['company'][:24]})" for rec in waiting))


CONVOS_STATE_FILE = "convos_state.json"


def conversations_look_complete(count: int) -> bool:
    """Собран ли список переписок целиком — по сравнению с прошлым разом.

    Переписок со временем только прибавляется: 20–28.09 бот находил
    463–485 диалогов, а 03.10 — 84. Mac уснул посреди сбора, список
    оборвался, но бот принял его за полный: сбоем считался только пустой.
    А по этому списку отсекаются люди, с которыми переписка уже есть, —
    защита от повторных писем молча слабела на 400 имён.

    Меньше 90% от прошлого удачного сбора — сбой. Удачный сбор
    запоминается, так что медленная убыль (архив пары переписок) проходит.
    """
    try:
        prev = int(json.loads(Path(CONVOS_STATE_FILE).read_text())["count"])
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        prev = 0
    if prev and count < prev * 0.9:
        print(f"   ⚠️ Диалогов {count}, а в прошлый раз было {prev} — список собран "
              f"не целиком")
        print(f"   Если ты сам разом архивировал переписки — удали {CONVOS_STATE_FILE}")
        return False
    tmp = CONVOS_STATE_FILE + ".tmp"
    Path(tmp).write_text(json.dumps({"count": count,
                                     "date": datetime.now().strftime("%Y-%m-%d")}))
    os.replace(tmp, CONVOS_STATE_FILE)
    return True


LOCK_FILE = "bot.lock"
_lock_handle = None   # держим открытым всё время работы — иначе замок снимется


def acquire_lock():
    """Не даёт запустить второй экземпляр: два бота = двойные письма.

    flock снимается системой при любом завершении процесса, включая
    kill -9, так что зависших замков не бывает.
    """
    global _lock_handle
    fh = open(LOCK_FILE, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    fh.write(str(os.getpid()))
    fh.flush()
    _lock_handle = fh
    return True


def keep_awake():
    """Не даёт Mac уснуть, пока идёт прогон.

    Прогон длится полчаса и больше, и почти всё это время бот ждёт: паузы
    между людьми, загрузка страниц. Для системы это простой, и Mac засыпает
    посреди работы — браузер замирает, прогон обрывается на полуслове.

    caffeinate -i запрещает сон по простою, а -w <pid> привязывает его к
    самому боту: он выходит вместе с процессом при любом завершении,
    включая kill -9, так что запрет не остаётся висеть после прогона.
    Экран гаснуть может, закрытая крышка усыпит Mac по-прежнему.

    Не на Mac или без caffeinate — ничего не делаем: это удобство, а не
    защита, и ронять из-за него прогон незачем.
    """
    if sys.platform != "darwin":
        return None
    try:
        return subprocess.Popen(
            ["caffeinate", "-i", "-w", str(os.getpid())],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except OSError as e:
        print(f"   ⚠️ caffeinate не запустился ({str(e)[:60]}) — "
              "Mac может уснуть посреди прогона")
        return None


class _Tee:
    """Дублирует поток вывода в файл runs/<дата_время>.log.

    Без этого вывод жил только в терминале: один раз прогон пришлось
    разбирать вслепую, потому что его вывод потерялся при остановке.
    """

    def __init__(self, file, stream):
        self.file = file
        self.stream = stream

    def write(self, s: str):
        self.stream.write(s)
        self.file.write(s)
        self.file.flush()

    def flush(self):
        self.stream.flush()
        self.file.flush()

    def __getattr__(self, name):
        # fileno, isatty, encoding и прочее — от настоящего потока:
        # библиотеки (Playwright в том числе) спрашивают их у sys.stderr.
        return getattr(self.stream, name)


def _start_run_log() -> str:
    os.makedirs("runs", exist_ok=True)
    path = f"runs/{datetime.now():%Y-%m-%d_%H-%M}.log"
    log = open(path, "a", encoding="utf-8")
    sys.stdout = _Tee(log, sys.stdout)
    # И поток ошибок: трассировка падения идёт в stderr и раньше в лог не
    # попадала. А фоновый прогон пишет терминал в никуда — упавший бот
    # оставлял лог, оборванный на полуслове, без единой строки о причине.
    sys.stderr = _Tee(log, sys.stderr)
    return path


def _close(browser, context):
    """Закрыть браузер, сохранив свежие cookies.

    Раньше cookies писались только при ручном входе и лежали неделями;
    LinkedIn их обновляет, и когда старые протухали, фоновый запуск падал.
    """
    try:
        save_cookies(context)
    except Exception as e:
        print(f"   ⚠️ Cookies не сохранились: {str(e)[:80]}")
    browser.close()


def select_jobs(all_jobs: list) -> list:
    """Что из найденного обходить и в каком порядке; печатает, что отсеяно.

    Общая для прогона и сухого прогона (dry_run.py): раньше сухой прогон
    ранжировал всю выдачу без фильтров и показывал вакансии, которых
    настоящий прогон не коснулся бы — стройку, remote, junior, уже
    отработанные.

    Сначала отсев, потом ранжирование: незачем ранжировать чужие
    направления и вакансии, по которым уже всё сделано. Направление
    вакансии решает всё дальнейшее: какое резюме приложить, из какого
    питча писать и с чем сверять требования.
    """
    for j in all_jobs:
        j["direction"] = direction_of(j["title"])
    off_direction = [j for j in all_jobs if not j["direction"]]
    jobs = [j for j in all_jobs if j["direction"]]
    if off_direction:
        print(f"⏭  Отсеяно не по направлению: {len(off_direction)} вакансий "
              f"(например: {off_direction[0]['title'][:44]})")
    # Стройка, которую не видно по названию: её выдаёт работодатель.
    blocked_co = [j for j in jobs if is_blocked_company(
        j.get("company", ""), j["title"], j["direction"])]
    if blocked_co:
        jobs = [j for j in jobs if not is_blocked_company(
            j.get("company", ""), j["title"], j["direction"])]
        print(f"⏭  Отсеяно строительных компаний: {len(blocked_co)} "
              f"(например: {blocked_co[0]['company'][:40]})")
    if EXCLUDE_REMOTE_JOBS:
        remote = [j for j in jobs if is_remote(j)]
        jobs = [j for j in jobs if not is_remote(j)]
        if remote:
            print(f"⏭  Отсеяно удалённых вакансий: {len(remote)} "
                  f"(например: {remote[0]['location'][:40]})")
    # Junior и стажировки — шаг назад: видно по названию, страницу
    # открывать незачем. Требования вида «1-2 года» ловит assess_fit.
    below = [j for j in jobs if is_below_level(j["title"])]
    jobs = [j for j in jobs if not is_below_level(j["title"])]
    if below:
        print(f"⏭  Отсеяно ниже уровня (junior, стажировки): {len(below)} "
              f"(например: {below[0]['title'][:44]})")
    # Платформа или набор на будущий год в названии: страницу открывать
    # незачем, такие вакансии всегда оказывались неподходящими.
    blind = [j for j in jobs if is_title_mismatch(j["title"])]
    jobs = [j for j in jobs if not is_title_mismatch(j["title"])]
    if blind:
        print(f"⏭  Отсеяно по названию (платформа или набор на 2027): {len(blind)} "
              f"(например: {blind[0]['title'][:44]})")

    jobs_state = load_jobs_state()
    repeats = rejected_repeats(jobs_state, FIT_RULES_REV)
    skipped, fresh_jobs = {}, []
    for j in jobs:
        why = skip_job_reason(j["url"], jobs_state, FIT_RULES_REV)
        if not why and is_rejected_repeat(j, repeats):
            why = "повтор вакансии, где опыта не хватало"
        if why:
            skipped[why] = skipped.get(why, 0) + 1
        else:
            fresh_jobs.append(j)
    for why, n in skipped.items():
        print(f"⏭  Пропускаю вакансии ({why}): {n}")
    if not fresh_jobs:
        print("✋ Новых вакансий по направлению нет — все уже отработаны.")
        return []

    # Ранжируем каждое направление отдельно (критерии разные), затем
    # чередуем: иначе бюджет прогона съест одно направление целиком.
    print("\n🤖 Оцениваю релевантность через Claude...")
    by_direction = {}
    for j in fresh_jobs:
        by_direction.setdefault(j["direction"], []).append(j)
    ranked_lists = []
    for key, group in by_direction.items():
        d = DIRECTIONS[key]
        print(f"   {d['role']}: {len(group)}")
        ranked_lists.append(score_job_relevance(group, d["pitch"], d["role"]))
    ranked_jobs = [j for row in zip_longest(*ranked_lists) for j in row if j]
    print(f"🎯 К обработке подходит: {len(ranked_jobs)}")
    return ranked_jobs


class RunReport:
    """Что случилось за ОДИН прогон — для итога в Telegram.

    Отдельно от log.csv и logger.print_summary(): те хранят всю историю и
    статистику за всё время, а это — только события этого прогона, не
    сохраняется и в log.csv не пишется. Не путать с итоговой строкой
    "Итог: ..." самого Claude Code (см. CLAUDE.md про Telegram-уведомления
    Claude) — это сообщение отправляет сам бот отдельным вызовом, у него
    своя задача и правило: писать можно имена и компании, Claude Code эта
    инструкция не касается.
    """

    def __init__(self):
        self.sent = []      # [{"name", "company", "contact_type", "action"}]
        self.replies = []   # [{"name", "company", "preview"}]
        self.note = ""       # причина остановки прогона, если она была


def _run_summary_text(report: "RunReport") -> str:
    # _CONTACT_WORD (recruiter/hr/referral → по-русски) определён ниже, у
    # record_replies — тот же подписи, что в её собственной сводке.
    lines = [f"🤖 LinkedIn-бот — итог прогона {datetime.now():%d.%m %H:%M}"]
    messages = [e for e in report.sent if e["action"] == "message"]
    connects = [e for e in report.sent if e["action"] == "connect"]
    lines.append(f"✉️ Писем: {len(messages)} | 🤝 Connect: {len(connects)}")
    for e in report.sent:
        tag = "✉️" if e["action"] == "message" else "🤝"
        kind = _CONTACT_WORD.get(e["contact_type"], "")
        lines.append(f"{tag} {e['name']} — {e['company']}" + (f" [{kind}]" if kind else ""))
    if report.replies:
        lines.append(f"\n💬 Новые ответы ({len(report.replies)}):")
        for r in report.replies:
            lines.append(f"• {r['name']} — {r['company']}: «{r['preview'][:200]}»")
    if report.note:
        lines.append(f"\n🛑 {report.note}")
    if not report.sent and not report.replies and not report.note:
        lines.append("Без новых обращений и ответов.")
    return "\n".join(lines)


def _send_run_summary(report: "RunReport") -> None:
    """Печатает итог (он же попадёт в runs/<дата>.log — вывод дублируется,
    см. _start_run_log) и отправляет его в Telegram, если настроен."""
    text = _run_summary_text(report)
    print(f"\n📨 {text}")
    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        if telegram_notify.send(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, text):
            print("   ✅ Итог отправлен в Telegram")


def main():
    print("=" * 55)
    print("  🤖 LinkedIn Outreach Bot")
    print(f"  {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    print("=" * 55)

    if not acquire_lock():
        print("✋ Бот уже запущен (bot.lock занят) — второй экземпляр не стартую.")
        return
    print(f"📝 Вывод прогона пишется в {_start_run_log()}")
    backup_data_files()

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
    # С этого места что-то реально происходит: итог прогона (письма, connect,
    # ответы, причина остановки) уходит в Telegram и дублируется в run-лог
    # через _send_run_summary в finally — она сработает на любом выходе из
    # функции ниже, включая return'ы и падение по SessionLost/ModelUnavailable.
    report = RunReport()
    try:
        _run_messaging(report, messages_left)
    except SessionLost as e:
        report.note = f"Остановлен: LinkedIn потребовал вход или проверку ({str(e)[:150]})"
        raise
    except ModelUnavailable as e:
        report.note = f"Остановлен: модель Claude недоступна ({str(e)[:150]})"
        raise
    finally:
        _send_run_summary(report)


def _run_messaging(report: "RunReport", messages_left: int) -> None:
    print(f"📨 Сообщений можно отправить: {messages_left} из {MAX_MESSAGES_PER_DAY}")
    print(f"🛡  Потолок обращений за прогон: {MAX_ACTIONS_PER_RUN}")
    print(f"🐢 Щадящий режим: вакансий до {MAX_JOBS_PER_RUN}, поисков людей до "
          f"{MAX_PEOPLE_SEARCHES_PER_RUN}, профилей из очереди до {FOLLOW_UP_CHECKS_PER_RUN}")

    # Недельный потолок приглашений — отдельный от дневного лимита сообщений.
    connects_week = get_connects_last_week()
    connects_left = MAX_CONNECTS_PER_WEEK - connects_week
    print(f"🤝 Connect за 7 дней: {connects_week} из {MAX_CONNECTS_PER_WEEK} "
          f"(осталось {max(connects_left, 0)})")
    if connects_left <= 0:
        print("   ⚠️ Недельный лимит приглашений исчерпан — сегодня только дожим "
              "принявших, новых людей не беру")

    messaged_urls = get_messaged_urls()
    pending_urls = get_pending_connect_urls()
    final_failed = get_final_failure_urls()
    # Не трогаем в этом прогоне: написанных, ждущих принятия и тех, у кого
    # последняя попытка упёрлась в окончательную причину (нет ссылки
    # приглашения и т.п.) — иначе они съедают слот в каждом прогоне.
    sent_urls = messaged_urls | pending_urls | final_failed
    # pending_urls — все, кому когда-либо уходило приглашение (им заново не
    # шлём), а ждут принятия из них только те, кто ещё не получил письма и
    # не снят с очереди: печатаем именно это число.
    print(f"📋 Написано сообщений: {len(messaged_urls)} | ждут принятия приглашения: "
          f"{len(get_pending_connect_records())} | не трогаем (окончательный отказ): "
          f"{len(final_failed)}\n")

    # Дальше — долгая работа с паузами; до этого места прогон либо уже
    # вышел (не то время, лимит выбран), либо занял секунду.
    if keep_awake():
        print("☕ Mac не уснёт, пока идёт прогон")

    # До браузера: без модели ни проверить вакансию, ни написать письмо, и
    # открывать LinkedIn незачем. Недоступна — ModelUnavailable, прогон
    # останавливается (см. __main__).
    check_model()
    print("🧠 Модель отвечает")
    reset_people_searches()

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
        if known_convos.ok and not conversations_look_complete(len(known_convos)):
            known_convos.ok = False

        # Без этого списка любая отправка — лотерея: не зная, кому уже
        # писали, бот пишет повторно (так вышло дважды). Лучше не сделать
        # ничего, чем прислать человеку второе письмо.
        if not known_convos.ok:
            print("\n🛑 Список переписок не собран — прогон остановлен.")
            print("   Отправлять письма вслепую нельзя: рискуем написать повторно.")
            report.note = "Список переписок не собран — прогон остановлен без писем"
            _close(browser, context)
            return

        # Кто ответил на письма — по тому же списку, без единой страницы.
        # Учёт не должен ронять прогон: это статистика, а не защита.
        try:
            record_replies(known_convos, report=report)
        except Exception as e:
            print(f"   ⚠️ Ответы на письма не посчитаны: {str(e)[:90]}")

        # Сначала дожимаем тех, кто уже принял запрос: у них шанс на ответ
        # выше, чем у нового холодного контакта.
        used, follow_up_tries = follow_up_accepted(page, messages_left, sent_urls, known_convos,
                                                    report=report)
        messages_left -= used
        if messages_left <= 0:
            print("\n✅ Дневной лимит сообщений израсходован на дожим принявших.")
            _close(browser, context)
            print("\n" + "=" * 55)
            print_summary()
            print("=" * 55)
            return
        # Новым людям почти всегда нужно приглашение: писать напрямую можно
        # только контактам и открытым профилям. Без лимита бот генерировал
        # письмо каждому (вызов модели), получал отказ и после пяти таких
        # подряд останавливался с «похоже, что-то сломалось». Незачем и
        # собирать вакансии — лимит скользящий и освободится сам.
        if connects_left <= 0:
            print("\n✋ Недельный лимит приглашений исчерпан — новых людей сегодня "
                  "не беру, вакансии не собираю.")
            _close(browser, context)
            print("\n" + "=" * 55)
            print_summary()
            print("=" * 55)
            return

        # Дожим выбрал весь потолок обращений — новых людей брать некому, и
        # поиски были бы пустой нагрузкой на аккаунт.
        if follow_up_tries >= MAX_ACTIONS_PER_RUN:
            print(f"\n✅ Потолок обращений за прогон выбран дожимом принявших "
                  f"({follow_up_tries}/{MAX_ACTIONS_PER_RUN}) — вакансии не собираю.")
            _close(browser, context)
            print("\n" + "=" * 55)
            print_summary()
            print("=" * 55)
            return

        # Сбор вакансий. Берём глубже 15 свежайших: отработанные отсеются
        # ниже, и без запаса после пары дней бот оставался без новых людей.
        print("\n🔍 Собираю вакансии...")
        all_jobs = collect_all_jobs(page, max_per_query=40)
        if not all_jobs:
            print("❌ Вакансии не найдены.")
            _close(browser, context)
            return

        ranked_jobs = select_jobs(all_jobs)
        if not ranked_jobs:
            _close(browser, context)
            print("\n" + "=" * 55)
            print_summary()
            print("=" * 55)
            return

        messages_sent = 0               # доставленные сообщения — против дневного лимита
        actions = follow_up_tries       # любые обращения — против потолка прогона;
                                        # дожим тоже обращения, раньше он не считался
        fail_streak = 0                 # неудачи подряд — признак поломки
        jobs_opened = 0                 # открытые страницы вакансий

        def budget_left():
            return (messages_sent < messages_left
                    and actions < MAX_ACTIONS_PER_RUN
                    and fail_streak < MAX_FAIL_STREAK
                    and connects_left > 0)

        def contact(job: dict, person: dict) -> None:
            """Одно обращение к человеку по вакансии: письмо или приглашение.

            person["contact_type"]: "recruiter" — со страницы вакансии,
            "hr" / "referral" — найден поиском по компании. Раньше это были
            два одинаковых цикла по 60 строк, и каждую защиту приходилось
            вставлять дважды.
            """
            nonlocal messages_sent, actions, connects_left, fail_streak
            d = DIRECTIONS[job["direction"]]
            kind = person.get("contact_type", "referral")
            label = f" ({person.get('role', '')}) [{kind}]" if kind != "recruiter" else ""
            print(f"\n   → {person['name']}{label}")

            if already_in_conversations(person["name"], known_convos):
                print("   ⏭️  Уже есть переписка — пропускаю")
                sent_urls.add(person["url"])
                return

            # Всегда готовим ПОЛНОЕ письмо: записок к connect не прикладываем,
            # текст уходит отдельно — сразу или после принятия запроса.
            print("   💬 Генерирую сообщение...")
            try:
                if kind == "recruiter":
                    message = generate_message(
                        job_title=job["title"], company=job["company"],
                        recruiter_name=person["name"],
                        job_description=job.get("description", ""),
                        contact_role=person.get("role", ""), job_url=job["url"],
                        pitch=d["pitch"], role=d["role"])
                else:
                    message = generate_referral_message(
                        contact_name=person["name"], company=job["company"],
                        job_url=job["url"], job_title=job.get("title", ""),
                        job_description=job.get("description", ""),
                        contact_role=person.get("role", ""), contact_type=kind,
                        pitch=d["pitch"], role=d["role"])
            except Exception as e:
                print(f"   ❌ Ошибка генерации: {e}")
                return

            print(f"   📝 сообщение ({len(message)} симв.): {message[:70]}...")
            print("   📨 Отправляю...")
            result = send_connection_request(page, person["url"], message,
                                             allow_connect=connects_left > 0,
                                             cv_path=d["cv"])
            actions += 1
            if result["success"]:
                if result.get("action") == "message":
                    messages_sent += 1
                elif result.get("action") == "connect":
                    connects_left -= 1
                # sent_urls — «не трогаем дальше в этом прогоне»: и написанные,
                # и те, кому ушёл connect (писать им можно будет только после
                # принятия). Разделение «написан» / «ждёт» — в logger.py.
                sent_urls.add(person["url"])
                fail_streak = 0
                print(f"   ✅ {result['reason']}")
                report.sent.append({"name": person["name"], "company": job.get("company", "—"),
                                    "contact_type": kind, "action": result["action"]})
            elif result.get("action") == "pending":
                # Приглашение уже висит (отправлено вручную или раньше) —
                # это не поломка, в серию неудач не идёт: пять таких подряд
                # останавливали прогон с «похоже, что-то сломалось».
                sent_urls.add(person["url"])
                print(f"   ⏸  {result['reason']}")
            elif result.get("uncertain"):
                # Send нажата, исход неизвестен: письмо могло уйти. Второй раз
                # в этом прогоне (через другую вакансию) не пишем; в серию
                # неудач идёт — пропавшее поле может значить, что сломалось.
                sent_urls.add(person["url"])
                fail_streak += 1
                print(f"   ⚠️ {result['reason']}")
            else:
                fail_streak += 1
                print(f"   ❌ {result['reason']}")

            write_log(dict(job, recruiter_name=person["name"], recruiter_url=person["url"],
                           contact_type=kind),
                      message, result["success"], result["reason"], result.get("action", ""))

            if budget_left():
                delay = random.randint(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
                print(f"   ⏳ Пауза {delay//60} мин {delay%60} сек...")
                time.sleep(delay)

        for job in ranked_jobs:
            if not budget_left():
                if fail_streak >= MAX_FAIL_STREAK:
                    print(f"\n🛑 {fail_streak} неудач подряд — похоже, что-то сломалось. "
                          f"Останавливаюсь, чтобы не ходить по живым профилям вслепую.")
                elif connects_left <= 0:
                    print("\n✋ Недельный лимит приглашений исчерпан посреди прогона — "
                          "новых людей больше не беру.")
                else:
                    print(f"\n✅ Бюджет прогона исчерпан: сообщений {messages_sent}/"
                          f"{messages_left}, обращений {actions}/{MAX_ACTIONS_PER_RUN}")
                break
            if jobs_opened >= MAX_JOBS_PER_RUN:
                print(f"\n✅ Потолок вакансий за прогон ({MAX_JOBS_PER_RUN}) — "
                      "остальные в следующий раз")
                break
            # Останавливаемся заранее: оборванный на середине поиск людей
            # записал бы вакансию как «без контактов».
            if people_searches_done() + PEOPLE_SEARCHES_PER_JOB > MAX_PEOPLE_SEARCHES_PER_RUN:
                print(f"\n✅ Потолок поисков людей за прогон: открыто "
                      f"{people_searches_done()} из {MAX_PEOPLE_SEARCHES_PER_RUN} — "
                      "остальные вакансии в следующий раз")
                break

            print(f"\n📋 {job['title']} — {job['company']} "
                  f"[{DIRECTIONS[job['direction']]['role']}]")
            print("   📄 Загружаю вакансию...")
            jobs_opened += 1
            if not load_job_page(page, job):
                print("   ⏭️  Страница вакансии не загрузилась — вернусь в следующий раз")
                continue
            # Писать людям по закрытой вакансии бессмысленно: получатель
            # откроет ссылку и увидит «No longer accepting applications».
            if job.get("closed"):
                print("   ⏭️  Вакансия закрыта (No longer accepting applications) — пропускаю")
                mark_job(job["url"], "closed", job["title"], job["company"])
                continue

            # Сначала — хватает ли опыта, потом — поиск людей. Отклик туда,
            # где опыта явно не хватает (10+ лет, узкая платформа, «только
            # для граждан ОАЭ»), только портит впечатление: так вышло с
            # Senior CAMS Business Analyst в Luxoft.
            d = DIRECTIONS[job["direction"]]
            fit = get_job_fit(job["url"], FIT_RULES_REV) or assess_fit(
                job["title"], job["company"], job.get("description", ""),
                d["pitch"], d["role"])
            if fit["verdict"] != "unknown":
                set_job_fit(job["url"], fit["verdict"], fit["reason"],
                            job["title"], job["company"], FIT_RULES_REV)
            if fit["verdict"] == "mismatch":
                print(f"   ⏭️  Опыта явно не хватает: {fit['reason']}")
                continue
            if fit["verdict"] == "unknown":
                # Claude не ответил — хватает ли опыта, неизвестно. Людям по
                # такой вакансии не пишем; статус не ставим, чтобы она вернулась
                # в следующий прогон, как при незагрузившейся странице.
                print(f"   ⏭️  Соответствие опыту проверить не удалось ({fit['reason']}) — "
                      "вернусь в следующий раз")
                continue
            if fit["verdict"] == "stretch":
                print(f"   ℹ️  С натяжкой: {fit['reason']}")

            people = [dict(r, contact_type="recruiter") for r in hiring_team_from_page(page)]
            if people:
                # Рекрутеру вакансии пишут все. По журналу на 15.11 разговор
                # не завязался ни с одним из 16 таких адресатов, а с коллегами
                # — с 13 из 31. Раньше при наличии рекрутеров коллегу не
                # искали вовсе; теперь он идёт вдобавок к ним.
                print("   👥 Рекрутеры на странице есть — ищу ещё коллегу для реферала...")
                on_page = {p["url"] for p in people}
                people += [p for p in find_company_contacts(page, job, hr=False)
                           if p["url"] not in on_page]
            else:
                print("   ⏭️  Рекрутеров на странице нет — ищу HR в компании...")
                people = find_company_contacts(page, job)
                if not people:
                    print("   ⏭️  HR в компании не найден — вернусь через неделю")
                    mark_job(job["url"], "no_contacts", job["title"], job["company"])
                    continue

            fresh = [p for p in people
                     if p["url"] not in sent_urls and not is_blocked(p["url"])]
            print(f"   👥 Найдено людей: {len(people)}, новых: {len(fresh)}")
            if not fresh:
                print("   ⏭️  Всем уже писали — вакансия отработана")
                mark_job(job["url"], "done", job["title"], job["company"])
                continue

            cut_by_budget = False
            for person in fresh:
                if not budget_left():
                    cut_by_budget = True
                    break
                contact(job, person)

            # done  — все найденные обойдены, возвращаться незачем;
            # open  — прервались по бюджету, остались новые люди;
            # retry — обошли всех, но часть с ошибками: лог решит, какие из
            #         них окончательные, остальным положена ещё попытка.
            remaining = [p for p in fresh if p["url"] not in sent_urls]
            status = "done" if not remaining else ("open" if cut_by_budget else "retry")
            mark_job(job["url"], status, job["title"], job["company"])

        _close(browser, context)

    print("\n" + "=" * 55)
    print_summary()
    print("=" * 55)


if __name__ == "__main__":
    try:
        main()
    except SessionLost as e:
        # Браузер закрывается вместе с Playwright; cookies НЕ сохраняем —
        # сессия уже в состоянии проверки, затирать ею рабочие незачем.
        print(f"\n🛑 LinkedIn открыл вход или проверку безопасности вместо страницы:")
        print(f"   {e}")
        print("   Прогон остановлен — долбить стену подряд значит нарваться на")
        print("   ограничение аккаунта. Запусти вручную (python -u main.py) и пройди")
        print("   проверку: cookies обновятся, и фоновые прогоны заработают снова.")
        print("\n" + "=" * 55)
        print_summary()
        print("=" * 55)
        sys.exit(2)
    except ModelUnavailable as e:
        print(f"\n🛑 Модель Claude недоступна: {e}")
        print("   Прогон остановлен: без неё бот не может проверить, подходит ли")
        print("   вакансия, и писал бы по всем подряд шаблоном. Причина — в аккаунте")
        print("   Anthropic (ключ, доступ, оплата); после её устранения запусти снова.")
        print("\n" + "=" * 55)
        print_summary()
        print("=" * 55)
        sys.exit(3)
