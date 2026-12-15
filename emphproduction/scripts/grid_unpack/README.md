# Grid unpack: `unpack.sh`

Production-size raw-data unpack on the grid, one job per subrun, with the time-sync `RawDataUnpacker` (emphaticsoft
v07.04.00 or later). It wraps `submit_emph_art.py reco` (see [`emphgridutils/UNPACKING.md`](../../../emphgridutils/UNPACKING.md))
with the steps around it: input lists, staging to PNFS, submission, monitoring and collection into the production layout.
prod7.04 (18 411 subruns, Phase 1b + 1c) was made with it.

Everything runs in the AL9 gpvm shell with `kinit` and a token (`htgettoken -a htvaultprod.fnal.gov -i emphatic`).
Each call is one process (copies go through one SL7 apptainer with `ifdh`), so it scales to a full production on a
shared gpvm.

## Before the first batch

1. **Code and build.** Check out the emphaticsoft tag to unpack with and build it as usual (SL7 container,
   `setup_for_development`, `buildtool`). The build must be of the same, committed checkout.
2. **Payload** (once per code version):
   ```
   PRODSRC=<emphaticsoft checkout> PRODBUILD=<its build> bash make_payload.sh
   ```
   Writes `WORK/payload.tar.gz` and `WORK/payload.info` (source, `git describe`, build). It refuses uncommitted code
   (alignment constants in `ConstBase/Align` are accepted and listed), a checkout without the time-sync unpacker, and a
   build that changes while it is being packed.
3. **Subrun list:** one subrun per line, `<run> <subrun>` or `<run>_<subrun>`; other lines are ignored. Runs below 2000
   are Phase 1b, 2000-2999 Phase 1c.

## One batch

```
export PRODSRC=<emphaticsoft checkout of the payload>
bash unpack.sh lists <tag> <subrun list>     # WORK/lists/<tag>.{raw,extra,stage,skipped}
bash unpack.sh stage <tag>                   # inputs -> PNFS UNPACK_PNFS/in/
bash unpack.sh submit <tag>                  # one job per subrun -> UNPACK_PNFS/out/<tag>/job_<N>/
bash unpack.sh monitor <tag>                 # optional, separate shell: WORK/out/<tag>/monitor.{txt,tsv}
MAXH=24 bash unpack.sh wait <tag>
bash unpack.sh collect <tag>                 # logs -> WORK/out/<tag>/job_<N>/ + summary.txt
OUTTAG=v07.04.00 bash unpack.sh collectart <tag> <dest>   # art + daq2root files -> <dest>/<run>/
```

- `<tag>` names the batch; `submit` refuses a tag whose PNFS output folder exists (a resubmit gets a new tag).
- `lists` skips subruns without a raw file or outside Phase 1b/1c and says why (`<tag>.skipped`).
- Runs without merged SSD data: `NOSSD=1 bash unpack.sh submit <tag>` (adds `source.readSSDData: false`; V1720 + TRB3 only).
- Dry run: `DRY=1` writes the lists and pairs files and prints the jobsub command; nothing is submitted or copied.
- Run long steps (`stage`, `wait`, `monitor`, `collectart`) on a gpvm that keeps them alive (e.g. under `screen`).

## What a job gets and does

Per subrun, `lists` writes one line of `<tag>.raw` (the raw art file on PNFS) and one of `<tag>.extra`:

| name | file |
|---|---|
| `prev`, `next` | raw art file of subrun −1 / +1 (TRB3 data filed in a neighbouring subrun) |
| `ssd` | the subrun's merged SSD file `Run<R>_<S>.dat` |
| `ssdrun` | the run's other merged SSD files, nearest NRUN (60) by subrun number; copied only for a retry |

The job runs `RawDataUnpacker/daq2rawdigit_job.fcl` of `PRODSRC` with `previousFile`, `nextFile` and `SSDFilePrefix`
set to these files. If art's log says `SSDNotSynced` or `no SSD file of run`, the job copies the `ssdrun` files and
runs once more (the unpacker then takes the spill's SSD events from the run's SSD stream, sync flag `SSDFromRun`);
the first log is kept as `art_try1.log`, and `retry.txt` is written.

