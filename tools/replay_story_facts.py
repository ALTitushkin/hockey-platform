"""Replay archived story drafts offline: python -m tools.replay_story_facts FILE..."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from news import fact_packet, stories


def drafts(path):
    remaining = path.read_text(encoding="utf-8-sig").strip()
    decoder = json.JSONDecoder()
    while remaining:
        draft, end = decoder.raw_decode(remaining)
        yield draft
        remaining = remaining[end:].strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="+", type=Path)
    args = parser.parse_args()
    names_path = Path(fact_packet.__file__).parent / "data" / "names_ru.json"
    names = {pid: {"ru": name} for pid, name in json.loads(
        names_path.read_text(encoding="utf-8-sig")).items()}
    teams = {code: " ".join(filter(None, alias)) for code, alias in stories.TEAM_EN.items()}
    totals = Counter()
    groups = defaultdict(list)
    for path in args.archive:
        for draft in drafts(path):
            source = (draft.get("data") or {}).get("source_snapshot") or {}
            if not source or fact_packet.source_hash(source) != source.get("content_hash"):
                totals["missing_or_invalid_snapshot"] += 1
                continue
            story = fact_packet.restore(source)
            packet = fact_packet.extract(story, names, teams, stories.TEAM_EN)
            if not packet:
                status = "review"
            elif fact_packet.verify(packet, source, fact_packet.render(packet)):
                status = "invalid_packet"
            else:
                status = "verified_packet"
            historical = "published" if draft.get("published") else "unpublished"
            totals[f"{historical}/{status}"] += 1
            data = draft.get("data") or {}
            reasons = (data.get("event_decision") or {}).get("reasons", [])
            groups[(story.link, story.headline)].append((historical, status, reasons))
            print(f"{historical}\t{status}\t{story.headline}")
    print(json.dumps(totals, sort_keys=True))
    outcomes = Counter()
    blockers = Counter()
    for versions in groups.values():
        if any(historical == "published" for historical, _, _ in versions):
            outcomes["historically_published"] += 1
        elif any(status == "verified_packet" for _, status, _ in versions):
            outcomes["unpublished_with_verified_packet"] += 1
        else:
            outcomes["unpublished_without_verified_packet"] += 1
            blockers.update({reason for _, _, reasons in versions for reason in reasons})
    print(json.dumps({"grouped_by_url_and_headline": outcomes, "recorded_blockers": blockers},
                     ensure_ascii=False, sort_keys=True))
    return int(any(key.endswith("/invalid_packet") for key in totals))


if __name__ == "__main__":
    raise SystemExit(main())
