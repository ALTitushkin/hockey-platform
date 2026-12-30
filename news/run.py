"""CLI новостника «Культура хоккея». Сервис публикует сам при чистом гарде (NEWS_AUTO_PUBLISH=1).

    python -m news.run night [--date YYYY-MM-DD] [--llm [chain]] [--review]  # «Ночь наших» (МСК)
    python -m news.run league [--date YYYY-MM-DD] [--review]                 # «Ночь в НХЛ» — вся лига
    python -m news.run publish [--date YYYY-MM-DD] [--to tg,max] [--kind night|league]  # черновик → каналы
    python -m news.run sync-registry                       # новые наши из НХЛ → реестр со status=new
    python -m news.run sync-names                          # русские имена всей лиги из Wikidata
    python -m news.run serve                               # сервис: сбор по утрам + кнопки в личке

Черновики и отчёт гарда пишутся в news/out/ (в git не попадает). Секреты — news/.env.
"""

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from news import (
    achievements,
    content_plan,
    events,
    guard,
    injuries,
    intrigue,
    levels,
    match_facts,
    names,
    nhl,
    publish,
    registry,
    service,
    stories,
    weekly,
)
from news.card import render_card, render_tonight_card
from news.competition import Scope, edition_for, reports_scope
from news.digest import NOT_PLAYED, render_caption, render_league, render_night, render_tonight, tonight_hook
from news.llm import ask

ROOT = Path(__file__).parent
PLAYERS = ROOT / "data" / "players.json"
TEAMS = ROOT / "data" / "teams.json"
SEASON = os.environ.get("NEWS_SEASON") or edition_for(datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat())


def configured_scope() -> Scope:
    """Explicit configured phase; unsupported tournaments fail instead of borrowing NHL rules."""
    return Scope(SEASON, os.environ.get("NEWS_PHASE", "regular"), os.environ.get("NEWS_COMPETITION", "nhl"))


def load():
    """Реестр наших (с изменениями сервера — registry.load) и русские названия клубов."""
    return registry.load(), json.loads(TEAMS.read_text(encoding="utf-8"))


def wiki_names() -> dict[str, str]:
    return json.loads(names.FILE.read_text(encoding="utf-8")) if names.FILE.exists() else {}


def audit_registry(msk: str, _last_try: bool) -> str:
    """Утренняя сверка реестра с составами НХЛ; изменения — владельцу одним сообщением."""
    _, teams = load()
    report = registry.audit(nhl.fetch_json, sorted(teams), lambda: nhl.fetch_nationals(SEASON), wiki_names(), msk)
    if report:
        publish.tg_call("sendMessage", {"chat_id": os.environ.get("OWNER_CHAT_ID", ""),
                                        "text": "👥 Реестр наших — изменения:\n" + "\n".join(report)})
    for line in report:
        print(f"  ↳ {line}", flush=True)
    return "ok"