## Outputs

- PNFS `UNPACK_PNFS/out/<tag>/job_<N>/` (N = line N+1 of `<tag>.raw`): `emphdata.artdaq.root`,
  `daq2root_<R>_<S4>.root`, `art.log`, `job_config.fcl`; on a retry also `art_try1.log`, `retry.txt`.
- `collectart <tag> <dest>`: `<dest>/<R>/emphdata_<OUTTAG>_r<R>_s<S4>.artdaq.root` and `<dest>/<R>/daq2root_<R>_<S4>.root`,
  the layout of the official `artdaq/<run>/` folders. Copies go to `<name>.part` and are renamed after a size check;
  existing files are never overwritten, so a rerun tag can collect into the same `<dest>`. Exit 1 if a job has no art
  file or no daq2root file.
- `collect`: `WORK/out/<tag>/summary.txt`, one block per job (sync status, SSD-from-run, coverage, EventSync line, exit).
- `monitor`: `WORK/out/<tag>/monitor.txt` (counts, sync-flag tallies, bad jobs) and `monitor.tsv` (one row per job),
  refreshed every MON_EVERY s (600). After MON_MIN (50) finished jobs it writes `ALARM:` lines when a share passes its
  limit: botched jobs 2 %, `SSDNotSynced` 2 %, `BoardDropped` 2 %, `SeedFailed` 2 %, `CAENResetUnpinned` 1 %,
  `TRB3Missing` 3 %, SSD-from-run retries 5 %. An alarm means: look at the batch before submitting the next one.

## Settings

| variable | default | meaning |
|---|---|---|
| `PRODSRC` | (required for `submit`, `make_payload.sh`) | emphaticsoft checkout of the payload |
| `PRODBUILD` | build found next to / inside `PRODSRC` | its build (`make_payload.sh`) |
| `PAYLOAD` | `WORK/payload.tar.gz` | payload tarball |
| `WORK` | `/exp/emph/data/users/$USER/grid_unpack` | lists, job records, logs |
| `UNPACK_PNFS` | `/pnfs/emphatic/scratch/users/$USER/grid_unpack` | `in/` staged inputs, `out/<tag>/` job outputs |
| `RAW1B`, `RAW1C` | `/exp/emph/data/raw/June2022/OutputData`, `/exp/emph/data/raw/Mar2023/OutputData` | raw art files |
| `SSD1B`, `SSD1C` | `/exp/emph/data/production/prod7.04/ssdMerged/{RUN}` | merged SSD files (fixed `SSD_FERMerger`); `{RUN}` = run number |
| `OUTTAG` | `<tag>` | name tag in the collected art files |
| `NOSSD` | 0 | 1: `source.readSSDData: false` |
| `PAIRS_PAR` | 1 | `ifdh` batches copied at once |
| `MEMORY`, `DISK` | 4GB, 6GB | per job (one unpack peaks at ~1.8 GB; inputs ~0.3 GB) |
| `NRUN` | 60 | `ssdrun` files per job (keeps a job under the 64-file cap) |
| `SUBMIT_TRIES` | 4 | submissions tried when the vault credential step fails |
| `MAXH` | 6 (`wait`), 30 (`monitor`) | hours before giving up |
| `EMPHPROD` | this checkout | emphprod with `submit_emph_art.py` |

## Notes

- `submit_emph_art.py` exits 0 even when the vault credential step (`condor_vault_storer`) fails and nothing was
  submitted; `submit` therefore checks for a cluster number and retries only that failure (30 s apart).
- Grid workers cannot read `/exp`: every input is staged to PNFS first (`stage` skips files already there with the right
  size and replaces partial copies).
- `wait` exits 0 also when jobs are missing; `collectart` is the step that fails on missing outputs.
