import os
import pathlib
import subprocess

HERE = pathlib.Path(__file__).parent


def test_format_cache_never_formats_a_disk_that_holds_data(tmp_path):
    bin_dir, log = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir()

    def tool(name, code):
        (bin_dir / name).write_text(f'#!/bin/sh\necho {name} "$@" >> {log}\nexit {code}\n')
        (bin_dir / name).chmod(0o755)

    def format_cache():
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(HERE / "setup.sh"), "--format-cache", "/dev/vdb"],
                              env=env, capture_output=True, text=True)

    tool("mkfs.ext4", 0)
    tool("blkid", 0)  # blkid -p found a filesystem
    held = format_cache()
    assert held.returncode == 2 and "already holds data" in held.stderr
    assert "mkfs.ext4" not in log.read_text()
    for ambiguous in (8, 4):  # several signatures; a probe error: neither says the device is empty
        tool("blkid", ambiguous)
        refused = format_cache()
        assert refused.returncode == 2 and "/dev/vdb" in refused.stderr
        assert "mkfs.ext4" not in log.read_text()
    tool("blkid", 2)  # nothing on the device
    assert format_cache().returncode == 0
    assert "mkfs.ext4 -q -L atelier-cache /dev/vdb" in log.read_text()


def test_the_folder_run_job_writes_used_tokens_in_is_made_and_given_to_ph():
    # run-job runs as ph, and /data belongs to root: the first job failed with PermissionError.
    script = (HERE / "setup.sh").read_text()
    assert "for d in hf tmp exp shared cache uv .used-tokens; do" in script
    assert "chown -h ph /data/exp /data/shared /data/uv /data/.used-tokens" in script
