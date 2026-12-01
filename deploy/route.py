"""Classify the full push diff, or validate an explicit manual image operation."""

import argparse
import re
import subprocess
from pathlib import PurePosixPath

SHARED = {
    ".dockerignore", "docker-compose.yml", "deploy/build-image.sh", "deploy/ci-ssh.sh",
    "deploy/deploy.sh", "deploy/route.py", ".github/workflows/deploy.yml",
}


def route(paths: list[str]) -> tuple[bool, bool, bool]:
    check = bot = news = False
    for path in paths:
        file = PurePosixPath(path)
        area = file.parts[0]
        if path in SHARED:
            check = bot = news = True
        elif path == "Dockerfile":
            check = bot = True
        elif area in {"bot", "news", "data", "tests", "tools", "deploy"} or path == "ruff.toml":
            if file.suffix == ".md" and not path.startswith("news/prompts/"):
                continue
            check = True
            if file.name.startswith("test_") or path.startswith("news/fixtures/"):
                continue
            bot |= area in {"bot", "data"}
            news |= area == "news"
    return check, bot, news


def manual(bot: str, news: str) -> tuple[bool, bool, bool]:
    if bool(bot) == bool(news):
        raise ValueError("Fill exactly one of bot_image and news_image")
    if not re.fullmatch(r"previous|[0-9a-f]{40}", bot or news):
        raise ValueError("Image must be previous or a full commit SHA (40 lowercase hex digits)")
    return True, bool(bot), bool(news)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=argparse.FileType("a", encoding="utf-8"))
    mode = parser.add_subparsers(dest="mode", required=True)
    diff = mode.add_parser("diff")
    diff.add_argument("before")
    diff.add_argument("after")
    explicit = mode.add_parser("manual")
    explicit.add_argument("bot")
    explicit.add_argument("news")
    args = parser.parse_args()
    try:
        if args.mode == "manual":
            check, bot, news = manual(args.bot, args.news)
        else:
            for sha in (args.before, args.after):
                if not re.fullmatch(r"[0-9a-f]{40}", sha):
                    raise ValueError("Expected full Git commit SHAs")
            changes = subprocess.check_output(
                ["git", "diff", "--no-renames", "--name-only", "-z", args.before, args.after, "--"]
            )
            check, bot, news = route([p.decode("utf-8", "surrogateescape") for p in changes.split(b"\0") if p])
    except ValueError as exc:
        parser.error(str(exc))
    for key, value in (("check", check), ("bot", bot), ("news", news)):
        print(f"{key}={str(value).lower()}", file=args.output)


if __name__ == "__main__":
    main()
