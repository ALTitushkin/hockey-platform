"""Synthetic regression corpus derived from the editorial failure classes, no network/model."""

import copy
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from news import event_registry, fact_packet


class FactPackets(unittest.TestCase):
    def source(self, **changes):
        data = dict(eid="test", kind="return", link="https://www.nhl.com/news/test", headline="Forward expected back",
                    date=datetime(2026, 11, 6, 20, tzinfo=timezone.utc), pids={1}, teams={"TOR"},
                    en={1: "Test Forward"}, text=("Test Forward is expected to rejoin the Toronto Maple Leafs "
                    "on Saturday. Forward on Friday completed his first full practice in a regular jersey."))
        data.update(changes)
        return SimpleNamespace(**data)

    def extract(self, source):
        return fact_packet.extract(source, {"1": {"ru": "Тестовый Игрок"}},
                                   {"TOR": "Торонто"}, {"TOR": ("Toronto", "Maple Leafs")})

    def test_league_signing_uses_action_day_instead_of_publication_day(self):
        story = self.source(kind="signing", headline="Forward signs with Maple Leafs",
                            text="Test Forward signed a seven-year, $31.5 million contract with the "
                                 "Toronto Maple Leafs on Thursday. The deal starts next season.")
        packet = self.extract(story)
        self.assertEqual(packet["claims"][0]["date"], "2026-11-05")
        self.assertEqual(packet["claims"][0]["years"], 7)
        body = fact_packet.render(packet)
        self.assertIn("7 лет", body)
        self.assertIn("5 ноября", body)
        self.assertNotIn("31.5", body)
        self.assertEqual(fact_packet.verify(packet, fact_packet.snapshot(story), body), [])
        self.assertTrue(event_registry.complete(fact_packet.revision(packet)))
        changed = copy.deepcopy(packet)
        changed["claims"][0]["years"] = 2
        self.assertTrue(fact_packet.verify(changed, fact_packet.snapshot(story), fact_packet.render(changed)))

    def test_signing_requires_exact_actor_club_duration_and_recent_weekday(self):
        lead = "Test Forward signed a one-year contract with the Toronto Maple Leafs on Friday."
        def parse(text):
            return self.extract(self.source(kind="signing", headline="Forward signs with Maple Leafs", text=text))

        self.assertEqual(parse(lead)["claims"][0]["years"], 1)
        self.assertIsNotNone(parse(lead.replace(" signed", "\u00a0signed")))
        announcement = "The Toronto Maple Leafs announced today that Test Forward has signed a one-year contract."
        self.assertIsNotNone(parse(announcement))
        for update in ("The NHL rejected the contract.", "That agreement was cancelled.",
                       "The deal was not approved.", "He never signed the contract.",
                       "The contract is not valid.", "The agreement was torn up.", "The deal is invalid."):
            for form in (lead, announcement):
                with self.subTest(form=form, update=update):
                    self.assertIsNone(parse(form + " " + update))
        for old, new in (("Test Forward", "Other Forward"), ("Toronto", "Another"),
                         ("signed", "could sign"), ("Friday", "Monday"), ("one-year", "nine-year"),
                         ("contract", "contract extension"), ("Friday.", "Friday. The deal was rescinded.")):
            with self.subTest(change=new):
                self.assertIsNone(parse(lead.replace(old, new)))

    def test_expected_return_is_not_completed_return_or_contact_practice(self):
        s = self.source()
        p = self.extract(s)
        self.assertIsNotNone(p)
        body = fact_packet.render(p)
        self.assertIn("может вернуться", body)
        self.assertIn("7 ноября", body)
        self.assertIn("6 ноября", body)
        self.assertNotIn("контакт", body)
        self.assertNotIn("большинство", body)
        self.assertEqual(fact_packet.verify(p, fact_packet.snapshot(s), body), [])
        self.assertTrue(event_registry.complete(fact_packet.revision(p)))

    def test_mutated_text_or_source_does_not_get_auto_approval(self):
        s = self.source()
        p = self.extract(s)
        self.assertTrue(fact_packet.verify(p, fact_packet.snapshot(s), "Игрок уже вернулся"))
        source = fact_packet.snapshot(s)
        source["text"] += "new"
        self.assertTrue(fact_packet.verify(p, source, fact_packet.render(p)))

    def test_multiple_actors_clubs_negation_and_unknown_owner_go_to_review(self):
        for changes in ({"pids": {1, 2}}, {"teams": {"TOR", "MIN"}},
                        {"headline": "NHL Status Report"},
                        {"text": "Test Forward is not expected to rejoin the Toronto Maple Leafs on Saturday."},
                        {"text": "Test Forward is expected to rejoin the Minnesota Wild on Saturday."}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.extract(self.source(**changes)))

    def test_conflicting_return_dates_are_not_first_match_wins(self):
        s = self.source()
        s.text += " Test Forward is expected to rejoin the Toronto Maple Leafs on Sunday."
        self.assertIsNone(self.extract(s))

    def test_regular_jersey_alone_does_not_prove_a_return_to_games(self):
        s = self.source(text="Test Forward practiced in a regular jersey on Friday.")
        self.assertIsNone(self.extract(s))

    def test_rendered_fact_evidence_is_mandatory(self):
        s = self.source()
        p = self.extract(s)
        altered = copy.deepcopy(p)
        altered["claims"][0]["evidence"] = ""
        self.assertTrue(fact_packet.verify(altered, fact_packet.snapshot(s), fact_packet.render(altered)))


if __name__ == "__main__":
    unittest.main()