def build_night(msk: str, chain: str | None, review: bool, last_try: bool = True) -> str:
    """Собрать выпуск даты (МСК) → "ok" | "nogames" | "pending" | "guard" (гард нашёл проблемы).
    chain=None — без модели, "" — цепочка из NEWS_LLM. last_try=False и матчи ещё идут → "pending"."""
    if review and publish.draft_path(msk).exists():
        return deliver_draft(msk, "night")
    reg, teams = load()
    players = {k: v for k, v in reg["players"].items() if v.get("ru")}
    # Утро по Москве = вечер предыдущей даты в Северной Америке.
    nhl_date = (date.fromisoformat(msk) - timedelta(days=1)).isoformat()
    if not last_try and nhl.pending_games(nhl_date):
        return "pending"

    reports = nhl.collect_night(nhl_date, {int(p) for p in players})
    if not reports and last_try and nhl.pending_games(nhl_date):
        return "pending"
    candidates = {s.pid for report in reports for s in report.skaters}
    try:
        found = events.detect(reports, events.context(reports))
    except RuntimeError as e:  # нет событий — не повод молчать: «Главное» выберется по очкам
        print(f"  ↳ события не собраны: {e}")
        found = []
    found.extend(events.scoring_streaks(reports, candidates))
    highlights = events.headline(found)
    highlights, rubric_headline = content_plan.choose(
        highlights, players, content_plan.previous_headline(publish.draft_path(msk, "league")))
    text, facts = render_night(reports, players, teams, msk, highlights)
    if not text:
        print(f"{msk}: наши не играли (НХЛ {nhl_date}) — поста нет")
        return "nogames"

    variant, phrase = "шаблон", None
    if chain is not None:
        # Causal/team attribution is rendered from game relations. Membership-only
        # lexical guards cannot validate unrestricted generated match narratives.
        phrase = match_facts.night_intro(reports, players, teams, highlights)
        if phrase:
            variant = "шаблон + вводная по фактам матча"
    # Модели дали полный текст по матчам (render_night) — ей нужен контекст. В канал идёт подпись
    # к карточке: счёт матчей на картинке, в тексте сюжет и очки наших.
    final, facts = render_caption(reports, players, teams, msk, highlights, phrase, rubric_headline=rubric_headline)
    if publish.visible_len(final) > publish.CAPTION_LIMIT:  # не влезает в подпись — без клубов в скобках
        final, facts = render_caption(reports, players, teams, msk, highlights, phrase,
                                      with_teams=False, rubric_headline=rubric_headline)
        variant += " · компактно"
    issues = guard.check(final, facts, players, teams)

    card = render_card(reports, players, teams, msk, publish.OUT / f"{msk}_night.png", highlights)
    path = publish.save_draft(msk, final, issues, variant, str(card),
                              data=achievements.snapshot(highlights, final, nhl_date, reports_scope(reports)))
    print(final, "\n")
    print(f"— вариант: {variant} · матчей: {len(reports)} · гард: {'чисто' if not issues else '; '.join(issues)}")
    print(f"— черновик: {path}")
    if review and not issues and os.environ.get("NEWS_AUTO_PUBLISH") == "1":
        ok, info = publish.auto_publish(msk)
        print(f"— автопубликация: {'ок' if ok else 'ошибка'} — {info}")
    elif review:  # гард не чист или автопубликация выключена — черновик владельцу с кнопками
        ok, info = publish.review(msk)
        print(f"— владельцу в личку: {'ок' if ok else 'ошибка'} — {info}")
    return ("guard" if issues else "ok") if not review or ok else "retry"


