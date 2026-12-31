import json
import os
import subprocess  # nosec B404 # needed to launch a fixed Python probe subprocess in tests
import sys
from pathlib import Path

from django.test import SimpleTestCase

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run_settings_probe(env_overrides: dict, drop: tuple = ()):
    env = os.environ.copy()
    for key in drop:
        env.pop(key, None)
    env.update(env_overrides)
    code = (
        "import json, sys\n"
        "import dotenv\n"
        "dotenv.load_dotenv = lambda *a, **k: False\n"
        f"sys.path.insert(0, {str(BACKEND_DIR)!r})\n"
        "import config.settings as s\n"
        "print(json.dumps({'DEBUG': s.DEBUG, 'CORS_ALLOW_ALL_ORIGINS': s.CORS_ALLOW_ALL_ORIGINS, "
        "'CORS_ALLOWED_ORIGINS': s.CORS_ALLOWED_ORIGINS}))\n"
    )
    return subprocess.run(  # nosec B603 # fixed argv list, shell=False, no untrusted input
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


class SettingsSecurityDefaultsTests(SimpleTestCase):
    def test_missing_django_secret_key_fails_to_start(self):
        result = _run_settings_probe(
            {"DJANGO_DEBUG": "False", "DB_ENGINE": "django.db.backends.sqlite3"},
            drop=("DJANGO_SECRET_KEY",),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", result.stderr)

    def test_placeholder_secret_key_is_rejected(self):
        result = _run_settings_probe(
            {
                "DJANGO_SECRET_KEY": "change-me-in-production",  # nosec B105 # intentionally placeholder value tested for rejection
                "DB_ENGINE": "django.db.backends.sqlite3",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("placeholder", result.stderr)

    def test_debug_defaults_false_and_cors_is_not_wildcard(self):
        result = _run_settings_probe(
            {
                "DJANGO_SECRET_KEY": "test-only-settings-secret-0123456789abcdef",  # nosec B105 # dummy test-only Django secret key
                "DB_ENGINE": "django.db.backends.sqlite3",
                "DJANGO_CORS_ALLOWED_ORIGINS": "http://localhost:8000",
            },
            drop=("DJANGO_DEBUG",),
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertIs(data["DEBUG"], False)
        self.assertIs(data["CORS_ALLOW_ALL_ORIGINS"], False)
        self.assertEqual(data["CORS_ALLOWED_ORIGINS"], ["http://localhost:8000"])

    def test_debug_only_true_for_explicit_truthy_values(self):
        base = {
            "DJANGO_SECRET_KEY": "test-only-settings-secret-0123456789abcdef",  # nosec B105 # dummy test-only Django secret key
            "DB_ENGINE": "django.db.backends.sqlite3",
        }
        for raw, expected in (
            ("False", False),
            ("false", False),
            ("0", False),
            ("maybe", False),
            ("True", True),
            ("true", True),
        ):
            with self.subTest(raw=raw):
                result = _run_settings_probe({**base, "DJANGO_DEBUG": raw})
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                data = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertIs(data["DEBUG"], expected)

    def test_missing_or_default_postgres_password_is_rejected(self):
        base = {
            "DJANGO_SECRET_KEY": "test-only-settings-secret-0123456789abcdef",  # nosec B105 # dummy test-only Django secret key
        }
        missing = _run_settings_probe(
            base, drop=("DB_ENGINE", "POSTGRES_PASSWORD"),
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("POSTGRES_PASSWORD", missing.stderr)

        default = _run_settings_probe(
            {**base, "POSTGRES_PASSWORD": "postgres"},  # nosec B105 # intentionally default value tested for rejection
            drop=("DB_ENGINE",),
        )
        self.assertNotEqual(default.returncode, 0)
        self.assertIn("POSTGRES_PASSWORD", default.stderr)
