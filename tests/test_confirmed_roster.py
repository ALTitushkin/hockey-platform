import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from news import publish, registry


class ConfirmedRosterTests(TestCase):
    def test_borikov_confirmed_name_survives_old_discovery_record(self):
        with TemporaryDirectory() as tmp, patch.object(publish, "OUT", Path(tmp)):
            registry.overlay_path().write_text(json.dumps({"players": {
                "8485594": {"status": "new", "ru": None, "surname": None, "team": "UTA"}}}), encoding="utf-8")
            record = registry.load()["players"]["8485594"]
            self.assertEqual((record["ru"], record["surname"], record["status"], record["team"]),
                             ("Егор Бориков", "Бориков", "confirmed", "UTA"))