def build_league(msk: str, review: bool, last_try: bool = True) -> str:
    """«Ночь в НХЛ»: все матчи, события всей лиги. Без вводной от модели — промпт под лигу ещё не прогнан
    через eval. В посте только игроки с русским именем (наш реестр или Wikidata)."""
    if review and publish.draft_path(msk, "league").exists():
        return deliver_draft(msk, "league")
    reg, teams = load()
    nhl_date = (date.fromisoformat(msk) - timedelta(days=1)).isoformat()
    if not last_try and nhl.pending_games(nhl_date):
        return "pending"
    reports = nhl.collect_night(nhl_date, None)
    if not reports:
        if last_try and nhl.pending_games(nhl_date):
            return "pending"
        print(f"{msk}: в НХЛ матчей не было ({nhl_date}) — поста нет")
        return "nogames"
    pids = {ln.pid for r in reports for ln in r.skaters + r.goalies}
    players = names.league_players(pids, reg["players"])
    games = {}
    for game in reports:
        try:
            games[game.game_id] = {"scoring": nhl.fetch_json(f"{nhl.WEB}/gamecenter/{game.game_id}/landing")
                                   .get("summary", {}).get("scoring", [])}
        except RuntimeError:
            continue
    try:
        context = events.context(reports, games=games)
        found = [e for e in events.detect(reports, context) if str(e.pid) in players]
    except RuntimeError as e:
        print(f"  ↳ события не собраны: {e}")
        found = []
        context = {"games": games}
    top_ids = {s.pid for s in sorted(
        (s for r in reports for s in r.skaters if str(s.pid) in players),
        key=lambda s: (-getattr(s, "points", 0), -getattr(s, "goals", 0)))[:10]}
    streak_candidates = top_ids | {e.pid for e in found}
    found.extend(events.scoring_streaks(reports, streak_candidates))
    highlights = events.headline(found, limit=5)
    text, facts = render_league(reports, players, teams, msk, highlights)
    comebacks = [event for r in reports
                 if (event := match_facts.comeback(r, context.get("games", {}).get(r.game_id, {}).get("scoring", [])))]
    if comebacks:
        section = "🔥 <b>Камбэки</b>\n" + "\n".join(match_facts.comeback_text(e, teams) for e in comebacks)
        head, sep, footer = text.rpartition("\n\n")
        text = head + "\n\n" + section + sep + footer
        for event in comebacks:
            facts["numbers"] |= set(event["from"]) | set(event["final"])
    issues = guard.check(text, facts, players, teams)
    card = render_card(reports, players, teams, msk, publish.OUT / f"{msk}_league.png", highlights, league=True)
    path = publish.save_draft(msk, text, issues, "шаблон", str(card), kind="league",
                              data=achievements.snapshot(highlights, text, nhl_date, reports_scope(reports)))
    print(text, "\n")
    print(f"— матчей: {len(reports)} · с русским именем {len(players)} из {len(pids)} · "
          f"гард: {'чисто' if not issues else '; '.join(issues)}\n— черновик: {path}")
    if review and not issues and os.environ.get("NEWS_AUTO_PUBLISH") == "1":
        ok, info = publish.auto_publish(msk, kind="league")
        print(f"— автопубликация: {'ок' if ok else 'ошибка'} — {info}")
    elif review:
        ok, info = publish.review(msk, kind="league")
        print(f"— владельцу в личку: {'ок' if ok else 'ошибка'} — {info}")
    return ("guard" if issues else "ok") if not review or ok else "retry"


def deliver_draft(msk: str, kind: str) -> str:
    """Повторная доставка сохранённого поста без пересборки и сброса решения владельца."""
    d = json.loads(publish.draft_path(msk, kind).read_text(encoding="utf-8"))
    if d.get("rejected"):
        return "ok"
    if not d["issues"] and d.get("data", {}).get("auto", True) and os.environ.get("NEWS_AUTO_PUBLISH") == "1":
        ok, info = publish.auto_publish(msk, kind=kind)
    else:
        ok, info = publish.review(msk, kind=kind)
    print(f"— доставка {kind}: {info}")
    return ("guard" if d["issues"] else "ok") if ok else "retry"


def build_weekly(msk: str, review: bool, last_try: bool = True) -> str:
    """Monday recap of the previous Mon–Sun, with normal guarded delivery."""
    start, end = weekly.period(msk)
    path = publish.draft_path(msk, "weekly")
    if path.exists():
        if review:
            return deliver_draft(msk, "weekly")
        draft = json.loads(path.read_text(encoding="utf-8"))
        print(draft["text"])
        return "guard" if draft["issues"] else "ok"
    # Never label a partial Sunday as a complete week, even after the daily deadline.
    if nhl.pending_games(end):
        return "pending"
    reg, teams = load()
    players = reg["players"]
    named = {pid: player for pid, player in players.items()
             if player.get("ru") and player.get("surname") and player.get("status") == "confirmed"}
    if len(named) != len(players):
        print(f"— недельный выпуск: {len(players) - len(named)} записей реестра ждут подтверждения имени")
    data = weekly.collect(msk, named, scope=configured_scope())
    data["achievements"] = achievements.load(publish.OUT, start, end, named,
                                              os.environ.get("NEWS_CHANNEL", ""), scope=configured_scope())
    text, facts = weekly.render(data, named)
    if not text:
        return "nogames"
    if publish.visible_len(text) > 4096:
        raise RuntimeError("Недельный отчёт не помещается в сообщение: нужна редакторская сборка")
    issues = guard.check(text, facts, named, teams, publish=True)
    publish.save_draft(msk, text, issues, "Недельные итоги NHL", kind="weekly",
                       data={**data, "auto": not issues})
    print(text, "\n")
    print(f"— неделя: {start} — {end}; полевые: {len(data['skaters'])}; вратари: {len(data['goalies'])}")
    return deliver_draft(msk, "weekly") if review else ("guard" if issues else "ok")


