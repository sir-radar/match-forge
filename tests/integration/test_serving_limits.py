import os
import subprocess

from tests.integration.test_team_identity_correction import head_database


def test_serving_protocols_query_cancellation_and_durable_job_lifetime() -> None:
    with head_database("football_serving_limits_") as url:
        result = subprocess.run(
            ["go", "test", "./internal/app", "-run", "^TestServingDatabase", "-count=1", "-v"],
            cwd="go/api",
            env={**os.environ, "TEST_DATABASE_URL": url},
            capture_output=True,
            text=True,
            timeout=80,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
