import os
import shutil
import subprocess
import venv
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows cmd.exe")
@pytest.mark.parametrize("scope", ["user", "machine"])
def test_setup_finds_winget_aliases_missing_from_inherited_path(tmp_path, scope):
    app = tmp_path / "AI Studio"
    app.mkdir()
    script = Path(__file__).resolve().parents[1] / "Setup-Windows.cmd"
    shutil.copyfile(script, app / script.name)
    # cmd.exe manages ProgramFiles at startup. Override it inside the test shell.
    wrapper = app / "run-setup.cmd"
    wrapper.write_text(
        '@echo off\nset "ProgramFiles=%AI_STUDIO_TEST_PROGRAM_FILES%"\n'
        'call Setup-Windows.cmd\nexit /b %errorlevel%\n',
        encoding="ascii",
    )

    # Use the real virtual environment and batch script with an offline requirements file.
    venv.EnvBuilder(system_site_packages=True).create(app / ".venv")
    (app / "requirements.txt").touch()
    stub = app / "ai_studio"
    stub.mkdir()
    (stub / "__init__.py").touch()
    (stub / "__main__.py").write_text(
        "from shutil import which\n"
        "from pathlib import Path\n"
        "import sys\n"
        "assert sys.argv[1:] == ['doctor']\n"
        "assert Path(which('ffmpeg')).parent == Path(which('ffprobe')).parent\n",
        encoding="utf-8",
    )

    local = tmp_path / "AppData" / "Local"
    programs = tmp_path / "Program Files"
    root = local / "Microsoft" if scope == "user" else programs
    aliases = root / "WinGet" / "Links"
    aliases.mkdir(parents=True)
    (aliases / "ffmpeg.exe").touch()
    (aliases / "ffprobe.exe").touch()
    env = {
        **os.environ,
        "LOCALAPPDATA": str(local),
        "AI_STUDIO_TEST_PROGRAM_FILES": str(programs),
        "PATH": str(Path(os.environ["SystemRoot"]) / "System32"),
        "PIP_NO_INDEX": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    }
    result = subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", wrapper.name],
        cwd=app, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Setup complete" in result.stdout
