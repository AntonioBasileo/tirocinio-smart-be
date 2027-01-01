"""What goes into the image: a file with secrets must not be able to get in."""

import re
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parent.parent
APPLICATION = ["manage.py", "api", "config", "tirocinio_smart", "scripts"]
APPROVED_BASE = (
    "python:3.14.11-slim-trixie"
    "@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0"
)


def lines(name):
    text = (ROOT / name).read_text().replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip()[:1] not in ("", "#")]


class ImageTests(SimpleTestCase):
    def test_the_context_leaves_out_everything_but_what_is_listed(self):
        rules = lines(".dockerignore")
        self.assertEqual(rules[0], "*")
        allowed = [rule[1:] for rule in rules if rule.startswith("!")]
        self.assertCountEqual(allowed, [*APPLICATION, "requirements.txt"])
        # After the exceptions, so that they hold inside the listed folders too.
        last_exception = max(i for i, rule in enumerate(rules) if rule.startswith("!"))
        for secret in ("**/.env*", "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx"):
            with self.subTest(secret=secret):
                self.assertIn(secret, rules[last_exception:])

    def test_only_the_application_is_copied(self):
        sources = []
        for line in lines("Dockerfile"):
            if re.match(r"(COPY|ADD)\s", line, re.IGNORECASE) and "--from=" not in line:
                sources += line.split()[1:-1]
        self.assertCountEqual(sources, [*APPLICATION, "requirements.txt"])

    def test_approved_base_and_unprivileged_user(self):
        rules = lines("Dockerfile")
        self.assertIn(f"ARG PYTHON_IMAGE={APPROVED_BASE}", rules)
        froms = [rule.split()[1] for rule in rules if rule.startswith("FROM ")]
        self.assertEqual(froms, ["${PYTHON_IMAGE}"] * 2)
        self.assertEqual([r for r in rules if r.startswith("USER ")], ["USER 10001:10001"])

    def test_the_container_starts_the_script(self):
        # Exec form, so that the script is the first process and receives the signals.
        rules = lines("Dockerfile")
        started = [r for r in rules if r.startswith(("CMD", "ENTRYPOINT"))]
        self.assertEqual(started, ['CMD ["sh", "scripts/start.sh"]'])
        self.assertTrue((ROOT / "scripts" / "start.sh").is_file())
