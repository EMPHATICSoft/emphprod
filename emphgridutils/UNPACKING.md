# Unpacking raw data on the grid with `submit_emph_art.py reco`

The unpacker (`RawDataUnpacker`, `daq2rawdigit_job.fcl`) needs more than its input file: the merged SSD file of the
subrun, the raw files of the neighbouring subruns (misfiled TRB3 data), and sometimes the other SSD files of the run.
These are per-job files. `reco` mode ships them with the options below; everything else (one input file per job,
payload, output, resources, `--dry-run`, `--smoke-test`) works as for any reconstruction job.

## Before submitting
- **Shell:** AL9 gpvm, with `jobsub_submit` on the path, a Kerberos ticket (`kinit`) and a token
  (`htgettoken -a htvaultprod.fnal.gov -i emphatic`).
- **Payload:** a tarball with `emphaticsoft/` (clean checkout of the unpacker commit) and `build/` at the top, the
  layout `worker_setup.sh.template` expects (`--payload-tarball`).
- **Config:** that commit's `RawDataUnpacker/daq2rawdigit_job.fcl` (`SSDFromRun: true` by default there).
- **Inputs on PNFS:** grid workers cannot read `/exp`. Copy the raw files, their neighbours and the merged SSD files
  to PNFS with `ifdh cp` first.
- **Two lists, one line per job, same order:** the raw files (the submission's stdin) and the per-job files
  (`--extra-file-individual`, format below). A script that writes them from a subrun list is not part of emphprod yet.

## Options

| Option | What it does |
|---|---|
| `--extra-file-all PATH` | Ships the same file with every job into the job directory (old name `--extra-file`). Repeatable. |
| `--extra-file-individual LIST` | Per-job files: one line per job, in the order of the inputs, of `name=url` pairs. Each job copies only its own line's files (`xrdcp`, `ifdh cp` as fallback) into one directory outside its output, `${EXTRA_DIR}`; `${EXTRA_<name>}` is the first file of `<name>`. `-` means no file. `/pnfs` paths become xrootd URLs; `#` starts a comment. |
| `--max-files-per-job N` | Cap on the files of one line (default 64, retry files included). A longer line stops the submission, so a list mistake cannot copy a whole run into every job. |
| `--fcl-override LINE` | FHiCL line appended to a staged copy of the config. `${EXTRA_DIR}` and `${EXTRA_<name>}` in it are filled in on the worker. Repeatable. |
| `--retry-if-log PATTERN` | If art's log matches this extended grep pattern (whatever art's exit code), the `--retry-files` files are copied and art runs once more; the first log is kept as `art_try1.log` and `retry.txt` is written. No match keeps art's exit code. |
| `--retry-files NAME` | `--extra-file-individual` name whose files are copied only for the retry. Repeatable. |

## Per-job file list

`unpack_files.txt`, one line per raw file in `raw_files.txt`, same order:
```
prev=/pnfs/.../emdaq_otsdaq_rootOutput_r1022_s15_..._1.art next=/pnfs/.../emdaq_otsdaq_rootOutput_r1022_s17_..._1.art ssd=/pnfs/.../Run1022_16.dat ssdrun=/pnfs/.../Run1022_1.dat ssdrun=/pnfs/.../Run1022_2.dat ...
prev=- next=/pnfs/.../emdaq_otsdaq_rootOutput_r1023_s3_..._1.art ssd=- ssdrun=/pnfs/.../Run1023_1.dat
```
- `prev` / `next`: raw file of subrun −1 / +1 (`-` if none).
- `ssd`: the subrun's own merged SSD file (`-` if it has none).
- `ssdrun`: the run's other SSD files, copied only for the retry. Keep a line under the 64-file cap (e.g. the 60
  nearest by subrun number).

## Submitting

Run in an empty folder: the script writes `staging_dir/` there. Check first with `--dry-run --print-jobsub`.
```
python3 <emphprod>/emphgridutils/bin/submit_emph_art.py reco \
    <emphaticsoft>/RawDataUnpacker/daq2rawdigit_job.fcl --stdin \
    --output /pnfs/emphatic/scratch/users/$USER/<area>/<tag> \
    --outfile emphdata.artdaq.root \
    --payload-tarball <payload>.tar.gz \
    --memory 4GB --disk 6GB --cpu 1 \
    --extra-file-individual unpack_files.txt \
    --fcl-override 'source.previousFile: "${EXTRA_prev}"' \
    --fcl-override 'source.nextFile: "${EXTRA_next}"' \
    --fcl-override 'source.SSDFilePrefix: "${EXTRA_DIR}/"' \
    --retry-if-log 'SSDNotSynced|no SSD file of run' --retry-files ssdrun \
    < raw_files.txt 2>&1 | tee submit.log
```
- **Quotes:** single quotes on the `--fcl-override` lines, so `${EXTRA_*}` are filled in on the worker, not by the
  submitting shell.
