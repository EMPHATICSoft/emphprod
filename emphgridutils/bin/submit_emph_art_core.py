#!/usr/bin/env python3
"""Core helpers for EMPHATIC grid submissions.

This module contains reusable functionality used by ``submit_emph_art.py``:
- payload/output preparation
- worker wrapper rendering
- command construction/execution helpers
- simple logging and validation primitives
"""

from __future__ import annotations

import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

OUT_DIR_TAG = "ROOT_OUTPUT"

# Worker images. UPS jobs run in SL7; Spack builds are AlmaLinux 9.
WORKER_IMAGES = {
    "ups": "/cvmfs/singularity.opensciencegrid.org/fermilab/fnal-wn-sl7:latest",
    "spack": "/cvmfs/singularity.opensciencegrid.org/fermilab/fnal-wn-el9:latest",
}
SPACK_ROOT = "/cvmfs/emphatic.opensciencegrid.org/spack/v1.1.1"
SPACK_ENV_SCRIPT = "emph_env.sh"


class SubmissionError(RuntimeError):
    """Raised for predictable submission configuration problems."""


def info(message: str) -> None:
    """Emit an informational log line."""
    print(f"INFO: {message}")


def warn(message: str) -> None:
    """Emit a warning log line."""
    print(f"WARNING: {message}")


@dataclass(frozen=True)
class WrapperContext:
    """Inputs required to render the worker-node wrapper prologue."""

    output_tag: str = OUT_DIR_TAG
    build_system: str = "ups"


def ensure_output_dir(
    host_out_dir: Path,
    dry_run: bool = False,
    allow_existing: bool = False,
) -> None:
    """Validate and create output directory used by dropbox/job output.

    The output path must live under one of the experiment user areas:
    - /pnfs/emphatic/scratch/users/
    - /pnfs/emphatic/persistent/users/
    """
    host_out_dir_str = str(host_out_dir)
    allowed_prefixes = (
        "/pnfs/emphatic/scratch/users/",
        "/pnfs/emphatic/persistent/users/",
    )
    if not host_out_dir_str.startswith(allowed_prefixes):
        raise SubmissionError(
            "Output directory must be under /pnfs/emphatic/scratch/users/ "
            "or /pnfs/emphatic/persistent/users/, "
            f"but got: {host_out_dir_str}"
        )
    if host_out_dir.exists() and not allow_existing:
        raise SubmissionError(
            f"{host_out_dir_str} already exists. Delete it before submitting."
        )
    if not dry_run and not host_out_dir.exists():
        host_out_dir.mkdir(parents=True)


def render_worker_setup(ctx: WrapperContext) -> str:
    """Render worker-node shell setup from a checked-in template file."""
    name = "worker_setup_spack.sh.template" if ctx.build_system == "spack" else "worker_setup.sh.template"
    template_path = Path(__file__).with_name(name)
    if not template_path.is_file():
        raise SubmissionError(f"Missing worker node setup template: {template_path}")
    content = template_path.read_text()
    return content.replace("__OUTPUT_TAG__", ctx.output_tag)


def write_wrapper_script(path: Path, prologue: str, body_lines: Sequence[str]) -> None:
    """Write executable worker wrapper script from prologue and mode-specific body."""
    content = prologue + "\n" + "\n".join(body_lines) + "\n"
    path.write_text(content)
    path.chmod(0o755)