MSK = ZoneInfo("Europe/Moscow")
# статус ESPN → пометка в посте; «Day-To-Day» в injuries.OUT не входит — такие часто играют


def tonight_roster(teams_playing: set[str], players: dict, msk: str) -> dict[str, list[dict]]:
    """Наши в клубах вечера и сыграл ли каждый в прошлом матче клуба. Дорогая часть (2 запроса на клуб),
    поэтому один раз при сборке: до сегодняшних матчей прошлый матч не меняется."""
    lineups = {t: nhl.last_lineup(t, SEASON, msk, scope=configured_scope()) for t in teams_playing}
    roster: dict[str, list[dict]] = {}
    for p in nhl.fetch_nationals(SEASON):
        rec = players.get(str(p["pid"]))
        if rec and p.get("team") in teams_playing:
            roster.setdefault(p["team"], []).append({"pid": p["pid"], "surname": rec["surname"],
                                                     "name": p["name"], "played": p["pid"] in lineups[p["team"]],
                                                     "goalie": p.get("goalie", False)})
    return roster


def split_roster(roster: dict[str, list[dict]], out: dict[str, str]) -> tuple[dict, dict]:
    """→ (наши в составах, не сыграют с причиной). Статистика сезона одна не годится: Романов и Демидов
    на травме, а 25.10.2026 попали в пост (замечание владельца). Теперь такие — с пометкой, не пропадают."""
    ours: dict[str, list[tuple[int, str]]] = {}
    skip: dict[str, list[tuple[int, str, str]]] = {}
    for team, recs in roster.items():
        for r in recs:
            status = out.get(injuries.norm(r["name"]))
            if status:
                skip.setdefault(team, []).append((r["pid"], r["surname"], injuries.absence_reason(status)))
            elif not r["played"]:
                skip.setdefault(team, []).append((r["pid"], r["surname"], NOT_PLAYED))
            else:
                ours.setdefault(team, []).append((r["pid"], r["surname"]))
    return ours, skip


def render_tonight_post(games: list[dict], ours: dict, skip: dict, players: dict, teams: dict, msk: str,
                        items: list[dict], roster: dict):
    playing = {pid for recs in ours.values() for pid, _ in recs}
    goalies = {r["pid"] for recs in roster.values() for r in recs if r.get("goalie")}
    text, facts = render_tonight(games, ours, teams, msk, MSK, skip, intrigue.pick(items, playing),
                                 tonight_hook(games, ours, goalies, teams))
    issues = guard.check(text, facts, players, teams) if text else []
    card = render_tonight_card(games, ours, teams, msk, MSK, publish.OUT / f"{msk}_tonight.png") \
        if text else None
    return text, issues, card