- **Resources:** one unpack peaks at ~1.8 GB of memory; the own and neighbouring raw files take ~0.3 GB of disk.
- **Output:** a new `--output` folder per submission (a new tag for a resubmission).
- **Check it was submitted:** `grep -E "submitted to cluster [0-9]+" submit.log`. The script exits 0 even when the
  vault credential step (`condor_vault_storer`) fails and nothing was submitted; then wait ~30 s and submit again.

## What happens in a job
1. The raw file is the job's input; `prev`, `next` and `ssd` are copied to `${EXTRA_DIR}`.
2. art runs. Most subruns sync and the job ends there; `ssdrun` is never copied.
3. If the SSDs did not sync (`SSDNotSynced`), or the subrun has no SSD file of its own (`no SSD file of run`: the
   unpacker stops rather than unpack without SSD data), the run's SSD files are copied next to the subrun's and art runs
   again. With `SSDFromRun: true` the unpacker then takes the spill's SSD events from the run's SSD stream by time and
   sets the `SSDFromRun` sync flag.

This matters for misnumbered SSD files (low-rate Phase 1b runs 1013-1024: one spill over several SSD files, or the whole
run in one file). Elsewhere the retry never happens and the jobs copy what they always did.

## Outputs and checks
- **Per job,** `<output>/job_<N>/` (N = line N+1 of `raw_files.txt`): `emphdata.artdaq.root`,
  `daq2root_<run>_<subrun>.root`, `art.log`, `job_config.fcl`; after a retry also `art_try1.log` and `retry.txt`.
- **Naming:** the art file name carries no run or subrun. Map `job_<N>` to its raw file through `raw_files.txt` when
  copying the outputs into a run/subrun layout.
- **Progress:** `jobsub_q -G emphatic --user $USER`; a job is finished when its `art.log` is on PNFS.
- **Per job in `art.log`:** the `Sync status` line (flags, data lost or not), `Coverage`, `EventSync:`, and art's
  exit status.

## Production-size batches: `grid_unpack/unpack.sh`

`emphproduction/scripts/grid_unpack/unpack.sh` runs this route for a whole production: it writes the per-job lists from
a subrun list, stages the inputs to PNFS, submits, monitors (sync-flag tallies, alarms), and collects the art and
daq2root files into the production layout `<dest>/<run>/`. See its [README](../emphproduction/scripts/grid_unpack/README.md).

## Unpacking without the grid: `batch_unpack.sh`

`emphproduction/scripts/batch_unpack.sh RUN [SUBRUN]` reads `/exp` directly, one subrun after another, with no per-job
lists and no SSD-from-run retry. Locations come from the environment:
- `SSD_DIR`: the merged SSD files (`Run<RUN>_<SUBRUN>.dat`); `{RUN}` is replaced by the run number for per-run folders.
  Default (both phases): `/exp/emph/data/production/prod7.04/ssdMerged/{RUN}`, merged with the fixed `SSD_FERMerger`.
- `RAW_DIR`: the raw files (defaults: the June2022 / Mar2023 `OutputData` folders).
- `OUTPUT_DIR`, `EMPHATIC_SOFT`, `TAG`: output folder, emphaticsoft checkout, tag in the output names.
```
SSD_DIR=<merged SSD folder> OUTPUT_DIR=<output folder> EMPHATIC_SOFT=<emphaticsoft> sh batch_unpack.sh 2160 10
```

## Sync quality in the output

The unpacker writes `emph::dq::SyncQuality` per subrun and `emph::dq::EventSync` per event (`DataQuality/SyncQuality.h`
in emphaticsoft): which readouts were not synced (data not placed), which have low coverage (data not recorded), and per
event the cause bits, the SSD frame's offset from the trigger, the gaps to the neighbouring triggers and the detectors
with no entry in that event. CAFMaker copies a spill summary into the CAF header (`SRHeader`: `hassyncinfo`,
`synccomplete`, `syncflags`, `notsynceddets`, `syncdegradeddets`) and the per-event masks into `SREventQual`.
