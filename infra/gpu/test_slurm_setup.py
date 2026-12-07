import os
import pathlib
import subprocess

HERE = pathlib.Path(__file__).parent


def _run(tmp_path, *args, **env):
    return subprocess.run(["bash", str(HERE / "slurm-setup.sh"), *args], capture_output=True, text=True,
                          env={**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", **env})


def test_the_kept_packages_never_sit_where_a_job_mounts_the_box(tmp_path):
    for cache in (str(tmp_path), "/proc"):  # not a mount point; and one that is
        where = _run(tmp_path, "--debs-dir", PH_CACHE=cache).stdout.strip()
        assert where and not where.startswith("/data"), where
    assert where == "/proc/apt/slurm"


def test_a_kept_package_is_installed_only_while_it_is_the_one_downloaded(tmp_path):
    (tmp_path / "bin").mkdir()
    log, debs = tmp_path / "apt.calls", tmp_path / "kept" / "slurm"
    apt = tmp_path / "bin" / "apt-get"
    apt.write_text(
        '#!/bin/bash\n'
        f'echo "$@" >> {log}\n'
        'for a in "$@"; do case "$a" in Dir::Cache::archives=*) dir=${a#*=} ;; esac; done\n'
        'case "$*" in *--download-only*) echo "slurm $RANDOM" > "$dir/slurm.deb" ;; esac\n'
        'exit 0\n'
    )
    apt.chmod(0o755)

    def fetches():
        return log.read_text().count("--download-only") if log.exists() else 0

    def boot():
        done = _run(tmp_path, "--debs-only", PH_DEBS_DIR=str(debs))
        assert done.returncode == 0, done.stderr

    boot()
    assert fetches() == 1 and (debs / "SHA256SUMS").is_file()
    boot()
    assert fetches() == 1  # intact: installed from the kept set, nothing downloaded
    (debs / "evil.deb").write_text("planted")
    boot()
    assert fetches() == 2 and not (debs / "evil.deb").exists()
    (debs / "slurm.deb").write_text("changed")
    boot()
    assert fetches() == 3
    assert not list(debs.parent.glob("slurm.new"))


def test_the_kept_set_is_installed_by_name_from_its_own_folder(tmp_path):
    (tmp_path / "bin").mkdir()
    log, debs = tmp_path / "apt.calls", tmp_path / "kept" / "slurm"
    apt = tmp_path / "bin" / "apt-get"
    apt.write_text(
        '#!/bin/bash\n'
        f'echo "$@" >> {log}\n'
        f'case "$*" in *--download-only*) echo slurm > "{debs}.new/slurm.deb" ;; esac\n'
        'exit 0\n'
    )
    apt.chmod(0o755)
    done = _run(tmp_path, "--debs-only", PH_DEBS_DIR=str(debs))
    assert done.returncode == 0, done.stderr
    install = [c for c in log.read_text().splitlines() if " install " in f" {c} " and "--no-download" in c]
    assert install and f"Dir::Cache::archives={debs}" in install[0]
    assert install[0].endswith("slurm-wlm munge") and ".deb" not in install[0]

