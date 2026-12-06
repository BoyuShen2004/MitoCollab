"""setup.sh's SAM 2.1 weights check: fatal with a GPU, a warning without.

    venv/bin/python -m pytest scripts/dev/test_vendor_weights.py
"""

import subprocess
from pathlib import Path

HELPER = Path(__file__).resolve().parent / "vendor_weights.sh"
PRELUDE = (
    'warn() { printf "WARN %s\\n" "$*" >&2; }\n'
    'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }\n'
    f'source "{HELPER}"\n'
)


def _check(ckpt: Path, has_gpu: str):
    script = PRELUDE + f'check_vendor_weights "{ckpt}" {has_gpu}\necho CONTINUED\n'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


def _pointer(tmp_path: Path) -> Path:
    path = tmp_path / "sam2.1_hiera_large.pt"
    path.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 898083611\n")
    return path


def test_pointer_without_gpu_warns_and_continues(tmp_path):
    result = _check(_pointer(tmp_path), "0")
    assert result.returncode == 0
    assert "CONTINUED" in result.stdout
    assert "WARN" in result.stderr and "Git LFS pointer" in result.stderr
    assert "manual annotation works" in result.stderr


def test_missing_file_without_gpu_warns_and_continues(tmp_path):
    result = _check(tmp_path / "absent.pt", "0")
    assert result.returncode == 0
    assert "CONTINUED" in result.stdout


def test_pointer_with_gpu_still_stops_setup(tmp_path):
    result = _check(_pointer(tmp_path), "1")
    assert result.returncode == 1
    assert "CONTINUED" not in result.stdout
    assert "DIE" in result.stderr and "git lfs pull" in result.stderr


def test_real_checkpoint_passes_silently(tmp_path):
    path = tmp_path / "sam2.1_hiera_large.pt"
    path.write_bytes(b"\0" * 1_000_001)
    result = _check(path, "1")
    assert result.returncode == 0
    assert result.stderr == ""
