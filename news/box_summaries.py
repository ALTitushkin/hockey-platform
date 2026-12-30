"""Reconstruct a complete NHL week from dated official game sheets."""

from collections import Counter
from datetime import date, timedelta

from news import nhl


def _count(row, key):
    value = row.get(key)
    if type(value) is not int or (value < 0 and key != "plusMinus"):
        raise RuntimeError(f"Некорректная статистика протокола: {key}")
    return value


def _accumulate(box, totals):
    seen = set()
    for side in ("homeTeam", "awayTeam"):
        stats = box["playerByGameStats"][side]
        opponent = "awayTeam" if side == "homeTeam" else "homeTeam"
        other_score = _count(box[opponent], "score")
        shootout = (box.get("gameOutcome") or {}).get("lastPeriodType") == "SO"
        lost_shootout = shootout and other_score == _count(box[side], "score") + 1
        for group in ("forwards", "defense", "goalies"):
            if not isinstance(stats.get(group), list) or not stats[group]:
                raise RuntimeError("Неполный протокол матча")
            active = [p for p in stats[group] if p.get("toi") not in ("00:00", "0:00")]
            if group == "goalies":
                won = _count(box[side], "score") > other_score
                if not active or sum(p.get("decision") == "W" for p in active) != int(won):
                    raise RuntimeError("В протоколе нет однозначного результата вратаря")
            for player in active:
                pid = _count(player, "playerId")
                if not pid or pid in seen or not player.get("toi"):
                    raise RuntimeError("Не удалось однозначно определить участника матча")
                seen.add(pid)
                if group == "goalies":
                    row = totals["goalie"].setdefault(pid, Counter())
                    shots, saves = _count(player, "shotsAgainst"), _count(player, "saves")
                    # Some sheets credit the SO decider as a goal but no shot.
                    # Neither the shootout attempts nor that goal belong in save percentage.
                    extra = _count(player, "goalsAgainst") - (shots - saves)
                    decider = (lost_shootout and len(active) == 1 and player.get("decision") in ("L", "O")
                               and other_score >= shots - saves + 1)  # empty-net goals also count for the team
                    if saves > shots or (extra and not (extra == 1 and decider)):
                        raise RuntimeError("В протоколе не сходятся броски вратаря")
                    clean = len(active) == 1 and shots == saves and other_score == int(lost_shootout)
                    row.update(shotsAgainst=shots, saves=saves, wins=int(player.get("decision") == "W"),
                               shutouts=int(clean))
                else:
                    row = totals["skater"].setdefault(pid, Counter())
                    if _count(player, "goals") + _count(player, "assists") != _count(player, "points"):
                        raise RuntimeError("В протоколе не сходятся очки")
                    row.update({field: _count(player, field) for field in ("goals", "assists", "points", "plusMinus")})
                row["gamesPlayed"] += 1


def fetch_week(start, scope, fetch):
    """Fail the whole report on an unfinished game, missing day or mismatched box."""
    totals = {"skater": {}, "goalie": {}}
    sources, seen = [], set()

    def read(path):
        url = f"{nhl.WEB}/{path}"
        sources.append(url)
        return fetch(url)

    for offset in range(7):
        day = (date.fromisoformat(start) + timedelta(days=offset)).isoformat()
        schedule = read(f"score/{day}")
        games = schedule.get("games")
        if schedule.get("currentDate") != day or not isinstance(games, list):
            raise RuntimeError(f"Нет расписания за {day}")
        for game in games:
            game_type = _count(game, "gameType")
            edition = str(_count(game, "season"))
            if len(edition) != 8 or game_type <= 0:
                raise RuntimeError("Не определены сезон или тип матча")
            if game_type != scope.profile.game_type or edition != scope.edition:
                continue
            if game["gameScheduleState"] in ("PPD", "CNCL"):
                continue
            gid = _count(game, "id")
            if (not gid or gid in seen or game["gameDate"] != day or game["gameState"] not in nhl.FINAL_STATES
                    or game["gameScheduleState"] != "OK"):
                raise RuntimeError(f"Матч за {day} не завершён или учтён повторно")
            seen.add(gid)
            box = read(f"gamecenter/{gid}/boxscore")
            if (box.get("gameState") not in nhl.FINAL_STATES or
                    any(box.get(k) != game[k] for k in ("id", "gameDate", "season", "gameType"))):
                raise RuntimeError("Протокол не совпал с календарём")
            for side in ("homeTeam", "awayTeam"):
                if box[side]["id"] != game[side]["id"] or _count(box[side], "score") != _count(game[side], "score"):
                    raise RuntimeError("В протоколе другая команда или счёт")
            _accumulate(box, totals)
    return {kind: [{"playerId": pid, **row} for pid, row in table.items()]
            for kind, table in totals.items()}, sources