def _exclude_vcs_paths(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Exclude VCS metadata from payload tarball uploads."""
    if ".git" in Path(tarinfo.name).parts:
        return None
    return tarinfo


def create_payload_tarball(staging_dir: Path, code_dir: Path, build_dir: Path) -> Path:
    """Create a single tarball containing code and build trees for worker setup."""
    payload_tarball = staging_dir / "emph_payload.tar.gz"
    with tarfile.open(payload_tarball, "w:gz") as archive:
        archive.add(code_dir, arcname=code_dir.name, filter=_exclude_vcs_paths)
        archive.add(build_dir, arcname=build_dir.name, filter=_exclude_vcs_paths)
    return payload_tarball


def _spack_shell(script: str, *argv: str) -> str:
    """Run ``script`` in a login-free bash with argv as $1.. and return its stdout."""
    result = subprocess.run(
        ["bash", "-c", script, "spack-helper", *argv],
        check=False, shell=False, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise SubmissionError(
            f"Spack command failed (exit {result.returncode}):\n{result.stderr.strip()[-2000:]}"
        )
    return result.stdout


def write_spack_env_script(path: Path, release_env: str) -> None:
    """Write the worker's environment as a plain shell script.

    ``spack env activate`` + ``spack load`` take minutes on a cold worker; the
    same settings written out once here are sourced on the worker in under a
    second. They come from the CVMFS release, so they hold only /cvmfs paths.
    """
    script = (
        f'source "{SPACK_ROOT}/setup-env.sh" || exit 1\n'
        'spack env activate --sh "$1" || exit 1\n'
        'spack -e "$1" load --sh emphaticsoft || exit 1\n'
    )
    content = _spack_shell(script, release_env)
    if not content.strip():
        raise SubmissionError(f"Spack produced an empty environment for {release_env}")
    path.write_text(f"# Generated by submit_emph_art.py from {SPACK_ROOT} env {release_env}\n{content}")


def spack_dev_prefix(dev_area: Path, dev_env: str) -> Path:
    """Return the install prefix of emphaticsoft in a Spack development area."""
    setup = dev_area / "spack" / "setup-env.sh"
    if not setup.is_file():
        raise SubmissionError(f"Not a Spack development area (no {setup})")
    out = _spack_shell(
        'source "$1" || exit 1\nspack -e "$2" location -i emphaticsoft',
        str(setup), dev_env,
    )
    prefix = Path(out.strip().splitlines()[-1]) if out.strip() else None
    if prefix is None or not (prefix / "lib").is_dir():
        raise SubmissionError(
            f"emphaticsoft is not installed in {dev_area} env {dev_env}. Run 'spack install' there first."
        )
    return prefix


def _exclude_spack_metadata(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Skip VCS and Spack install metadata (.spack/), which the worker does not use."""
    parts = Path(tarinfo.name).parts
    if ".git" in parts or ".spack" in parts:
        return None
    return tarinfo


def create_spack_payload_tarball(
    staging_dir: Path,
    release_env: str,
    dev_prefix: Path | None,
    packages: Sequence[Path],
) -> Path:
    """Create the payload for a Spack job.

    Layout: ``payload/emph_env.sh`` and ``payload/pkgs/<name>/`` for each
    package that goes in front of the release (lib/, fcl/, include/, bin/,
    source/). emphaticsoft from a development area is ``pkgs/emphaticsoft``.
    """
    env_script = staging_dir / SPACK_ENV_SCRIPT
    write_spack_env_script(env_script, release_env)
    payload_tarball = staging_dir / "emph_payload.tar.gz"
    with tarfile.open(payload_tarball, "w:gz") as archive:
        archive.add(env_script, arcname=f"payload/{SPACK_ENV_SCRIPT}")
        if dev_prefix is not None:
            archive.add(dev_prefix, arcname="payload/pkgs/emphaticsoft", filter=_exclude_spack_metadata)
        for package in packages:
            archive.add(package, arcname=f"payload/pkgs/{package.name}", filter=_exclude_spack_metadata)
    return payload_tarball


def basic_jobsub_args(
    host_out_dir: Path,
    payload_tarball: Path,
    test_events: int | None = None,
    site: str = "onsite",
    memory: str = "2GB",
    disk: str = "10GB",
    cpu: str = "1",
    image: str = WORKER_IMAGES["ups"],
) -> list[str]:
    """Return standard EMPHATIC ``jobsub_submit`` arguments shared by all modes.

    ``site`` controls where jobs are routed:
    - ``"onsite"``  -- ``--onsite``  (Fermilab only; default)
    - ``"offsite"`` -- ``--offsite`` (remote sites only)
    - ``"any"``     -- no site flag  (scheduler decides)
    """
    args = [
        "-G",
        "emphatic",
        "-d",
        OUT_DIR_TAG,
        str(host_out_dir),
        "-l",
        f"+SingularityImage=\"{image}\"",
        "--tar_file_name",
        f"dropbox://{payload_tarball}",
        "--use-cvmfs-dropbox",
    ]
    if site == "onsite":
        args.append("--onsite")
    elif site == "offsite":
        args.append("--offsite")
    # site == "any": no flag — scheduler decides
    if test_events is not None:
        args.extend(["-e", f"EMPH_TEST_EVENTS={test_events}"])

    # This should probably get some error checking in the future.
    if memory is not None:
        args.append(f"--memory={memory}")
    if disk is not None:
        args.append(f"--disk={disk}")
    if cpu is not None:
        args.append(f"--cpu={cpu}")
    return args


def ensure_command_available(command: str) -> None:
    """Raise ``SubmissionError`` if command is not found on current PATH."""
    if shutil.which(command) is None:
        raise SubmissionError(f"Required command not found in PATH: {command}")


def command_to_string(cmd: Sequence[str]) -> str:
    """Return human-readable argv representation for debug printing."""
    return "argv=" + repr(list(cmd))


def run_command(cmd: Sequence[str], dry_run: bool = False, print_cmd: bool = True) -> None:
    """Run a command safely without shell evaluation.

    Commands are always executed with ``shell=False`` and list-style argv to
    avoid shell injection behavior.
    """
    if print_cmd:
        print(command_to_string(cmd))
    if dry_run:
        return
    subprocess.run(cmd, check=True, shell=False)


def convert_pnfs_to_xrootd(path: str) -> str:
    """Translate pnfs file paths (.root, raw .art, SSD .dat, ...) to xrootd URIs for worker-node readability."""
    prefix = "/pnfs/emphatic/"
    if path.startswith(prefix):
        suffix = path[len(prefix):]
        return f"root://fndca1.fnal.gov:1094///pnfs/fnal.gov/usr/emphatic/{suffix}"
    return path
