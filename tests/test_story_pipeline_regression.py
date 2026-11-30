"""Archived NHL lead excerpts exercised through feed parsing, delivery and receipts."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from news import publish, reconcile_stories, stories


class StoryPipelineRegression(TestCase):
    def test_lindholm_long_term_without_numeric_duration(self):
        self.now = datetime(2026, 11, 30, 18, 30, tzinfo=timezone.utc)
        pid = 8477496
        self.players = {str(pid): {"ru": "Элиас Линдхольм", "surname": "Линдхольм"}}
        self.teams = {"BOS": "Бостон"}
        self.items = [self.item("lindholm", "Elias Lindholm out ‘long term’ for Bruins with hand injury",
                                "BOS", pid)]
        self.bodies = {"lindholm": "**BOSTON --** " + self.linked("Elias Lindholm", pid)
                       + " will be out long term for the Boston Bruins, coach Marco Sturm said after practice Monday."
                       "\n\nThe center injured his hand on Sunday."}
        self.advance(self.now)
        self.bodies["lindholm"] += "\n\nThe Bruins recalled a forward."
        self.advance(self.now + timedelta(minutes=15))
        self.send.assert_called_once()
        self.assertIn("выбыл на длительный срок", self.send.call_args.args[1])
        self.assertEqual(self.counts(), {"published": 1})

    def test_duclair_duration_uses_only_headline_player_section(self):
        self.now = datetime(2026, 11, 30, 15, 24, tzinfo=timezone.utc)
        pid = 8477407
        self.players = {str(pid): {"ru": "Энтони Дюклер", "surname": "Дюклер"}}
        self.items = [self.item("duclair", "NHL Status Report: Duclair out 4-6 weeks for Islanders",
                                "NYI", pid)]
        self.bodies = {"duclair": "Welcome to the NHL Status Report.\n\n## **New York Islanders**\n\n"
                       + self.linked("Anthony Duclair", pid)
                       + " was placed on injured reserve by the Islanders on Sunday and is out 4-6 weeks "
                       "because of a lower-body injury, the team announced. "
                       "The forward got tangled up during a puck battle Saturday.\n\n## Minnesota Wild\n\n"
                       + self.linked("Quinn Hughes", 8480800)
                       + " traveled with the Wild and could return during the road trip."}
        self.advance(self.now)
        self.advance(self.now + timedelta(minutes=15))
        self.send.assert_called_once()
        self.assertEqual(self.counts(), {"published": 1})
        draft = json.loads(next(self.out.glob("*_story-*.json")).read_text(encoding="utf-8"))
        claim, = draft["data"]["fact_packet"]["claims"]
        self.assertEqual((claim["subject"], claim["club"], claim["date"]), (pid, "NYI", "2026-11-29"))
        self.assertEqual((claim["duration_min"], claim["duration_max"]), (4, 6))
        self.assertNotIn("Хьюз", self.send.call_args.args[1])

    def test_hughes_trip_return_keeps_uncertainty_and_expires(self):
        self.now = datetime(2026, 11, 29, 18, tzinfo=timezone.utc)
        pid = 8480800
        self.players = {str(pid): {"ru": "Куинн Хьюз", "surname": "Хьюз"}}
        self.teams = {"MIN": "Миннесота"}
        self.items = [self.item("hughes", "NHL Status Report: Hughes expected to return during Wild road trip",
                                "MIN", pid)]
        self.bodies = {"hughes": "## Minnesota Wild\n\n" + self.linked("Quinn Hughes", pid)
                       + " traveled with the Wild and could return from an undisclosed injury during their "
                       "three-game road trip that begins at the Chicago Blackhawks on Sunday (2 p.m. ET; Wild+)."}
        with TemporaryDirectory() as tmp, patch.object(publish, "OUT", Path(tmp)), \
                patch.object(stories, "STATE", Path(tmp) / "state.json"):
            expired = datetime(2026, 11, 30, 5, tzinfo=timezone.utc)
            stories.save_state({"since": self.now.isoformat(), "seen": {}})
            self.advance(expired)
            self.send.assert_not_called()
            report = reconcile_stories.reconcile(Path(tmp), self.now.date(), expired)
            self.assertEqual(report["counts"], {"expired": 1})
        self.advance(self.now)
        self.advance(self.now + timedelta(minutes=15))
        self.send.assert_called_once()
        self.assertIn("может вернуться", self.send.call_args.args[1])
        self.assertEqual(self.counts(), {"published": 1})

    now = datetime(2026, 11, 27, 21, tzinfo=timezone.utc)
    pid = 8475151
    lead = ("Kyle Palmieri will be out for six-to-eight months with a torn ACL and meniscus in his "
            "right knee, the New York Islanders announced on Friday.")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.bind(publish, "OUT", self.out)
        self.bind(stories, "STATE", self.out / "stories_state.json")
        self.clock = self.bind("news.editorial_lifecycle", "utcnow", Mock(return_value=self.now))
        self.queue_clock = self.bind("news.editorial_queue", "datetime", Mock(wraps=datetime))
        self.queue_clock.now.return_value = self.now
        self.bind(stories, "card", self.card)
        self.bind(publish, "channel_key", Mock(return_value="tg:-100123456"))
        self.send = self.bind(publish, "tg_send", Mock(return_value=(True, "message_id 321")))
        self.players = {str(self.pid): {"ru": "Кайл Палмьери", "surname": "Палмьери"}}
        self.teams = {"NYI": "Айлендерс"}
        self.items = [self.item("palmieri", "Palmieri out 6-8 months with injury", "NYI", self.pid)]
        self.bodies = {"palmieri": self.lead}
        self.profile = {"playerId": self.pid, "firstName": {"default": "Kyle"},
                        "lastName": {"default": "Palmieri"}, "currentTeamAbbrev": "NYI"}

    def bind(self, target, name, value):
        mock = patch(target + "." + name, value) if isinstance(target, str) else patch.object(target, name, value)
        mock.start()
        self.addCleanup(mock.stop)
        return value

    def item(self, ident, headline, club, pid):
        tags = [{"slug": "nhl-created"}, {"slug": "teamid-1", "extraData": {"abbreviation": club}},
                {"slug": f"playerid-{pid}"}]
        return {"_entityId": ident, "slug": ident, "headline": headline,
                "contentDate": self.now.isoformat(), "selfUrl": ident, "tags": tags}

    @staticmethod
    def card(*args, **kwargs):
        path = args[-1]
        path.write_bytes(b"stub image")
        return path

    def fetch(self, url):
        if url == stories.FEED:
            return {"items": self.items}
        if url.endswith("/landing"):
            return self.profile
        return {"parts": [{"type": "markdown", "content": self.bodies[url]}]}

    def advance(self, now):
        self.clock.return_value = now
        self.queue_clock.now.return_value = now

        def deliver(day, kind):
            path = publish.draft_path(day, kind)
            draft = json.loads(path.read_text(encoding="utf-8"))
            if not draft["data"]["auto"]:
                return True, "review routed"
            ok, messages = publish.publish(day, ["tg"], kind=kind, automatic=True)
            return ok, "; ".join(messages)

        return stories.process(now, self.fetch, self.players, self.teams, lambda *_: self.players,
                               Mock(side_effect=AssertionError("unexpected model call")), lambda: [],
                               deliver, Mock(), audit_feed=True)

    def counts(self):
        return reconcile_stories.reconcile(self.out, self.now.date(), self.clock.return_value)["counts"]

    def test_palmieri_identifies_player_without_link_and_records_receipt_once(self):
        self.advance(self.now)
        self.advance(self.now + timedelta(minutes=15))
        self.send.assert_called_once()
        self.assertEqual(self.counts(), {"published": 1})
        draft = json.loads(next(self.out.glob("*_story-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(draft["event_receipts"]["tg"]["messages"], [321])
        self.assertEqual(draft["data"]["fact_packet"]["claims"][0]["subject"], self.pid)

    def test_wrong_club_stays_in_review(self):
        self.profile["currentTeamAbbrev"] = "PIT"
        self.advance(self.now)
        self.send.assert_not_called()
        self.assertEqual(self.counts(), {"review": 1})

    def test_uncertain_telegram_result_blocks_retry(self):
        self.send.return_value = False, "timeout"
        self.advance(self.now)
        self.advance(self.now + timedelta(minutes=15))
        self.send.assert_called_once()
        self.assertEqual(self.counts(), {"delivery_unknown": 1})

    @staticmethod
    def linked(name, pid):
        return f'<forge-entity slug="{name.lower().replace(" ", "-")}-{pid}" code="player">{name}</forge-entity>'

    def test_malkin_publication_window(self):
        self.now = datetime(2026, 11, 21, 21, tzinfo=timezone.utc)
        pid = 8471215
        self.players = {str(pid): {"ru": "Евгений Малкин", "surname": "Малкин"}}
        self.teams = {"PIT": "Питтсбург"}
        self.items = [self.item("malkin", "NHL Status Report: Malkin out for Penguins against Predators", "PIT", pid)]
        self.items[0]["summary"] = "Malkin will not play because of injury"
        self.bodies = {"malkin": "## Pittsburgh Penguins\n\n"
                       + self.linked("Evgeni Malkin", pid) + " is day to day because of an upper-body injury. "
                       "The forward will not play against the Nashville Predators on Saturday (6 p.m. ET; SN-PIT), "
                       "and the Penguins announced that his status will be updated Tuesday."}
        self.advance(self.now + timedelta(hours=2))
        self.send.assert_not_called()
        self.assertEqual(self.counts(), {"expired": 1})
        # A distinct pregame run uses the original editorial state.
        with TemporaryDirectory() as tmp:
            self.out = Path(tmp)
            with patch.object(publish, "OUT", self.out), patch.object(stories, "STATE", self.out / "state.json"):
                self.advance(self.now)
                self.send.assert_called_once()
                self.assertEqual(self.counts(), {"published": 1})

    def test_bedard_rumour_then_confirmed_announcement(self):
        self.now = datetime(2026, 11, 22, 1, tzinfo=timezone.utc)
        pid = 8484144
        self.players = {str(pid): {"ru": "Коннор Бедард", "surname": "Бедард"}}
        self.teams = {"CHI": "Чикаго"}
        self.items = [self.item("rumour", "Bedard may need surgery for Blackhawks", "CHI", pid)]
        player = self.linked("Connor Bedard", pid)
        self.bodies = {"rumour": player + " may need surgery on his right shoulder."}
        self.advance(self.now)
        self.send.assert_not_called()
        self.items.append(self.item("confirmed", "Bedard will have surgery for Blackhawks", "CHI", pid))
        self.bodies["confirmed"] = (
            player + " will have surgery on his right shoulder, Chicago Blackhawks general manager Kyle Davidson "
            "told traveling reporters following a 4-3 overtime win at the Calgary Flames on Saturday.")
        self.advance(self.now + timedelta(minutes=15))
        self.advance(self.now + timedelta(minutes=30))
        self.send.assert_called_once()
        self.assertEqual(self.counts(), {"published": 1, "review": 1})

    def test_hedman_away_game_publishes_once_before_start(self):
        self.now = datetime(2026, 11, 28, 20, tzinfo=timezone.utc)
        pid = 8475167
        self.players = {str(pid): {"ru": "Виктор Хедман", "surname": "Хедман"}}
        self.teams = {"TBL": "Тампа-Бэй"}
        self.items = [self.item("hedman", "NHL Status Report: Hedman out for Lightning against Panthers", "TBL", pid)]
        self.items[0]["summary"] = "Hedman will not play because of injury"
        self.bodies = {"hedman": "## Tampa Bay Lightning\n\n" + self.linked("Victor Hedman", pid)
                       + " will not play for the Lightning at the Florida Panthers "
                       "on Saturday (6 p.m. ET; The Spot, SCRIPPS)."}
        with TemporaryDirectory() as tmp, patch.object(publish, "OUT", Path(tmp)), \
                patch.object(stories, "STATE", Path(tmp) / "state.json"):
            self.advance(self.now + timedelta(hours=3))
            self.send.assert_not_called()
            self.assertEqual(reconcile_stories.reconcile(Path(tmp), self.now.date(),
                                                         self.clock.return_value)["counts"], {"expired": 1})
        self.advance(self.now)
        self.advance(self.now + timedelta(minutes=15))
        self.send.assert_called_once()
        self.assertEqual(self.counts(), {"published": 1})

    def test_sasson_three_documents_produce_one_publication(self):
        self.now = datetime(2026, 11, 21, 1, tzinfo=timezone.utc)
        pid = 8484136
        self.players = {str(pid): {"ru": "Макс Сассон", "surname": "Сассон"}}
        self.teams = {"NYR": "Рейнджерс", "VAN": "Ванкувер"}
        lead = (self.linked("Max Sasson", pid) + " was traded to the New York Rangers by the Vancouver Canucks "
                "on Friday for a fourth-round pick in the 2029 NHL Draft.")
        other_leads = {
            "vancouver": "Vancouver acquired a 4th round pick in the 2029 NHL Draft in exchange for Max Sasson.",
            "rangers": "New York Rangers acquired Max Sasson in exchange for a 2029 fourth-round draft pick.",
        }
        self.items = [self.item("league", "Sasson traded to Rangers from Canucks", "NYR", pid)]
        self.bodies = {"league": lead, **other_leads}
        for ident, club in (("vancouver", "VAN"), ("rangers", "NYR")):
            item = self.item(ident, "Club acquires asset in Sasson trade", club, pid)
            item["tags"] = item["tags"][1:]
            self.items.append(item)
        self.advance(self.now + timedelta(hours=2))
        self.advance(self.now + timedelta(hours=3))
        self.send.assert_called_once()
        self.assertEqual(self.counts(), {"published": 1, "review": 2})
