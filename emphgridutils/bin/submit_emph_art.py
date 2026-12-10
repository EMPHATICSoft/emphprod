#!/usr/bin/env python3
"""Submit EMPHATIC ART jobs to the grid.

This CLI has two modes:
- ``gen``: submit generation jobs (no input ROOT file list).
- ``reco``: submit reconstruction jobs (explicit input list or stdin).

The high-level flow in both modes is:
1. Validate arguments and required local tools.
2. Create output directory and define payload transfers.
3. Build a worker-node wrapper script.
4. Assemble ``jobsub_submit`` arguments and run (or print in dry-run).
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Sequence

from submit_emph_art_core import (
    SubmissionError,
    WrapperContext,
    basic_jobsub_args,
    command_to_string,
    convert_pnfs_to_xrootd,
    create_payload_tarball,
    create_spack_payload_tarball,
    ensure_command_available,
    ensure_output_dir,
    info,
    render_worker_setup,
    run_command,
    spack_dev_prefix,
    warn,
    WORKER_IMAGES,
    write_wrapper_script,
)

CODE_DIR_ENV = "EMPH_CODE_DIR"
BUILD_DIR_ENV = "EMPH_BUILD_DIR"
STAGING_ROOT = "staging_dir"
SCRATCH_USERS_ROOT = "/pnfs/emphatic/scratch/users"
PERSISTENT_USERS_ROOT = "/pnfs/emphatic/persistent/users"


class HelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawTextHelpFormatter):
    """Show defaults while preserving manual line breaks in help text."""


def print_env(args: argparse.Namespace) -> None:
    """Print a focused environment summary useful for submission debugging."""
    keys = [
        "USER",
        "PATH",
        CODE_DIR_ENV,
        BUILD_DIR_ENV,
        "INPUT_TAR_DIR_LOCAL",
        "CONDOR_DIR_INPUT",
        "CONDOR_DIR_ROOT_OUTPUT",
    ]
    print("=== Environment Summary ===")
    print(f"CODE_DIR={args.code_dir}")
    print(f"BUILD_DIR={args.build_dir}")
    print(f"PAYLOAD_TARBALL={args.payload_tarball}")
    for key in keys:
        print(f"{key}={os.environ.get(key, '<unset>')}")


def create_local_staging_dir(mode: str) -> Path:
    """Create a dedicated local staging directory for generated submission artifacts."""
    staging_root = Path.cwd() / STAGING_ROOT
    staging_root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{mode}_", dir=staging_root))


def stage_local_file(staging_dir: Path, requested_name: str) -> Path:
    """Place a generated local artifact into the staging directory using only its basename."""
    return staging_dir / Path(requested_name).name


def print_staging_dir(staging_dir: Path) -> None:
    """Tell the user where generated local artifacts were written."""
    info(f"Local staging directory: {staging_dir}")
    info("Remove that directory when you no longer need the generated wrapper/input-list/payload-tarball files")


def consolidate_debug_modes(args: argparse.Namespace) -> None:
    """Apply shorthand debug flags.

    Rule:
    - `--test` means "show me exactly what would be submitted, but do not submit".
    - `--print-env` prints diagnostics without submission.
    """
    if args.print_env:
        args.dry_run = True

    if not args.test:
        if args.smoke_test:
            args.print_jobsub = True
            info("Smoke-test mode enabled: real submit with one job and 3 events")
        return

    # `--test` is a convenience alias for safe inspection mode.
    args.dry_run = True
    args.print_jobsub = True
    info("Test mode enabled: using --dry-run and --print-jobsub")


def validate_spack_inputs(args: argparse.Namespace) -> None:
    """Check the Spack options: an optional development area and package prefixes."""
    if args.spack_dev_area is not None:
        args.spack_dev_area = args.spack_dev_area.resolve()
        if not (args.spack_dev_area / "spack" / "setup-env.sh").is_file():
            raise SubmissionError(
                f"--spack-dev-area must hold spack/setup-env.sh (the $DEV of the Spack wiki page): {args.spack_dev_area}"
            )
    resolved = []
    for package in args.spack_package:
        package = package.resolve()
        if not (package / "lib").is_dir() and not (package / "fcl").is_dir():
            raise SubmissionError(f"--spack-package must be an install prefix with lib/ or fcl/: {package}")
        if package.name == "emphaticsoft":
            raise SubmissionError("Use --spack-dev-area for emphaticsoft itself, not --spack-package")
        resolved.append(package)
    names = [p.name for p in resolved]
    if len(set(names)) != len(names):
        raise SubmissionError(f"--spack-package directories must have different names: {names}")
    args.spack_package = resolved


def validate_common_inputs(args: argparse.Namespace) -> None:
    """Validate shared prerequisites used by both submission modes."""
    if args.payload_tarball is not None:
        args.payload_tarball = args.payload_tarball.resolve()
        if not args.payload_tarball.exists():
            raise SubmissionError(f"Payload tarball does not exist: {args.payload_tarball}")
        if not args.payload_tarball.is_file():
            raise SubmissionError(f"Payload tarball is not a file: {args.payload_tarball}")
    elif args.build_system == "spack":
        validate_spack_inputs(args)
    else:
        args.code_dir = args.code_dir.resolve()
        args.build_dir = args.build_dir.resolve()

        if not args.code_dir.exists():
            raise SubmissionError(f"Code directory does not exist: {args.code_dir}")
        if not args.code_dir.is_dir():
            raise SubmissionError(f"Code directory is not a directory: {args.code_dir}")
        setup_candidate_a = args.code_dir / "setup" / "setup_emphatic.sh"
        setup_candidate_b = args.code_dir / "emphaticsoft" / "setup" / "setup_emphatic.sh"
        if not setup_candidate_a.is_file() and not setup_candidate_b.is_file():
            raise SubmissionError(
                "--code-dir must contain setup/setup_emphatic.sh (or emphaticsoft/setup/setup_emphatic.sh)"
            )

        if not args.build_dir.exists():
            raise SubmissionError(f"Build directory does not exist: {args.build_dir}")
        if not args.build_dir.is_dir():
            raise SubmissionError(f"Build directory is not a directory: {args.build_dir}")

    if not args.user:
        raise SubmissionError("Grid user is undefined. Set USER or pass --user.")

    for command in ("bash", "jobsub_submit"):
        ensure_command_available(command)


def validate_generator_inputs(args: argparse.Namespace) -> None:
    """Validate generator-specific input arguments."""
    if not args.template.exists():
        raise SubmissionError(f"Template config not found: {args.template}")
    if not args.generator.exists():
        raise SubmissionError(f"Generator script not found: {args.generator}")
    if args.njobs < 1:
        raise SubmissionError(f"njobs must be >= 1, got {args.njobs}")
    if args.run_number < 1:
        raise SubmissionError(f"run number must be >= 1, got {args.run_number}")
    if args.first_subrun < 1:
        raise SubmissionError(f"first subrun must be >= 1, got {args.first_subrun}")
    if args.subruns_per_run is not None and args.subruns_per_run < 1:
        raise SubmissionError(
            f"subruns per run must be >= 1, got {args.subruns_per_run}"
        )
    if args.nEvts < 1:
        raise SubmissionError(f"nEvts must be >= 1, got {args.nEvts}")


def validate_reconstruction_inputs(args: argparse.Namespace, inputs: Sequence[str]) -> None:
    """Validate reconstruction-specific arguments after stdin/CLI merge."""
    if not args.config.exists():
        raise SubmissionError(f"Config file not found: {args.config}")
    if not inputs:
        raise SubmissionError("At least one input ROOT file is required for reconstruction")
    names = [args.config.name, args.input_list]
    for extra in args.extra_file:
        if not extra.is_file():
            raise SubmissionError(f"Extra file not found: {extra}")
        if extra.name in names:
            raise SubmissionError(f"Extra file name collides with another job input: {extra.name}")
        names.append(extra.name)
    if (args.retry_if_log is None) != (not args.retry_files):
        raise SubmissionError("--retry-if-log and --retry-files go together")
    if args.retry_files and args.extra_file_individual is None:
        raise SubmissionError("--retry-files names files of --extra-file-individual")
    if args.max_files_per_job < 1:
        raise SubmissionError(f"max-files-per-job must be >= 1, got {args.max_files_per_job}")


EXTRA_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


def read_individual_files(args: argparse.Namespace, n_jobs: int) -> list[list[tuple[str, str]]]:
    """Read the --extra-file-individual manifest: one line per job (input order), ``name=url`` pairs.

    ``-`` as url means no file for that job. Local /pnfs paths become xrootd URLs. Checks: one line per input, valid
    names, at most --max-files-per-job files per line (the cap guards against a list that would copy a whole run into
    every job), no two files of a job with the same base name (they share one directory on the worker), and every
    --retry-files name present.
    """
    path = args.extra_file_individual
    if not path.is_file():
        raise SubmissionError(f"Per-job file list not found: {path}")
    lines = [line.split("#", 1)[0].strip() for line in path.read_text().splitlines()]
    lines = [line for line in lines if line]
    if len(lines) != n_jobs:
        raise SubmissionError(f"{path}: {len(lines)} lines for {n_jobs} input files (one line per job, in input order)")
    jobs: list[list[tuple[str, str]]] = []
    seen_names: set[str] = set()
    for number, line in enumerate(lines, start=1):
        pairs: list[tuple[str, str]] = []
        basenames: set[str] = set()
        for token in line.split():
            name, sep, url = token.partition("=")
            if not sep or not EXTRA_NAME.fullmatch(name) or not url:
                raise SubmissionError(f"{path} line {number}: '{token}' is not name=url (name: letter, then letters/digits/_)")
            if url != "-":
                url = convert_pnfs_to_xrootd(url)
                base = url.rsplit("/", 1)[-1]
                if base in basenames:
                    raise SubmissionError(f"{path} line {number}: two files named {base}")
                basenames.add(base)
            pairs.append((name, url))
            seen_names.add(name)
        n_files = sum(1 for _, url in pairs if url != "-")
        if n_files > args.max_files_per_job:
            raise SubmissionError(f"{path} line {number}: {n_files} files, more than --max-files-per-job {args.max_files_per_job}")
        jobs.append(pairs)
    for name in args.retry_files:
        if name not in seen_names:
            raise SubmissionError(f"--retry-files {name}: no such name in {path}")
    return jobs


def individual_file_commands(args: argparse.Namespace, jobs: list[list[tuple[str, str]]], manifest_name: str) -> tuple[list[str], list[str]]:
    """Worker-node shell lines: (fetch the job's files up front, fetch the --retry-files files).

    Files land in one directory outside the job's output directory, ${EXTRA_DIR}; ${EXTRA_<name>} is the first file of
    <name> (empty if none). Both can be used in --fcl-override lines.
    """
    names = sorted({name for pairs in jobs for name, _ in pairs})
    retry = set(args.retry_files)
    setup = [
        f"EXTRA_LINE=$(sed -n \"$((PROCESS+1))p\" ${{CONDOR_DIR_INPUT}}/{manifest_name}) || exit 2",
        "EXTRA_DIR=${CONDOR_DIR_INPUT}/extra_files; mkdir -p \"${EXTRA_DIR}\" || exit 2",
        "emph_fetch() { xrdcp -s --nopbar \"$1\" \"$2\" || ifdh cp \"$1\" \"$2\" || true; [[ -s $2 ]] || { echo \"copy of $1 failed\"; exit 2; }; }",
        "emph_fetch_name() {  # copy the files of name $1 on this job's line into ${EXTRA_DIR}; EXTRA_<name> = the first",
        "  local tok url first=",
        "  for tok in ${EXTRA_LINE}; do [[ ${tok%%=*} == \"$1\" ]] || continue; url=${tok#*=}; [[ ${url} == - ]] && continue",
        "    emph_fetch \"${url}\" \"${EXTRA_DIR}/${url##*/}\"; [[ -n ${first} ]] || first=${EXTRA_DIR}/${url##*/}; done",
        "  printf -v \"EXTRA_$1\" '%s' \"${first}\"",
        "}",
        *[f"EXTRA_{name}=" for name in names],
        *[f"emph_fetch_name {name}" for name in names if name not in retry],
        "echo \"***** finished copying the job's own files into ${EXTRA_DIR} *****\"",
    ]
    fetch_retry = [f"emph_fetch_name {name}" for name in args.retry_files]
    return setup, fetch_retry


def stage_reconstruction_config(args: argparse.Namespace, staging_dir: Path) -> Path:
    """Return the FHiCL file the job runs: the given config, or a staged copy with --fcl-override lines appended.

    FHiCL takes the last assignment of a parameter, so appended lines override the config's own values.
    """
    if not args.fcl_override:
        return args.config.resolve()
    staged = stage_local_file(staging_dir, f"{args.config.stem}_override.fcl")
    if not args.dry_run:
        lines = [args.config.read_text().rstrip("\n"), "", "# --fcl-override (submit_emph_art.py)", *args.fcl_override, ""]
        staged.write_text("\n".join(lines))
    info(f"Staged {staged.name}: {args.config.name} + {len(args.fcl_override)} override line(s)")
    return staged


def resolve_payload_tarball(args: argparse.Namespace, staging_dir: Path) -> Path:
    """Return payload tarball path, creating one when not supplied explicitly."""
    if args.payload_tarball is not None:
        info(f"Using existing payload tarball: {args.payload_tarball}")
        return args.payload_tarball

    if args.build_system == "spack":
        dev_prefix = None
        if args.spack_dev_area is not None:
            dev_prefix = spack_dev_prefix(args.spack_dev_area, args.spack_dev_env)
            info(f"emphaticsoft from development area: {dev_prefix}")
        else:
            info(f"emphaticsoft from the release: {args.spack_env}")
        payload_tarball = create_spack_payload_tarball(
            staging_dir, args.spack_env, dev_prefix, args.spack_package
        )
    else:
        payload_tarball = create_payload_tarball(staging_dir, args.code_dir, args.build_dir)
    info(f"Created payload tarball: {payload_tarball}")
    return payload_tarball


def build_generator_jobsub_command(
    args: argparse.Namespace,
    host_out_dir: Path,
    wrapper_path: Path,
    payload_tarball: Path,
) -> list[str]:
    """Build the full ``jobsub_submit`` argv for generator mode."""
    n_jobs = 1 if args.smoke_test else args.njobs
    test_events = 3 if args.smoke_test else None
    return [
        "jobsub_submit",
        "-N",
        str(n_jobs),
        "-f",
        f"dropbox://{args.generator.resolve()}",
        "-f",
        f"dropbox://{args.template.resolve()}",
        *basic_jobsub_args(host_out_dir, payload_tarball, test_events=test_events, site=args.site, memory=args.memory, disk=args.disk, cpu=args.cpu, image=WORKER_IMAGES[args.build_system]),
        f"file://{wrapper_path}",
    ]


def build_reconstruction_jobsub_command(
    args: argparse.Namespace,
    host_out_dir: Path,
    wrapper_path: Path,
    file_list: Path,
    n_jobs: int,
    payload_tarball: Path,
    config_path: Path,
    manifest: Path | None = None,
) -> list[str]:
    """Build the full ``jobsub_submit`` argv for reconstruction mode."""
    effective_jobs = 1 if args.smoke_test else n_jobs
    test_events = 3 if args.smoke_test else None
    extra = [arg for f in args.extra_file for arg in ("-f", f"dropbox://{f.resolve()}")]
    if manifest is not None:
        extra += ["-f", f"dropbox://{manifest}"]
    return [
        "jobsub_submit",
        "-N",
        str(effective_jobs),
        "-f",
        f"dropbox://{config_path}",
        "-f",
        f"dropbox://{file_list}",
        *extra,
        *basic_jobsub_args(host_out_dir, payload_tarball, test_events=test_events, site=args.site, memory=args.memory, disk=args.disk, cpu=args.cpu, image=WORKER_IMAGES[args.build_system]),
        f"file://{wrapper_path}",
    ]


def submit_generator(args: argparse.Namespace) -> None:
    """Run the generator submission workflow."""
    validate_common_inputs(args)
    validate_generator_inputs(args)

    host_out_dir = args.output.resolve()
    info(f"Preparing generator submission to {host_out_dir}")
    ensure_output_dir(host_out_dir, dry_run=args.dry_run, allow_existing=not args.smoke_test)

    staging_dir = create_local_staging_dir("gen")
    payload_tarball = resolve_payload_tarball(args, staging_dir)
    wrapper_path = stage_local_file(staging_dir, args.wrapper)
    prologue = render_worker_setup(WrapperContext(build_system=args.build_system))
    run_expr = str(args.run_number)
    subrun_expr = f"$((PROCESS + {args.first_subrun}))"
    if args.subruns_per_run is not None:
        run_expr = f"$(({args.run_number} + PROCESS / {args.subruns_per_run}))"
        subrun_expr = f"$(({args.first_subrun} + PROCESS % {args.subruns_per_run}))"
    # Worker-node actions after setup: render fcl then run art.
    body = [
        (
            f"bash ${{CONDOR_DIR_INPUT}}/{args.generator.name} "
            f"${{CONDOR_DIR_INPUT}}/{args.template.name} "
            f"\"{run_expr}\" "
            f"\"{subrun_expr}\" "
            f"\"{args.nEvts}\" > config_${{PROCESS}}.fcl || exit 2"
        ),
        "echo \"***** finished generating template config file *****\"",
        f"if [[ -n ${{EMPH_TEST_EVENTS:-}} ]]; then art -n \"${{EMPH_TEST_EVENTS}}\" -c config_${{PROCESS}}.fcl -o {args.outfile}; else art -c config_${{PROCESS}}.fcl -o {args.outfile}; fi || exit 3",
        "echo \"***** finished ART job *****\"",
    ]
    write_wrapper_script(wrapper_path, prologue, body)
    print_staging_dir(staging_dir)

    cmd = build_generator_jobsub_command(args, host_out_dir, wrapper_path, payload_tarball)
    if args.print_jobsub:
        print(command_to_string(cmd))
    run_command(cmd, dry_run=args.dry_run, print_cmd=not args.print_jobsub)


def submit_reconstruction(args: argparse.Namespace) -> None:
    """Run the reconstruction submission workflow."""
    validate_common_inputs(args)

    # Combine explicit CLI inputs with optional stdin list.
    input_values = list(args.inputs)
    if args.stdin:
        input_values.extend(
            line.strip() for line in sys.stdin if line.strip()
        )

    # Convert local pnfs paths to xrootd so worker nodes can read them.
    inputs = [convert_pnfs_to_xrootd(item) for item in input_values]
    validate_reconstruction_inputs(args, inputs)

    host_out_dir = args.output.resolve()
    info(f"Preparing reconstruction submission to {host_out_dir}")
    ensure_output_dir(host_out_dir, dry_run=args.dry_run, allow_existing=not args.smoke_test)

    staging_dir = create_local_staging_dir("reco")
    payload_tarball = resolve_payload_tarball(args, staging_dir)
    file_list = stage_local_file(staging_dir, args.input_list)
    if not args.dry_run:
        file_list.write_text("\n".join(inputs) + "\n")

    config_path = stage_reconstruction_config(args, staging_dir)
    # art looks a bare config name up on FHICL_FILE_PATH (the installed configs), not in the job inputs: run the staged
    # copy by its path in the job's input directory
    config_arg = f"${{CONDOR_DIR_INPUT}}/{config_path.name}" if args.fcl_override else config_path.name

    # --extra-file-individual: per-job files, copied on the worker from the job's line of the manifest
    manifest = None
    fetch_setup: list[str] = []
    fetch_retry: list[str] = []
    substitute: list[str] = []
    if args.extra_file_individual is not None:
        jobs = read_individual_files(args, len(inputs))
        manifest = stage_local_file(staging_dir, "extraFiles.txt")
        if not args.dry_run:
            manifest.write_text("\n".join(" ".join(f"{name}={url}" for name, url in pairs) for pairs in jobs) + "\n")
        info(f"Staged {manifest.name}: per-job files for {len(jobs)} jobs, at most {max(sum(u != '-' for _, u in p) for p in jobs)} per job")
        fetch_setup, fetch_retry = individual_file_commands(args, jobs, manifest.name)
        if args.fcl_override:
            # ${EXTRA_DIR} / ${EXTRA_<name>} in the override lines: filled in on the worker in a job copy of the config
            names = sorted({name for pairs in jobs for name, _ in pairs})
            sed = " ".join([f"-e \"s|\\${{EXTRA_DIR}}|${{EXTRA_DIR}}|g\""] + [f"-e \"s|\\${{EXTRA_{n}}}|${{EXTRA_{n}}}|g\"" for n in names])
            substitute = [
                f"sed {sed} \"{config_arg}\" > job_config.fcl || exit 2",
                "echo \"***** per-job values filled into job_config.fcl *****\"",
            ]
            config_arg = "job_config.fcl"

    wrapper_path = stage_local_file(staging_dir, args.wrapper)
    prologue = render_worker_setup(WrapperContext(build_system=args.build_system))
    # Worker-node actions after setup: pick job-specific input, copy --extra-file inputs into the job
    # directory (art's working directory, so FHiCL can name them by relative path), then run art.
    run_art = (
        f"if [[ -n ${{EMPH_TEST_EVENTS:-}} ]]; then art -n \"${{EMPH_TEST_EVENTS}}\" -c {config_arg} -o {args.outfile} ${{INPUT_FILE}}; "
        f"else art -c {config_arg} -o {args.outfile} ${{INPUT_FILE}}; fi"
    )
    if args.retry_if_log is not None:
        # keep art's log to look for the retry pattern; a match retries whatever art's exit code (the first attempt
        # may stop, e.g. no SSD file of the run yet), no match keeps the exit code; the first log is kept as art_try1.log.
        # The worker prologue runs with set -eo pipefail and an ERR trap that exits: a failing art must sit behind ||.
        logged = f"{{ {run_art}; }} 2>&1 | tee art.log"
        first = [f"art_rc=0; {logged} || art_rc=${{PIPESTATUS[0]}}"]
        retry = [
            f"if grep -q -E {shlex.quote(args.retry_if_log)} art.log; then",
            f"  echo \"***** art log matches {args.retry_if_log!r} (art exit ${{art_rc}}): copying {' '.join(args.retry_files)} and running art again *****\"",
            *[f"  {line}" for line in fetch_retry],
            f"  mv art.log art_try1.log; rm -f {args.outfile}",
            f"  {logged} || exit 3",
            "  echo \"retried (first attempt: art exit ${art_rc})\" > retry.txt",
            "elif [[ ${art_rc} != 0 ]]; then",
            "  exit 3",
            "fi",
        ]
    else:
        first = [f"{run_art} || exit 3"]
        retry = []
    body = [
        f"INPUT_FILE=$(head -n $((PROCESS+1)) ${{CONDOR_DIR_INPUT}}/{file_list.name} | tail -n -1) || exit 2",
        "echo \"***** finished finding input file *****\"",
        *[f"cp \"${{CONDOR_DIR_INPUT}}/{f.name}\" . || exit 2" for f in args.extra_file],
        *fetch_setup,
        *substitute,
        *first,
        *retry,
        *([f"rm -f {' '.join(f.name for f in args.extra_file)}"] if args.extra_file else []),
        *(["rm -rf \"${EXTRA_DIR}\""] if manifest is not None else []),
        "echo \"***** finished ART job *****\"",
    ]
    write_wrapper_script(wrapper_path, prologue, body)
    print_staging_dir(staging_dir)

    cmd = build_reconstruction_jobsub_command(
        args,
        host_out_dir,
        wrapper_path,
        file_list,
        len(inputs),
        payload_tarball,
        config_path,
        manifest,
    )
    if args.print_jobsub:
        print(command_to_string(cmd))
    run_command(cmd, dry_run=args.dry_run, print_cmd=not args.print_jobsub)


def add_common_groups(parser: argparse.ArgumentParser) -> None:
    """Attach environment/debug groups shared by both subcommands."""
    environment_args = parser.add_argument_group(
        "Environment options", "Configure local code payload and identity."
    )
    environment_args.add_argument(
        "--code-dir",
        dest="code_dir",
        type=Path,
        default=None,
        help=(
            "Source tree included in the local payload tarball (with .git excluded). "
            f"If omitted, read from ${CODE_DIR_ENV}. Must contain "
            "setup/setup_emphatic.sh or emphaticsoft/setup/setup_emphatic.sh."
        ),
    )
    environment_args.add_argument(
        "--build-dir",
        dest="build_dir",
        type=Path,
        default=None,
        help=(
            "Build tree included in the local payload tarball (with .git excluded). "
            f"If omitted, read from ${BUILD_DIR_ENV}."
        ),
    )
    environment_args.add_argument(
        "--payload-tarball",
        dest="payload_tarball",
        type=Path,
        default=None,
        help=(
            "Use an existing payload tarball instead of creating one from --code-dir/--build-dir. "
            "When set, code/build directory options are ignored for payload creation."
        ),
    )
    environment_args.add_argument("--user", default=os.environ.get("USER"))

    spack_args = parser.add_argument_group(
        "Spack options",
        "Run with the Spack build on AlmaLinux 9 (fnal-wn-el9) instead of UPS on SL7.",
    )
    spack_args.add_argument(
        "--build-system",
        choices=["ups", "spack"],
        default="ups",
        help="ups: --code-dir/--build-dir from an mrb area. spack: the CVMFS release, plus the options below.",
    )
    spack_args.add_argument(
        "--spack-env",
        default="emphaticsoft-env",
        help="Release environment in " + "/cvmfs/emphatic.opensciencegrid.org/spack/v1.1.1 that the job sets up.",
    )
    spack_args.add_argument(
        "--spack-dev-area",
        type=Path,
        default=None,
        help="Spack development area ($DEV, holding spack/setup-env.sh). Its emphaticsoft install goes "
        "in the payload and is used in front of the release. Omit to run the release as installed.",
    )
    spack_args.add_argument(
        "--spack-dev-env",
        default="local_emphaticsoft-env",
        help="Environment in --spack-dev-area where emphaticsoft is installed.",
    )
    spack_args.add_argument(
        "--spack-package",
        type=Path,
        action="append",
        default=[],
        help="Install prefix of your own package (with lib/ and/or fcl/), used in front of the release. Repeatable.",
    )

    site_args = parser.add_argument_group(
        "Site selection", "Control where jobs run in the grid."
    )
    site_args.add_argument(
        "--site",
        choices=["onsite", "offsite", "any"],
        default="onsite",
        help=(
            "Where to route jobs: "
            "'onsite' (Fermilab only, default), "
            "'offsite' (remote sites only), "
            "'any' (scheduler decides)"
        ),
    )

    resource_args = parser.add_argument_group(
        "Resource allocation", "Controls requested resources per job."
    )
    resource_args.add_argument(
        "--memory",
        default="2GB",
        help=(
            "How much memory alotted per job."
        ),
    )
    resource_args.add_argument(
        "--disk",
        default="10GB",
        help=(
            "How much disk alotted per job."
        ),
    )
    resource_args.add_argument(
        "--cpu",
        default="1",
        help=(
            "How much CPU alotted per job."
        ),
    )

    debugging_args = parser.add_argument_group(
        "Debugging options", "Print extra diagnostics and avoid submission when requested."
    )
    debugging_args.add_argument("--dry-run", action="store_true", help="Build artifacts and print commands, but do not submit")
    debugging_args.add_argument(
        "--print-jobsub",
        "--print_jobsub",
        dest="print_jobsub",
        action="store_true",
        help="Print full jobsub command",
    )
    debugging_args.add_argument(
        "--print-env",
        "--show-env",
        dest="print_env",
        action="store_true",
        help="Print selected environment values before submission",
    )
    debugging_args.add_argument("--test", action="store_true", help="Alias for --dry-run with --print-jobsub")
    debugging_args.add_argument(
        "--smoke-test",
        dest="smoke_test",
        action="store_true",
        help="Submit one real test job and force ART to run only 3 events",
    )


def build_common_parser() -> argparse.ArgumentParser:
    """Build a parent parser containing options shared by all subcommands."""
    parser = argparse.ArgumentParser(add_help=False, formatter_class=HelpFormatter)
    add_common_groups(parser)
    return parser


def build_parser() -> argparse.ArgumentParser:
    """Build top-level CLI parser and subcommands."""
    common_parser = build_common_parser()
    parser = argparse.ArgumentParser(
        description="EMPHATIC grid submission utility",
        parents=[common_parser],
        formatter_class=HelpFormatter,
        epilog=(
            "Environment defaults:\n"
            f"  --code-dir falls back to ${CODE_DIR_ENV}\n"
            f"  --build-dir falls back to ${BUILD_DIR_ENV}\n\n"
            "Run '<subcommand> --help' for mode-specific options."
        ),
    )

    subparsers = parser.add_subparsers(dest="mode", required=True)

    gen = subparsers.add_parser(
        "gen",
        parents=[common_parser],
        help="Submit generation jobs",
        description="Submit generator jobs that build per-process FHiCL and run art without an input ROOT list.",
        formatter_class=HelpFormatter,
    )
    gen_required = gen.add_argument_group("Required arguments")
    gen_required.add_argument(
        "generator",
        type=Path,
        help="Executable helper that writes a process-specific FHiCL to stdout",
    )
    gen_required.add_argument(
        "--njobs",
        type=int,
        required=True,
        help="Number of grid jobs to submit in parallel",
    )
    gen_required.add_argument(
        "--template",
        type=Path,
        default=Path(__file__).parent / "g4gen_template.fcl",
        help="Template FHiCL file passed to the generator helper",
    )

    gen_job = gen.add_argument_group("Job control options")
    gen_job.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Output directory for grid products. Required for non-smoke submissions. "
            "If omitted with --smoke-test, defaults to /pnfs/emphatic/scratch/users/$USER/testSimulation"
        ),
    )
    gen_job.add_argument(
        "--outfile",
        default="testSimulation.root",
        help="ROOT filename written by art on the worker node",
    )
    gen_job.add_argument(
        "--wrapper",
        default="basicSimulation.sh",
        help="Wrapper filename written into the local staging directory",
    )
    gen_job.add_argument(
        "--run-number",
        type=int,
        default=2408,
        help="Base run number for generated jobs",
    )
    gen_job.add_argument(
        "--first-subrun",
        type=int,
        default=1,
        help="Starting subrun number for generated jobs",
    )
    gen_job.add_argument(
        "--subruns-per-run",
        type=int,
        default=None,
        help=(
            "When set, iterate both run and subrun: subrun increments within a run, "
            "and run increments after this many subruns. "
            "When omitted, the run stays fixed and subrun increments with PROCESS."
        ),
    )
    gen_job.add_argument(
        "--nEvts",
        type=int,
        default=10,
        help="Number of events written into source.maxEvents in the generated FHiCL",
    )
    gen.set_defaults(handler=submit_generator)

    reco = subparsers.add_parser(
        "reco",
        parents=[common_parser],
        help="Submit reconstruction jobs",
        description="Submit reconstruction jobs over explicit inputs or paths read from stdin.",
        formatter_class=HelpFormatter,
    )
    reco_required = reco.add_argument_group("Required arguments")
    reco_required.add_argument(
        "config",
        type=Path,
        help="FHiCL configuration file passed to art",
    )
    reco_required.add_argument(
        "inputs",
        nargs="*",
        help="Input ROOT files; omit these if using --stdin",
    )

    reco_support = reco.add_argument_group("Support options")
    reco_support.add_argument(
        "--stdin",
        action="store_true",
        help="Read input file paths from stdin (one per line)",
    )

    reco_job = reco.add_argument_group("Job control options")
    reco_job.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Output directory for grid products. Required for non-smoke submissions. "
            "If omitted with --smoke-test, defaults to /pnfs/emphatic/scratch/users/$USER/testReconstruction"
        ),
    )
    reco_job.add_argument(
        "--outfile",
        default="testReconstruction.root",
        help="ROOT filename written by art on the worker node",
    )
    reco_job.add_argument(
        "--wrapper",
        default="basicReconstruction.sh",
        help="Wrapper filename written into the local staging directory",
    )
    reco_job.add_argument(
        "--input-list",
        default="fileList.txt",
        help="Input-list filename written into the local staging directory",
    )
    reco_job.add_argument(
        "--extra-file-all",
        "--extra-file",
        dest="extra_file",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "Ship this file with every job and copy it into the job directory before art runs, so the "
            "FHiCL can refer to it by name (e.g. SSD alignment constants for "
            "services.RunHistoryService.AlignFilename). Repeatable. --extra-file is the old name."
        ),
    )
    reco_job.add_argument(
        "--extra-file-individual",
        type=Path,
        default=None,
        metavar="LIST",
        help=(
            "Per-job files: a text file with one line per job, in the order of the inputs, of name=url pairs\n"
            "(url '-' = none; /pnfs paths become xrootd URLs; '#' starts a comment). Each job copies only its own\n"
            "line's files (xrdcp, ifdh cp as fallback) into one directory outside its output, ${EXTRA_DIR};\n"
            "${EXTRA_<name>} is the first file of <name>. Both can be used in --fcl-override lines, e.g.\n"
            "'source.previousFile: \"${EXTRA_prev}\"' or 'source.SSDFilePrefix: \"${EXTRA_DIR}/\"'."
        ),
    )
    reco_job.add_argument(
        "--max-files-per-job",
        type=int,
        default=64,
        metavar="N",
        help="Cap on the files of one --extra-file-individual line (retry files included); a longer line is an error",
    )
    reco_job.add_argument(
        "--retry-if-log",
        default=None,
        metavar="PATTERN",
        help=(
            "If art's log matches this extended grep pattern (whatever art's exit code), copy the --retry-files\n"
            "files and run art once more; no match keeps art's exit code. Unpacking with SSDFromRun:\n"
            "'SSDNotSynced|no SSD file of run' (the unpacker then finds the run's other SSD files next to the subrun's own)"
        ),
    )
    reco_job.add_argument(
        "--retry-files",
        action="append",
        default=[],
        metavar="NAME",
        help="--extra-file-individual name whose files are copied only for the retry (not up front). Repeatable.",
    )
    reco_job.add_argument(
        "--fcl-override",
        action="append",
        default=[],
        metavar="LINE",
        help=(
            "FHiCL line appended to a staged copy of the config (later assignments win), e.g. "
            "'services.RunHistoryService.AlignFilename: \"align.txt\"'. Repeatable."
        ),
    )
    reco.set_defaults(handler=submit_reconstruction)

    return parser


def main() -> int:
    """CLI entrypoint returning process-style exit code."""
    parser = build_parser()
    args = parser.parse_args()
    if args.test and args.smoke_test:
        parser.error("Use only one of --test or --smoke-test")

    if args.output is None:
        if args.smoke_test:
            user = os.environ.get("USER", "unknown")
            smoke_defaults = {
                "gen": Path(f"{SCRATCH_USERS_ROOT}/{user}/testSimulation"),
                "reco": Path(f"{SCRATCH_USERS_ROOT}/{user}/testReconstruction"),
            }
            args.output = smoke_defaults[args.mode]
            info(f"Using smoke-test output directory: {args.output}")
        else:
            parser.error(
                "--output is required for non-smoke submissions. "
                "Use /pnfs/emphatic/scratch/users/<user>/... (preferred, short-lived) "
                "or /pnfs/emphatic/persistent/users/<user>/... (long-lived)."
            )

    output_str = str(args.output)
    if output_str.startswith(f"{PERSISTENT_USERS_ROOT}/"):
        warn(
            "Writing to persistent storage. Scratch is preferred for active production work; "
            "copy only datasets you want to keep into persistent."
        )

    if args.build_system == "ups" and (args.spack_dev_area or args.spack_package):
        parser.error("--spack-dev-area and --spack-package need --build-system spack")

    if args.payload_tarball is None and args.build_system == "ups":
        if args.code_dir is None:
            code_dir_env = os.environ.get(CODE_DIR_ENV)
            if not code_dir_env:
                parser.error(
                    f"Pass --payload-tarball, or pass --code-dir, or set {CODE_DIR_ENV}"
                )
            args.code_dir = Path(code_dir_env)

        if args.build_dir is None:
            build_dir_env = os.environ.get(BUILD_DIR_ENV)
            if not build_dir_env:
                parser.error(
                    f"Pass --payload-tarball, or pass --build-dir, or set {BUILD_DIR_ENV}"
                )
            args.build_dir = Path(build_dir_env)

    consolidate_debug_modes(args)

    if args.print_env:
        print_env(args)
    if args.mode == "reco" and not args.stdin and not args.inputs:
        warn("No reconstruction inputs passed; use --stdin or provide file paths")

    try:
        args.handler(args)
    except SubmissionError as exc:
        print(f"ERROR: {exc}")
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
