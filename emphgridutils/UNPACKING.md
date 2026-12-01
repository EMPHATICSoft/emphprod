# Unpacking raw data on the grid with `submit_emph_art.py reco`

The unpacker (`RawDataUnpacker`, `daq2rawdigit_job.fcl`) needs more than its input file: the merged SSD file of the
subrun, the raw files of the neighbouring subruns (misfiled TRB3 data), and sometimes the other SSD files of the run.
These are per-job files. `reco` mode ships them with three options; everything else (one input file per job, payload,
output, resources, `--dry-run`, `--smoke-test`) works as for any reconstruction job.

## Options

| Option | What it does |
|---|---|
| `--extra-file-all PATH` | Ships the same file with every job into the job directory (old name `--extra-file`). Repeatable. |
| `--extra-file-individual LIST` | Per-job files: one line per job, in the order of the inputs, of `name=url` pairs. Each job copies only its own line's files (`xrdcp`, `ifdh cp` as fallback) into one directory outside its output, `${EXTRA_DIR}`; `${EXTRA_<name>}` is the first file of `<name>`. `-` means no file. `/pnfs` paths become xrootd URLs; `#` starts a comment. |
| `--max-files-per-job N` | Cap on the files of one line (default 64, retry files included). A longer line stops the submission, so a list mistake cannot copy a whole run into every job. |
| `--fcl-override LINE` | FHiCL line appended to a staged copy of the config. `${EXTRA_DIR}` and `${EXTRA_<name>}` in it are filled in on the worker. Repeatable. |
| `--retry-if-log PATTERN` | If art's log matches this extended grep pattern (whatever art's exit code), the `--retry-files` files are copied and art runs once more; the first log is kept as `art_try1.log` and `retry.txt` is written. No match keeps art's exit code. |
| `--retry-files NAME` | `--extra-file-individual` name whose files are copied only for the retry. Repeatable. |

## Example: unpacking with the SSD-from-run fallback

Per-job list `unpack_files.txt` (one line per input file, same order):
```
prev=/pnfs/.../emdaq_otsdaq_rootOutput_r1022_s15_..._1.art next=/pnfs/.../emdaq_otsdaq_rootOutput_r1022_s17_..._1.art ssd=/pnfs/.../Run1022_16.dat ssdrun=/pnfs/.../Run1022_1.dat ssdrun=/pnfs/.../Run1022_2.dat ...
prev=- next=/pnfs/.../emdaq_otsdaq_rootOutput_r1023_s3_..._1.art ssd=- ssdrun=/pnfs/.../Run1023_1.dat
```
`ssd` is the subrun's own merged SSD file (`-` if it has none), `ssdrun` the run's other SSD files.

```
python3 submit_emph_art.py reco daq2rawdigit_job.fcl --stdin --output /pnfs/emphatic/scratch/users/$USER/unpack \
    --outfile emphdata.artdaq.root --extra-file-individual unpack_files.txt \
    --fcl-override 'source.previousFile: "${EXTRA_prev}"' \
    --fcl-override 'source.nextFile: "${EXTRA_next}"' \
    --fcl-override 'source.SSDFilePrefix: "${EXTRA_DIR}/"' \
    --retry-if-log 'SSDNotSynced|no SSD file of run' --retry-files ssdrun < raw_files.txt
```

What happens in a job:
1. The raw file is the job's input; `prev`, `next` and `ssd` are copied to `${EXTRA_DIR}`.
2. art runs. Most subruns sync and the job ends there; `ssdrun` is never copied.
3. If the SSDs did not sync (`SSDNotSynced`), or the subrun has no SSD file of its own (`no SSD file of run`: the
   unpacker stops rather than unpack without SSD data), the run's SSD files are copied next to the subrun's and art runs
   again. With `SSDFromRun: true` (default in `daq2rawdigit_job.fcl`) the unpacker then takes the spill's SSD events
   from the run's SSD stream by time and sets the `SSDFromRun` sync flag.

This matters for misnumbered SSD files (low-rate Phase 1b runs 1013-1024: one spill over several SSD files, or the whole
run in one file). Elsewhere the retry never happens and the jobs copy what they always did.

## Sync quality in the output

The unpacker writes `emph::dq::SyncQuality` per subrun and `emph::dq::EventSync` per event (`DataQuality/SyncQuality.h`
in emphaticsoft): which readouts were not synced (data not placed), which have low coverage (data not recorded), and per
event the cause bits, the SSD frame's offset from the trigger, the gaps to the neighbouring triggers and the detectors
with no entry in that event.