def build_tonight(msk: str, review: bool) -> str:
    """«Сегодня ночью»: матчи НХЛ, которые ещё не начались, по московскому времени, и наши в составах.
    Вечер по Москве = та же дата в Северной Америке. Травмы потом перепроверяет refresh_tonight."""
    if review and publish.draft_path(msk, "tonight").exists():
        return deliver_draft(msk, "tonight")
    reg, teams = load()
    games = nhl.upcoming_games(msk)
    players = {k: v for k, v in reg["players"].items() if v.get("ru")}
    roster = tonight_roster({t for g in games for t in (g["home"], g["away"])}, players, msk)
    out = injuries.injured()
    ours, skip = split_roster(roster, out)
    # один запрос на нашего в составе + таблица — только при сборке, перепроверка их не повторяет
    items = intrigue.collect(ours) + intrigue.team_items({t for g in games for t in (g["home"], g["away"])}, teams)
    text, issues, card = render_tonight_post(games, ours, skip, players, teams, msk, items, roster)
    if not text:
        print(f"{msk}: матчей впереди нет — поста нет")
        return "nogames"
    path = publish.save_draft(msk, text, issues, "шаблон", str(card), kind="tonight",
                              data={"games": games, "roster": roster, "out": out, "items": items})
    print(text, f"\n\n— гард: {'чисто' if not issues else '; '.join(issues)}\n— черновик: {path}")
    if review and not issues and os.environ.get("NEWS_AUTO_PUBLISH") == "1":
        ok, info = publish.auto_publish(msk, kind="tonight")
        print(f"— автопубликация: {'ок' if ok else 'ошибка'} — {info}")
    elif review:
        ok, info = publish.review(msk, kind="tonight")
        print(f"— владельцу в личку: {'ок' if ok else 'ошибка'} — {info}")
    return ("guard" if issues else "ok") if not review or ok else "retry"


def refresh_tonight(msk: str, now: datetime, fetch=None) -> str | None:
    """Перепроверка вышедшей «Сегодня ночью»: травмы объявляют днём и вечером. Один запрос к ESPN, без
    повторного обхода клубов; клубы, чей матч уже начался, не трогаем. Изменилось — правим пост в канале
    (editMessageMedia), владельцу отчёт. → строка для лога или None, если проверять нечего."""
    path = publish.draft_path(msk, "tonight")
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    data, mids = d.get("data"), d.get("messages", {}).get("tg")
    if not data or "roster" not in data or not mids or "tg" not in d.get("published", []):
        return None
    if len(mids) > 1:  # подпись не влезла и ушла отдельным текстом — правкой картинки не обновить
        return None
    games, roster, old_out = data["games"], data["roster"], data["out"]
    soon = {t for g in games if datetime.fromisoformat(g["start"].replace("Z", "+00:00")) > now
            for t in (g["home"], g["away"])}
    if not soon:
        return None
    fresh = injuries.injured(fetch) if fetch else injuries.injured()
    if not fresh:  # ESPN не ответил — не путаем «нет данных» с «все выздоровели»
        return "травмы недоступны"
    names = {injuries.norm(r["name"]) for t in soon for r in roster.get(t, [])}
    out = {k: v for k, v in old_out.items() if k not in names} | {k: v for k, v in fresh.items() if k in names}
    old_ours, old_skip = split_roster(roster, old_out)
    ours, skip = split_roster(roster, out)
    if ours == old_ours and skip == old_skip:
        return "состав без изменений"
    was = {s for v in old_ours.values() for _, s in v}
    now_in = {s for v in ours.values() for _, s in v}
    change = "; ".join(x for x in ("не сыграют: " + ", ".join(sorted(was - now_in)) if was - now_in else "",
                                   "вернулись: " + ", ".join(sorted(now_in - was)) if now_in - was else "") if x) \
        or "сменилась причина"
    reg, teams = load()
    players = {k: v for k, v in reg["players"].items() if v.get("ru")}
    text, issues, card = render_tonight_post(games, ours, skip, players, teams, msk, data.get("items", []), roster)
    owner = os.environ.get("OWNER_CHAT_ID", "")
    if issues:
        publish.tg_call("sendMessage", {"chat_id": owner, "text": f"⚠️ «Сегодня ночью»: состав изменился ({change}), "
                                        "но гард не пропустил правку — пост не тронут"})
        return f"гард: {'; '.join(issues)}"
    ok, info = publish.edit_photo(os.environ.get("NEWS_CHANNEL", ""), mids[0], text, str(card))
    if not ok:
        return f"правка не прошла: {info}"
    d.update(text=text, card=str(card), data={**data, "out": out})
    path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    publish.tg_call("sendMessage", {"chat_id": owner, "text": f"🔄 «Сегодня ночью»: обновил пост — {change}"})
    return f"обновлено: {change}"


