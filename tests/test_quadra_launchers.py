import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def _fake_rosemary(path):
    path.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$VD_LAYER_DIR\" \"$VD_CAPTURE_ENABLE\" "
        "\"${VD_BRIGHT_ENABLE-}\" \"$VD_BRIGHT_LOG\" \"$VK_IMPLICIT_LAYER_PATH\"\n"
    )
    path.chmod(0o755)


def test_quadra_wrapper_exports_layer_capture_and_log_paths(tmp_path):
    fake = tmp_path / "rosemary"
    _fake_rosemary(fake)
    data = tmp_path / "quadra-data"
    result = subprocess.run(
        ["bash", str(ROOT / "tools/quadra_rosemary_wrapper.sh"), str(fake)],
        env=dict(os.environ, VD_QUADRA_DATA_DIR=str(data)),
        capture_output=True,
        text=True,
        check=True,
    )
    values = result.stdout.splitlines()
    assert values == [
        str(data / "vulkan"),
        "1",
        "",
        str(data / "logs/roblox.log"),
        str(data / "vulkan/implicit_layer.d"),
    ]
    assert (data / "vulkan").is_dir()


def test_quadra_wrapper_can_disable_brightness(tmp_path):
    fake = tmp_path / "rosemary"
    _fake_rosemary(fake)
    result = subprocess.run(
        ["bash", str(ROOT / "tools/quadra_rosemary_wrapper.sh"), str(fake)],
        env=dict(os.environ, VD_QUADRA_DATA_DIR=str(tmp_path), VD_BRIGHT="0"),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines()[2] == ""
