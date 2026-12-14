import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/release_web_start.sh"


def _release(tmp_path: Path, runtimes: tuple[str, ...] = ("app-page", "app-route")) -> Path:
    """Lay out a release whose web deps and build are symlinked shared artifacts."""
    artifacts = tmp_path / "releases/.artifacts"
    next_pkg = artifacts / "web-deps/key/next"
    compiled = next_pkg / "dist/compiled/next-server"
    compiled.mkdir(parents=True)
    for runtime in runtimes:
        (compiled / f"{runtime}.runtime.prod.js").write_text("")
    (next_pkg / "dist/bin").mkdir()
    (next_pkg / "dist/bin/next").write_text(
        "const args = process.argv.slice(2);\n"
        "console.log(JSON.stringify({nodePath: process.env.NODE_PATH, args}));\n"
    )
    (artifacts / "web-build/key/server").mkdir(parents=True)
    web = tmp_path / "releases" / ("a" * 40) / "web"
    web.mkdir(parents=True)
    (web / "node_modules").symlink_to(artifacts / "web-deps/key")
    (web / ".next").symlink_to(artifacts / "web-build/key")
    return web


def _start(web: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"NODE_PATH": "/deleted/release/web/node_modules"}
    return subprocess.run(
        [str(SCRIPT), str(web), "--hostname", "127.0.0.1"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_web_start_resolves_next_from_its_own_release(tmp_path: Path) -> None:
    web = _release(tmp_path)

    result = _start(web)

    assert result.returncode == 0, result.stderr
    assert f'"nodePath":"{web.resolve()}/node_modules"' in result.stdout
    assert '"args":["start","--hostname","127.0.0.1"]' in result.stdout


def test_web_start_refuses_a_build_that_cannot_load_the_next_runtime(tmp_path: Path) -> None:
    web = _release(tmp_path, runtimes=("app-page",))

    result = _start(web)

    assert result.returncode == 1
    assert "Cannot start web" in result.stderr
    assert result.stdout == ""