def cmd_tonight(args) -> int:
    msk = args.date or datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    return 1 if build_tonight(msk, args.review) == "guard" else 0


def cmd_league(args) -> int:
    msk = args.date or datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    return 1 if build_league(msk, args.review) == "guard" else 0


def cmd_weekly(args) -> int:
    today = datetime.now(MSK).date()
    msk = args.date or (today - timedelta(days=today.weekday())).isoformat()
    result = build_weekly(msk, args.review)
    return 0 if result in ("ok", "nogames") else 1


def cmd_sync_names(_args) -> int:
    print(f"Русских имён из Wikidata: {names.sync()} → {names.FILE}")
    return 0


def cmd_night(args) -> int:
    msk = args.date or datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    return 1 if build_night(msk, args.llm, args.review) == "guard" else 0


def revalidate_draft(msk: str, kind: str, expected: str) -> tuple[bool, str]:
    from news import revalidation
    reg, teams = load()
    ours = {key: value for key, value in reg["players"].items() if value.get("ru")}
    return revalidation.refresh(msk, kind, expected, datetime.now(MSK),
                                lambda url: nhl.fetch_json(url, retries=1, timeout=5), ours,
                                teams, names.league_players)


def run_stories(now: datetime) -> list[str]:
    """Проход по ленте NHL.com. Черновики владельцу, пока не включена NEWS_STORIES_AUTO=1:
    рубрика новая, гард пересказа ещё не обкатан на живых новостях."""
    reg, teams = load()
    ours = {k: v for k, v in reg["players"].items() if v.get("ru")}
    owner = os.environ.get("OWNER_CHAT_ID", "")

    def write(prompt, accept):
        return ask(prompt, accept, stories.clean)

    def deliver(msk: str, kind: str) -> tuple[bool, str]:
        d = json.loads(publish.draft_path(msk, kind).read_text(encoding="utf-8"))
        if os.environ.get("NEWS_STORIES_AUTO") == "1" and d["data"].get("auto"):
            ok, info = publish.auto_publish(msk, kind=kind)
        else:
            ok, info = publish.review(msk, kind=kind)
        return ok, ("канал: " if os.environ.get("NEWS_STORIES_AUTO") == "1" and d["data"].get("auto")
                    else "редакторская проверка: ") + info

    def notify(text: str) -> None:
        publish.tg_call("sendMessage", {"chat_id": owner, "text": text, "link_preview_options": {"is_disabled": True}})

    def discover(pids: set[int]):
        return registry.from_story(pids, nhl.fetch_json, wiki_names(), now.date().isoformat())

    return stories.process(now, nhl.fetch_json, ours, teams, names.league_players, write,
                           lambda: nhl.fetch_nationals(SEASON), deliver, notify, discover,
                           refresh_fetch=lambda url, timeout: nhl.fetch_json(url, retries=1, timeout=timeout),
                           audit_feed=True)


def cmd_stories(args) -> int:
    now = datetime.now(MSK)
    if args.since:  # ручной прогон: взять новости за последние N часов, даже если сервис их уже видел
        state = stories.load_state(now)
        state["since"] = (now - timedelta(hours=args.since)).isoformat()
        state["seen"] = {}
        stories.save_state(state)
    for line in run_stories(now):
        print(line)
    return 0


def discussion_levels():
    """Уровни в чате обсуждений канала; чат не привязан или Telegram не ответил — без уровней."""
    chat_id = publish.tg_call("getChat", {"chat_id": os.environ.get("NEWS_CHANNEL", "")}) \
        .get("result", {}).get("linked_chat_id")
    if not chat_id:
        print("уровни: чат обсуждений не найден — выключены", flush=True)
        return None
    print(f"уровни: чат обсуждений {chat_id}", flush=True)
    owner = int(os.environ.get("OWNER_CHAT_ID") or 0)
    return levels.Levels(chat_id, skip={owner}).on_update


