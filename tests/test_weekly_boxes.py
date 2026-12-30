"""Read-only weekly fallback on a rejected NHL summary request."""
import unittest
from urllib.error import HTTPError

from news import weekly


class BoxWeekTests(unittest.TestCase):
    def setUp(self):
        self.game = {"id": 42, "season": 20262027, "gameType": 2, "gameDate": "2026-12-14",
                     "gameState": "OFF", "gameScheduleState": "OK",
                     "homeTeam": {"id": 3, "score": 6}, "awayTeam": {"id": 4, "score": 5}}
        self.box = {**self.game, "gameOutcome": {"lastPeriodType": "SO"}, "playerByGameStats": {}}
        for i, side in enumerate(("homeTeam", "awayTeam")):
            player = {"playerId": 10 + i, "toi": "10:00", "goals": 1, "assists": 2, "points": 3, "plusMinus": -1}
            self.box["playerByGameStats"][side] = {
                "forwards": [player], "defense": [dict(player, playerId=20 + i)],
                "goalies": [{"playerId": 30 + i, "toi": "60:00", "shotsAgainst": 31, "saves": 27,
                             "goalsAgainst": 4 + i, "decision": "O" if i else "W"},
                            {"playerId": 40 + i, "toi": "00:00"}]}
        self.urls = []
        self.players = {str(i): {"ru": "Игрок", "surname": "Игрок"} for i in (10, 31, 41)}

    def fetch(self, url):
        self.urls.append(url)
        if "/summary?" in url:
            raise RuntimeError("unsupported report") from HTTPError(url, 400, "Bad Request", {}, None)
        if "/score/" in url:
            day = url.rsplit("/", 1)[1]
            return {"currentDate": day, "games": [self.game] if day == self.game["gameDate"] else []}
        self.assertTrue(url.endswith("/gamecenter/42/boxscore"))
        return self.box

    def test_missing_win_or_invalid_game_type_blocks_the_week(self):
        self.box["playerByGameStats"]["homeTeam"]["goalies"][0]["decision"] = None
        with self.assertRaises(RuntimeError):
            weekly.collect("2026-12-21", self.players, self.fetch)
        self.game["gameType"] = "2"
        with self.assertRaisesRegex(RuntimeError, "gameType"):
            weekly.collect("2026-12-21", self.players, self.fetch)

    def test_complete_week_and_shootout_decider(self):
        data = weekly.collect("2026-12-21", self.players, self.fetch)
        self.assertEqual(len(data["sources"]), 8)
        self.assertEqual(len(self.urls), 9)
        self.assertEqual(data["skaters"][0]["points"], 3)
        self.assertEqual(data["skaters"][0]["plusMinus"], -1)
        self.assertEqual(data["goalies"], [{"pid": 31, "gamesPlayed": 1, "saves": 27, "shotsAgainst": 31,
                                            "wins": 0, "shutouts": 0}])

    def test_reject_incomplete_or_contradictory_game(self):
        for key, value in (("id", 43), ("gameState", "LIVE"), ("gameDate", "2026-12-13"),
                           ("gameOutcome", {"lastPeriodType": "REG"})):
            with self.subTest(field=key), self.assertRaises(RuntimeError):
                weekly.collect("2026-12-21", self.players,
                               lambda url: {**self.box, key: value} if "/gamecenter/" in url else self.fetch(url))

    def test_failed_calendar_and_non_400_must_not_generate_partial_post(self):
        def missing_sunday(url):
            if url.endswith("/score/2026-12-20"):
                return {}
            return self.fetch(url)

        def limited(url):
            raise RuntimeError("rate limited") from HTTPError(url, 429, "slow down", {}, None)

        with self.assertRaises(RuntimeError):
            weekly.collect("2026-12-21", self.players, missing_sunday)
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            weekly.collect("2026-12-21", self.players, limited)
