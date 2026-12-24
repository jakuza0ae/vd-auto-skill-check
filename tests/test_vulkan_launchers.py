import os
from pathlib import Path
import struct
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_solver_launcher_never_restarts_sober():
    text = (ROOT / "start-vulkan-solver.sh").read_text()
    assert "flatpak kill" not in text
    assert "flatpak run" not in text
    assert "start-vulkan-sober.sh" in text


@pytest.mark.parametrize('active', [True, False])
def test_solver_launcher_reports_inactive_v3_and_accepts_live_without_pixels(tmp_path, active):
    from test_vulkan_capture_source import write_snapshot

    launcher = tmp_path/'start-vulkan-solver.sh'
    launcher.write_text((ROOT/launcher.name).read_text())
    (tmp_path/'tools').symlink_to(ROOT/'tools', target_is_directory=True)
    python = tmp_path/'.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    (tmp_path/'run-vulkan.py').write_text('print("TEST_SOLVER_STARTED")\n')
    shm = tmp_path/'.var/app/org.vinegarhq.Sober/data/vulkan/vd_layer_shm.dat'
    shm.parent.mkdir(parents=True)
    write_snapshot(shm)
    with shm.open('r+b') as stream:
        stream.seek(12)
        stream.write(struct.pack('=I', 0b0111 if active else 0))
    result = subprocess.run(['bash', str(launcher)], env={**os.environ, 'HOME': str(tmp_path)},
                            capture_output=True, text=True, timeout=7)
    if active:
        assert result.returncode == 0 and 'TEST_SOLVER_STARTED' in result.stdout
    else:
        assert result.returncode == 2
        assert 'Прежний Vulkan-процесс завершил захват' in result.stderr
        assert 'TEST_SOLVER_STARTED' not in result.stdout


def test_sober_launcher_starts_capture_once_without_forced_kill():
    text = (ROOT / "start-vulkan-sober.sh").read_text()
    assert "VD_CAPTURE_ENABLE=1" in text
    assert "VD_CAPTURE_INTERVAL_MS=0" in text
    assert "flatpak run" in text
    assert "flatpak kill" not in text


def test_sober_launcher_arms_own_brightness_effect_without_vkbasalt():
    # The effect lives in the capture layer and runs after the capture copy.
    text = (ROOT / "start-vulkan-sober.sh").read_text()
    assert "VD_BRIGHT_ENABLE=1" in text
    assert "VKBASALT" not in text.upper()


def test_sober_launcher_ignores_exited_flatpak_sandbox(tmp_path):
    launcher = tmp_path / "start-vulkan-sober.sh"
    launcher.write_text((ROOT / launcher.name).read_text().replace(
        "/tmp/sober-vd-vulkan.log", str(tmp_path / "sober.log")))
    flatpak = tmp_path / "flatpak"
    flatpak.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  ps) printf "org.vinegarhq.Sober\\t%s\\t%s\\n" "$SOBER_TEST_PID" "$SOBER_TEST_PID" ;;\n'
        '  run) exit 0 ;;\n'
        "esac\n"
    )
    flatpak.chmod(0o755)
    with subprocess.Popen(["true"]) as exited:
        exited.wait()
        stale_pid = exited.pid
    env = dict(os.environ, HOME=str(tmp_path), PATH=f"{tmp_path}:{os.environ['PATH']}")
    for pid, message in ((stale_pid, "Sober запущен"), (os.getpid(), "Sober уже открыт")):
        result = subprocess.run(["bash", str(launcher)],
            env=dict(env, SOBER_TEST_PID=str(pid)), capture_output=True, text=True, check=True)
        assert message in result.stdout