def cmd_serve(_args) -> int:
    # гард не чист — черновик всё равно у владельца (без кнопки «Опубликовать»), день закрыт
    def night(msk: str, last_try: bool) -> str:
        result = build_night(msk, "", True, last_try)
        return "ok" if result == "guard" else result

    def league(msk: str, last_try: bool) -> str:
        result = build_league(msk, True, last_try)
        return "ok" if result == "guard" else result

    def tonight(msk: str, _last_try: bool) -> str:
        result = build_tonight(msk, True)
        return "ok" if result == "guard" else result

    def week(msk: str, last_try: bool) -> str:
        if date.fromisoformat(msk).weekday() != 0:
            return "nogames"
        result = build_weekly(msk, True, last_try)
        return "ok" if result == "guard" else result

    def recheck(now: datetime) -> list[str]:
        # матчи западного побережья начинаются до 06:00 МСК — после полуночи пост ещё вчерашний
        dates = [(now - timedelta(days=k)).date().isoformat() for k in (0, 1)]
        return [f"перепроверка {msk}: {r}" for msk in dates if (r := refresh_tonight(msk, now))]

    chat_levels, owner = discussion_levels(), os.environ.get("OWNER_CHAT_ID", "")

    def on_message(upd: dict) -> str | None:
        """Личка владельца — команды реестра (/name), чат обсуждений — уровни."""
        msg = upd.get("message") or {}
        if owner and str(msg.get("chat", {}).get("id")) == owner:
            command = (msg.get("text") or "").strip().split()
            if command and command[0] == "/close":
                parts = (msg.get("text") or "").strip().split(maxsplit=4)
                try:
                    if len(parts) != 5:
                        raise ValueError("Формат: /close DATE KIND VERSION причина")
                    publish.close_draft(parts[1], parts[2], parts[3], parts[4])
                    info = "Закрыто с сохранением истории. Пост не отправлен."
                except (OSError, ValueError) as error:
                    info = str(error)
                publish.tg_call("sendMessage", {"chat_id": owner, "text": info[:4000]})
                return "владелец: закрытие редакционной задачи"
            if command and command[0] == "/review":
                try:
                    if len(command) != 3:
                        raise ValueError("Нужны дата и рубрика")
                    ok, info = publish.review(command[1], kind=command[2], force=True)
                except (OSError, ValueError):
                    ok, info = False, "Формат: /review YYYY-MM-DD story-ID (или night/league/tonight/weekly)"
                publish.tg_call("sendMessage", {"chat_id": owner, "text": info[:4000]})
                return f"владелец: повторное ревью {'ок' if ok else 'ошибка'}"
            if (msg.get("text") or "").strip() == "/queue":
                tasks = publish.editorial_pending()
                lines = [f"Редакционная очередь: {len(tasks)}"]
                lines.extend(f"{t['name']}: {t['status']} · версия {t['revision'][:16]} — {t['reasons']}"
                             for t in sorted(tasks, key=lambda t: (t['status'], t['updated']))[:15])
                publish.tg_call("sendMessage", {"chat_id": owner, "text": "\n".join(lines)[:4000]})
                return "владелец: редакционная очередь"
            reply = registry.owner_command(msg.get("text") or "")
            if reply:
                publish.tg_call("sendMessage", {"chat_id": owner, "text": reply})
                return f"владелец: {msg.get('text')} → {reply}"
            return None
        return chat_levels(upd) if chat_levels else None

    service.run_forever([("registry", "NEWS_REGISTRY_AT", "08:00", audit_registry),
                         ("league", "NEWS_LEAGUE_AT", "09:00", league),
                         ("night", "NEWS_REVIEW_AT", "09:30", night),
                         ("weekly", "NEWS_WEEKLY_AT", "12:30", week),
                         ("tonight", "NEWS_TONIGHT_AT", "18:00", tonight)],
                        ticks=[(int(os.environ.get("NEWS_RECHECK_MIN", "30")) * 60, recheck),
                               (int(os.environ.get("NEWS_STORIES_MIN", "15")) * 60, run_stories)],
                        chat=on_message)
    return 0


