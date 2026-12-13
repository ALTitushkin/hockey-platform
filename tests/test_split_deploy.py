
"""Exercise the VPS script with real Git history and a deterministic Docker double."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BOT = "ghcr.io/altitushkin/hockey-bot"
NEWS = "ghcr.io/altitushkin/hockey-news"
ROOT = Path(__file__).resolve().parents[1]
BASH = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")
SERVICE_REPO = {"bot": BOT, "news": NEWS, "shadow": NEWS}
MARKERS = {
    "hockey-bot": "Бот запущен",
    "hockey-news": "новостник: сбор после",
    "hockey-shadow": "shadow: started",
}


def fake_docker(args):
    """Model the Docker operations the real deploy script is allowed to perform."""
    path = Path(os.environ["SIM_STATE"])
    state = json.loads(path.read_text())
    tags, images, containers = (state[k] for k in ("tags", "images", "containers"))

    def lookup(ref):
        return tags.get(ref, ref if ref in images else None)

    state["trace"].append(args)
    try:
        match args:
            case ["login", "ghcr.io", "-u", _, "--password-stdin"]:
                assert sys.stdin.read().strip() == "synthetic"
                return 0
            case ["pull", "-q", ref]:
                if ref not in state["registry"]:
                    return 1
                tags[ref] = state["registry"][ref]
            case ["image", "inspect", "-f", fmt, ref]:
                image = lookup(ref)
                if image is None:
                    return 1
                print(image if fmt == "{{.Id}}" else images[image]["revision"])
            case ["image", "rm", ref]:
                tags.pop(ref, None)
            case ["tag", source, target]:
                if images[lookup(source)].get("tag_error"):
                    return 42
                tags[target] = lookup(source)
                assert tags[target]
            case ["compose", *options, "up", "-d", "--no-deps", "--no-build",
                  "--pull", "never", "--force-recreate", service]:
                assert options == {"bot": [], "news": ["--profile", "news"],
                                   "shadow": ["--profile", "source-shadow"]}[service]
                image = lookup(os.environ["BOT_IMAGE" if service == "bot" else "NEWS_IMAGE"])
                assert image
                if images[image].get("compose_error"):
                    return 43
                if os.environ.get("SIM_HOLD") and image == os.environ["SIM_HOLD"]:
                    signal = path.with_suffix(".inside")
                    signal.touch()
                    deadline = time.monotonic() + 10
                    while not path.with_suffix(".continue").exists() and time.monotonic() < deadline:
                        time.sleep(0.03)
                state["serial"] += 1
                containers["hockey-" + service] = {
                    "id": f"container-{state['serial']}", "image": image,
                    "start": f"start-{state['serial']}",
                    "status": images[image].get("status", "running:0:false"),
                    "restarts": images[image].get("restarts", 0), "log_checks": 0,
                }
                if stopped := images[image].get("stop_container"):
                    containers[stopped]["status"] = "exited:1:false"
            case ["compose", "--profile", "source-shadow", "stop", "shadow"]:
                containers["hockey-shadow"]["status"] = "exited:0:false"
            case ["stop", name]:
                containers[name]["status"] = "exited:0:false"
            case ["inspect", "-f", fmt, name]:
                if name not in containers:
                    return 1
                c = containers[name]
                if fmt == "{{.State.Running}}":
                    print(str(c["status"].startswith("running")).lower())
                elif fmt.startswith("{{if"):
                    assert name == "hockey-bot"
                    if c["status"] == "running:0:false" and not c["restarts"]:
                        print(c["image"])
                else:
                    print(c["id"], c["image"], c["status"], c["restarts"], c["start"])
            case ["logs", "--since", start, container_id]:
                name, c = next((name, c) for name, c in containers.items() if c["id"] == container_id)
                assert start == c["start"]
                c["log_checks"] += 1
                image = images[c["image"]]
                slow_log_seconds = image.get("slow_log_seconds_for", {}).get(name, 0)
                if slow_log_seconds:
                    path.write_text(json.dumps(state), encoding="utf-8")
                    time.sleep(slow_log_seconds)
                marker_after = image.get("marker_after_checks_for", {}).get(name, 1)
                delayed = c["log_checks"] < marker_after
                omitted = image.get("omit_marker") or image.get("omit_marker_for") == name
                if not omitted and not delayed:
                    print(MARKERS[name])
                stop_on_final_logs = image.get("stop_container_on_final_logs")
                repo = SERVICE_REPO[name.removeprefix("hockey-")]
                if stop_on_final_logs and tags.get(f"{repo}:latest") == c["image"]:
                    containers[stop_on_final_logs]["status"] = "exited:1:false"
            case ["run", "--rm", "--network", "none", "--memory", "128m", "--memory-swap", "128m",
                  "--read-only", image, "python", "-c", _]:
                return 3 if images[image].get("legacy") else 0
            case _:
                raise AssertionError(f"Unexpected Docker call: {args}")
        return 0
    finally:
        path.write_text(json.dumps(state), encoding="utf-8")


class Routing(unittest.TestCase):
    def test_consumers_and_check_only_paths(self):
        from deploy.route import route

        cases = {
            "bot/search.py": (True, True, False), "Dockerfile": (True, True, False),
            "data/terms.json": (True, True, False), "news/Dockerfile": (True, False, True),
            "news/prompts/lead.md": (True, False, True), "news/data/teams.json": (True, False, True),
            ".dockerignore": (True, True, True), "docker-compose.yml": (True, True, True),
            "deploy/ci-ssh.sh": (True, True, True), "deploy/deploy.sh": (True, True, True),
            "deploy/build-image.sh": (True, True, True),
            ".github/workflows/deploy.yml": (True, True, True), "deploy/watchdog.sh": (True, False, False),
            "tests/test_qa.py": (True, False, False), "news/test_news.py": (True, False, False),
            "news/fixtures/night.json": (True, False, False), "bot/test_search.py": (True, False, False),
            "tools/validate_data.py": (True, False, False), "docs/index.html": (False, False, False),
            "docs/data/terms.json": (False, False, False), "deploy/README.md": (False, False, False),
            "project/handoff/current.md": (False, False, False),
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(route([path]), expected)
        self.assertEqual(route(["news/run.py", "bot/bot.py"]), (True, True, True))

    def test_manual_accepts_exactly_one_previous_or_sha(self):
        from deploy.route import manual

        self.assertEqual(manual("previous", ""), (True, True, False))
        self.assertEqual(manual("", "previous"), (True, False, True))
        self.assertEqual(manual("", "a" * 40), (True, False, True))
        for inputs in [("", ""), ("previous", "previous"), ("latest", ""), ("", "a;echo x")]:
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                manual(*inputs)


class DeploySimulation(unittest.TestCase):
    def setUp(self):
        if not BASH or not Path(BASH).is_file():
            self.skipTest("Bash required")
        base = ROOT / "news" / "out"
        base.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        self.vps = self.root / "vps"
        self.state = self.root / "state.json"
        self.git(self.origin, "init", "-q", "-b", "main")
        self.base = self.commit("compose", "initial")
        self.git(self.root, "clone", "-q", str(self.origin), str(self.vps))
        (self.vps / "news").mkdir()
        (self.vps / "news" / ".env").touch()
        (self.vps / "news-shadow-runtime").mkdir()
        (self.vps / "news-shadow-runtime" / "enabled").touch()
        binaries = self.root / "bin"
        binaries.mkdir()
        docker = binaries / "docker"
        docker.write_text('#!/usr/bin/env bash\nexec "$SIM_PYTHON" "$SIM_TEST" "$@"\n', newline="\n")
        docker.chmod(0o755)
        timeout = binaries / "timeout"
        timeout.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ \"$1\" == --version ]]; then\n"
            "  printf 'timeout (GNU coreutils) test\\n'\n"
            "  if [[ \"${SIM_TIMEOUT_VERSION_NOISY:-false}\" == true ]]; then\n"
            "    dd if=/dev/zero bs=1M count=1 2>/dev/null | tr '\\0' x\n"
            "    exit $?\n"
            "  fi\n"
            "  exit 0\n"
            "fi\n"
            "exec \"$REAL_TIMEOUT_BIN\" \"$@\"\n",
            newline="\n",
        )
        timeout.chmod(0o755)
        self.env = {
            **os.environ,
            "SIM_STATE": self.state.as_posix(), "SIM_TEST": Path(__file__).as_posix(),
            "SIM_PYTHON": Path(sys.executable).as_posix(), "SIM_BIN": binaries.as_posix(),
            "SIM_SCRIPT": (ROOT / "deploy" / "deploy.sh").as_posix(),
            "HOCKEY_DEPLOY_ROOT": self.vps.as_posix(),
            "GHCR_USER": "synthetic", "GHCR_TOKEN": "synthetic",
        }
        self.write_state({
            "serial": 0, "trace": [], "registry": {},
            "tags": {"hockey-bot:latest": "old-bot", f"{NEWS}:latest": "old-news",
                     f"{NEWS}:previous": "older-news"},
            "images": {name: {"revision": self.base} for name in ("old-bot", "old-news", "older-news")},
            "containers": {
                f"hockey-{service}": {"id": f"before-{service}", "start": f"before-{service}",
                                      "image": image, "status": "running:0:false", "restarts": 0}
                for service, image in (("bot", "old-bot"), ("news", "old-news"), ("shadow", "old-news"))
            },
        })

    @staticmethod
    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), *args], text=True, stderr=subprocess.PIPE).strip()

    def commit(self, path, text):
        target = self.origin / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        self.git(self.origin, "add", "--", path)
        self.git(self.origin, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", text)
        return self.git(self.origin, "rev-parse", "HEAD")

    def read_state(self):
        return json.loads(self.state.read_text())

    def write_state(self, state):
        self.state.write_text(json.dumps(state), encoding="utf-8")

    def publish(self, service, sha, label, **health):
        repo = SERVICE_REPO[service]
        digest = hashlib.sha256(label.encode()).hexdigest()
        ref = f"{repo}@sha256:{digest}"
        state = self.read_state()
        state["images"][label] = {"revision": sha, **health}
        state["registry"].update({ref: label, f"{repo}:{sha}": label})
        self.write_state(state)
        return ref

    def start_deploy(self, sha, *, bot="", news="", mode="forward", hold="", wait_signal=""):
        env = {
            **self.env, "DEPLOY_SHA": sha, "DEPLOY_MODE": mode, "SIM_HOLD": hold,
            "SELECT_BOT": str(bool(bot)).lower(), "SELECT_NEWS": str(bool(news)).lower(),
            "BOT_TAG": bot, "NEWS_TAG": news, "SIM_WAIT_SIGNAL": wait_signal,
        }
        bootstrap = '''
            REAL_TIMEOUT_BIN=$(command -v timeout) || exit 99
            export REAL_TIMEOUT_BIN
            if command -v cygpath >/dev/null; then
                SIM_BIN=$(cygpath -u "$SIM_BIN")
            fi
            export PATH="$SIM_BIN:$PATH"
            [[ $(command -v docker) == "$SIM_BIN/docker" ]] || exit 98
            flock() {
                if [[ -n "$SIM_WAIT_SIGNAL" ]]; then : > "$SIM_WAIT_SIGNAL"; fi
                if command -v flock >/dev/null 2>&1 && type -P flock >/dev/null 2>&1; then
                    command flock "$@"
                    return
                fi
                # Git Bash only: model the lifetime of the inherited lock FD.
                local deadline=$((SECONDS + 20))
                while ! mkdir .git/simulation.lock 2>/dev/null; do
                    (( SECONDS < deadline )) || return 1
                    command sleep 0.05
                done
                trap 'cleanup; rmdir .git/simulation.lock' EXIT
            }
            sleep() { if [[ "$1" == 1 ]]; then ((SECONDS += 1)); fi; }
            source "$SIM_SCRIPT"
        '''
        return subprocess.Popen([BASH, "-c", bootstrap], env=env, cwd=self.vps,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def finish(self, process, expected=0):
        with process:
            try:
                stdout, _ = process.communicate(timeout=40)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
        output = stdout.decode("utf-8", errors="replace")
        if process.returncode != expected:
            trace = self.read_state()["trace"][-8:]
            self.fail(f"Exit {process.returncode}, expected {expected}\n{output}"
                      f"\nLast Docker calls: {trace}")
        return output

    def deploy(self, sha, expected=0, **kwargs):
        return self.finish(self.start_deploy(sha, **kwargs), expected)

    def assert_image(self, service, image):
        self.assertEqual(self.read_state()["containers"]["hockey-" + service]["image"], image)

    def snapshot(self, service):
        c = self.read_state()["containers"]["hockey-" + service]
        return c["id"], c["start"]

    def test_dictionary_then_news_and_independent_previous_rollbacks(self):
        one = self.commit("bot/bot.py", "dictionary")
        two = self.commit("news/run.py", "news")
        bot, news = self.publish("bot", one, "bot-1"), self.publish("news", two, "news-2")
        before_news, before_shadow = self.snapshot("news"), self.snapshot("shadow")
        self.assertNotIn("RELEASE_APPLIED", self.deploy(one, bot="previous", mode="manual", expected=1))
        self.assertEqual(self.git(self.vps, "rev-parse", "HEAD"), self.base)
        self.assertIn("RELEASE_APPLIED", self.deploy(one, bot=bot))
        self.assertEqual((self.snapshot("news"), self.snapshot("shadow")), (before_news, before_shadow))
        before_bot = self.snapshot("bot")
        self.assertIn("RELEASE_APPLIED", self.deploy(two, news=news))
        self.assertEqual(self.snapshot("bot"), before_bot)
        self.assert_image("news", "news-2")
        self.assert_image("shadow", "news-2")

        before_news, before_shadow = self.snapshot("news"), self.snapshot("shadow")
        trace_index = len(self.read_state()["trace"])
        self.assertNotIn("RELEASE_APPLIED", self.deploy(two, bot="previous", mode="manual"))
        self.assert_image("bot", "old-bot")
        self.assertEqual((self.snapshot("news"), self.snapshot("shadow")), (before_news, before_shadow))
        before_bot = self.snapshot("bot")
        self.deploy(two, news="previous", mode="manual")
        self.assert_image("news", "old-news")
        self.assert_image("shadow", "old-news")
        self.assertEqual(self.snapshot("bot"), before_bot)
        rollback_calls = self.read_state()["trace"][trace_index:]
        self.assertFalse(any(args[0] in {"login", "pull", "build"} for args in rollback_calls))

    def test_news_then_dictionary(self):
        first = self.commit("news/run.py", "news")
        second = self.commit("bot/bot.py", "dictionary")
        before_bot = self.snapshot("bot")
        self.deploy(first, news=self.publish("news", first, "news-1"))
        self.assertEqual(self.snapshot("bot"), before_bot)
        before_news = self.snapshot("news")
        self.deploy(second, bot=self.publish("bot", second, "bot-2"))
        self.assertEqual(self.snapshot("news"), before_news)
        self.assert_image("bot", "bot-2")

    def test_newer_news_locks_checkout_then_older_mixed_run_applies_only_bot(self):
        first = self.commit("compose", "shared")
        second = self.commit("news/run.py", "newer news")
        old_bot = self.publish("bot", first, "bot-1")
        old_news = self.publish("news", first, "news-1")
        new_news = self.publish("news", second, "news-2")
        newer = self.start_deploy(second, news=new_news, hold="news-2")
        older = None
        try:
            deadline = time.monotonic() + 15
            inside = self.state.with_suffix(".inside")
            while not inside.exists() and newer.poll() is None and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertTrue(inside.exists(), "newer release never entered Docker")
            waiting = self.state.with_suffix(".waiting")
            older = self.start_deploy(first, bot=old_bot, news=old_news, wait_signal=waiting.as_posix())
            deadline = time.monotonic() + 5
            while not waiting.exists() and older.poll() is None and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertTrue(waiting.exists(), "older release did not reach flock")
            self.assertIsNone(older.poll(), "older release did not wait for the VPS lock")
        finally:
            self.state.with_suffix(".continue").touch()
            try:
                new_output = self.finish(newer)
            finally:
                if older is not None:
                    output = self.finish(older)
        self.assertIn("RELEASE_APPLIED", new_output)
        self.assertIn("SKIP: news already deployed from newer revision", output)
        self.assertNotIn("RELEASE_APPLIED", output)
        self.assert_image("bot", "bot-1")
        self.assert_image("news", "news-2")
        self.assert_image("shadow", "news-2")
        self.assertEqual(self.git(self.vps, "rev-parse", "HEAD"), second)

    def test_failed_or_wrong_image_keeps_neighbor_and_rollback_points(self):
        first = self.commit("bot/bot.py", "good")
        second = self.commit("bot/bot.py", "bad")
        good = self.publish("bot", first, "bot-good")
        bad = self.publish("bot", second, "bot-bad", status="exited:1:false")
        before_news = self.snapshot("news")
        self.deploy(first, bot=good)
        before = self.snapshot("bot")
        invalid = self.deploy(second, bot=good, expected=1)
        self.assertIn("stage=prepare tag_exit=not-run", invalid)
        self.assertNotIn("RELEASE_APPLIED", invalid)
        self.assertEqual(self.snapshot("bot"), before)
        for error, diagnostic in (
            ("tag_error", "stage=prepare tag_exit=42"),
            ("compose_error", "stage=compose tag_exit=0 candidate_id=bot-bad"),
            ("omit_marker", "stage=startup tag_exit=0 candidate_id=bot-bad "
             "container=hockey-bot container_image=bot-bad state_exit_oom=exited:1:false "
             "restarts=0 startup_marker=missing"),
        ):
            with self.subTest(error=error):
                state = self.read_state()
                state["images"]["bot-bad"][error] = True
                self.write_state(state)
                output = self.deploy(second, bot=bad, expected=1)
                self.assertIn(diagnostic, output)
                self.assertNotIn("RELEASE_APPLIED", output)
                if error != "tag_error":
                    self.assertLess(output.index(diagnostic), output.index("Restoring last working"))
                self.assert_image("bot", "bot-good")
                state = self.read_state()
                del state["images"]["bot-bad"][error]
                self.write_state(state)
        self.assert_image("bot", "bot-good")
        self.assertEqual(self.snapshot("news"), before_news)
        self.assertEqual(self.read_state()["tags"][f"{BOT}:previous"], "old-bot")
        self.assertEqual(self.git(self.vps, "rev-parse", "refs/hockey-deploy/bot"), first)

    def test_shadow_startup_waits_for_late_marker(self):
        rev = self.commit("news/run.py", "news")
        image = self.publish("news", rev, "news-late-shadow-marker",
                              marker_after_checks_for={"hockey-shadow": 3})

        output = self.deploy(rev, news=image)

        self.assertIn("RELEASE_APPLIED", output)
        self.assert_image("news", "news-late-shadow-marker")
        self.assert_image("shadow", "news-late-shadow-marker")
        shadow_id = self.read_state()["containers"]["hockey-shadow"]["id"]
        shadow_logs = [call for call in self.read_state()["trace"]
                       if call[:2] == ["logs", "--since"] and call[-1] == shadow_id]
        self.assertEqual(len(shadow_logs), 4)  # three startup probes and one final health check

    def test_timeout_preflight_handles_noisy_test_shim_with_pipefail(self):
        rev = self.commit("news/run.py", "news")
        image = self.publish("news", rev, "news-noisy-timeout-version")
        self.env["SIM_TIMEOUT_VERSION_NOISY"] = "true"
        legacy_probe = subprocess.run(
            [BASH, "-c", '''
                if command -v cygpath >/dev/null; then SIM_BIN=$(cygpath -u "$SIM_BIN"); fi
                export PATH="$SIM_BIN:$PATH"
                set -o pipefail
                timeout --version 2>/dev/null | grep -q 'GNU coreutils'
            '''], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.assertNotEqual(legacy_probe.returncode, 0)

        output = self.deploy(rev, news=image)

        self.assertIn("RELEASE_APPLIED", output)
        self.assert_image("news", "news-noisy-timeout-version")
        self.assert_image("shadow", "news-noisy-timeout-version")

    def test_shadow_startup_timeout_reports_failure_and_rolls_back(self):
        rev = self.commit("news/run.py", "news")
        image = self.publish("news", rev, "news-shadow-marker-timeout", omit_marker_for="hockey-shadow")

        output = self.deploy(rev, news=image, expected=1)

        self.assertIn("stage=startup", output)
        self.assertIn("container=hockey-shadow", output)
        self.assertIn("startup_marker=missing", output)
        self.assertNotIn("RELEASE_APPLIED", output)
        self.assertIn("Restoring last working news image", output)
        self.assert_image("news", "old-news")
        self.assert_image("shadow", "old-news")

    def test_shadow_slow_logs_do_not_block_diagnostics_or_rollback(self):
        rev = self.commit("news/run.py", "news")
        image = self.publish("news", rev, "news-shadow-slow-logs",
                             omit_marker_for="hockey-shadow",
                             slow_log_seconds_for={"hockey-shadow": 30})

        output = self.deploy(rev, news=image, expected=1)

        self.assertIn("container=hockey-shadow", output)
        self.assertIn("startup_marker=unavailable", output)
        self.assertNotIn("RELEASE_APPLIED", output)
        self.assertIn("Restoring last working news image", output)
        self.assert_image("news", "old-news")
        self.assert_image("shadow", "old-news")

    def test_manual_news_with_shadow_disabled_and_legacy_rollback(self):
        rev = self.commit("news/run.py", "news")
        self.publish("news", rev, "news-current")
        enabled = self.vps / "news-shadow-runtime" / "enabled"
        enabled.unlink()
        before_shadow = self.snapshot("shadow")
        self.deploy(rev, news=rev, mode="manual")
        self.assertEqual(self.snapshot("shadow"), before_shadow)
        enabled.touch()
        state = self.read_state()
        state["images"]["old-news"]["legacy"] = True
        self.write_state(state)
        self.deploy(rev, news="previous", mode="manual")
        self.assert_image("news", "old-news")
        self.assertEqual(self.read_state()["containers"]["hockey-shadow"]["status"], "exited:0:false")

    def test_checkout_guards_run_before_docker(self):
        main = self.commit("compose", "updated compose")
        self.git(self.origin, "switch", "-qc", "feature")
        feature = self.commit("compose", "feature-only compose")
        self.publish("bot", main, "bot-main")
        self.assertNotIn("RELEASE_APPLIED", self.deploy(feature, bot=main, mode="manual", expected=1))
        (self.vps / "compose").write_text("local edits")
        self.assertNotIn("RELEASE_APPLIED", self.deploy(main, bot=main, mode="manual", expected=1))
        self.assertEqual(self.read_state()["trace"], [])
        self.assertEqual(self.git(self.vps, "rev-parse", "HEAD"), self.base)

    def test_partial_release_has_no_tag_signal_and_retry_does_not_restart_dictionary(self):
        rev = self.commit("compose", "shared")
        bot = self.publish("bot", rev, "bot-1")
        news = self.publish("news", rev, "news-1", restarts=1)
        self.assertNotIn("RELEASE_APPLIED", self.deploy(rev, bot=bot, news=news, expected=1))
        self.assert_image("news", "old-news")
        before_bot = self.snapshot("bot")
        state = self.read_state()
        del state["images"]["news-1"]["restarts"]
        self.write_state(state)
        self.assertIn("RELEASE_APPLIED", self.deploy(rev, bot=bot, news=news))
        self.assertEqual(self.snapshot("bot"), before_bot)
        self.assert_image("bot", "bot-1")
        self.assert_image("news", "news-1")

    def test_retry_restores_target_dictionary_image_after_manual_rollback(self):
        rev = self.commit("compose", "shared")
        bot = self.publish("bot", rev, "bot-1")
        news = self.publish("news", rev, "news-1", status="exited:1:false")
        self.assertNotIn("RELEASE_APPLIED", self.deploy(rev, bot=bot, news=news, expected=1))
        self.assert_image("bot", "bot-1")
        before_news = self.snapshot("news")
        self.assertNotIn("RELEASE_APPLIED", self.deploy(rev, bot="previous", mode="manual"))
        self.assert_image("bot", "old-bot")
        self.assertEqual(self.snapshot("news"), before_news)
        self.assertEqual(self.git(self.vps, "rev-parse", "refs/hockey-deploy/bot"), rev)

        state = self.read_state()
        del state["images"]["news-1"]["status"]
        self.write_state(state)
        self.assertIn("RELEASE_APPLIED", self.deploy(rev, bot=bot, news=news))
        self.assert_image("bot", "bot-1")
        self.assert_image("news", "news-1")

    def test_release_signal_requires_dictionary_still_healthy_after_news_start(self):
        rev = self.commit("compose", "shared")
        bot = self.publish("bot", rev, "bot-1")
        news = self.publish("news", rev, "news-1", stop_container="hockey-bot")
        self.assertNotIn("RELEASE_APPLIED", self.deploy(rev, bot=bot, news=news, expected=1))
        self.assert_image("news", "news-1")

    def test_release_signal_requires_fresh_state_after_all_log_reads(self):
        rev = self.commit("compose", "shared")
        bot = self.publish("bot", rev, "bot-1")
        news = self.publish("news", rev, "news-1", stop_container_on_final_logs="hockey-bot")
        output = self.deploy(rev, bot=bot, news=news, expected=1)
        self.assertIn("OK: bot image bot-1", output)
        self.assertIn("OK: news image news-1", output)
        self.assertNotIn("RELEASE_APPLIED", output)
        self.assertEqual(self.read_state()["containers"]["hockey-bot"]["status"], "exited:1:false")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(fake_docker(sys.argv[1:]))