def cmd_publish(args) -> int:
    msk = args.date or datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    ok, report = publish.publish(msk, args.to.split(","), kind=args.kind)
    print("\n".join(report))
    return 0 if ok else 1


def cmd_sync(_args) -> int:
    reg, _ = load()
    added = []
    for p in nhl.fetch_nationals(SEASON):
        key = str(p["pid"])
        if key not in reg["players"]:
            reg["players"][key] = {"ru": None, "surname": None, "country": p["country"], "status": "new",
                                   "en": p["name"]}
            added.append(f"{p['name']} ({p['team']}, {p['country']})")
    if added:
        reg["_meta"]["updated"] = date.today().isoformat()
        PLAYERS.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Новые в реестре (нужно русское написание):\n  " + "\n  ".join(added) if added else "Новых нет")
    return 0


def cmd_queue(_args) -> int:
    """Local queue inspection; no Telegram requests or model calls."""
    print(json.dumps(publish.editorial_pending(), ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="news.run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("night")
    n.add_argument("--date", help="дата поста по МСК, по умолчанию сегодня")
    n.add_argument("--llm", nargs="?", const="", default=None,
                   help="вводная фраза от модели; цепочка провайдеров через запятую, по умолчанию NEWS_LLM")
    n.add_argument("--review", action="store_true", help="отправить черновик владельцу в личку бота")
    p = sub.add_parser("publish")
    p.add_argument("--date", help="дата черновика по МСК, по умолчанию сегодня")
    p.add_argument("--to", default="tg,max", help="куда: tg, max или оба через запятую")
    p.add_argument("--kind", default="night", choices=["night", "league", "tonight", "weekly"], help="рубрика")
    lg = sub.add_parser("league")
    lg.add_argument("--date", help="дата поста по МСК, по умолчанию сегодня")
    lg.add_argument("--review", action="store_true", help="опубликовать (автопубликация) или в личку владельцу")
    tn = sub.add_parser("tonight")
    tn.add_argument("--date", help="дата по МСК, по умолчанию сегодня")
    tn.add_argument("--review", action="store_true", help="опубликовать (автопубликация) или в личку владельцу")
    wk = sub.add_parser("weekly", help="«Неделя наших»: предыдущая полная неделя, без модели")
    wk.add_argument("--date", help="понедельник выпуска по МСК; по умолчанию понедельник текущей недели")
    wk.add_argument("--review", action="store_true", help="отправить черновик владельцу; автопубликация выключена")
    st = sub.add_parser("stories", help="⚡ инфоповоды из ленты NHL.com → черновики владельцу")
    st.add_argument("--since", type=int, help="взять новости за последние N часов (сбрасывает «уже видел»)")
    sub.add_parser("sync-registry")
    sub.add_parser("queue", help="редакционные задачи независимо от pending_items; без отправки")
    sub.add_parser("audit-registry", help="сверить реестр наших с составами НХЛ (как утром в сервисе)")
    sub.add_parser("sync-names")
    sub.add_parser("serve", help="сервис: утренний сбор + кнопки «Опубликовать/Отклонить» в личке")
    args = ap.parse_args()
    publish.load_env()
    cmds = {"night": cmd_night, "league": cmd_league, "tonight": cmd_tonight, "weekly": cmd_weekly,
            "publish": cmd_publish, "queue": cmd_queue,
            "sync-registry": cmd_sync, "sync-names": cmd_sync_names, "serve": cmd_serve, "stories": cmd_stories,
            "audit-registry": lambda _a: 0 if audit_registry(datetime.now(MSK).date().isoformat(), True) else 1}
    return cmds[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())

