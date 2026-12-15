#!/bin/bash
# unpack.sh <mode> <tag> ...: raw-data unpack on the grid, one job per subrun (RawDataUnpacker with time sync,
# emphgridutils submit_emph_art.py reco). Run in the AL9 gpvm shell with kinit and a token
# (htgettoken -a htvaultprod.fnal.gov -i emphatic). One batch (= one tag):
#
#   unpack.sh lists <tag> <subrun file>   WORK/lists/<tag>.{raw,extra,stage,skipped}: raw file, neighbouring raw files
#                                         and merged SSD files of every subrun (lines "<run> <subrun>" or "<run>_<subrun>")
#   unpack.sh stage <tag>                 copy the inputs to PNFS (ifdh; skips files already there with the right size)
#   unpack.sh submit <tag>                one grid job per subrun -> PNFS out/<tag>/job_<N>/
#   unpack.sh wait <tag>                  until every job has art.log or the cluster left the queue (MAXH h, default 6)
#   unpack.sh monitor <tag>               follow a running batch: WORK/out/<tag>/monitor.{txt,tsv}, ALARM lines
#   unpack.sh collect <tag>               job logs -> WORK/out/<tag>/job_<N>/ + summary.txt
#   unpack.sh collectart <tag> <dest>     art + daq2root files -> <dest>/<run>/ (emphdata_<OUTTAG>_r<R>_s<S4>.artdaq.root,
#                                         daq2root_<R>_<S4>.root); exit 1 if a job has no output
#
# Settings (environment; defaults in brackets). See README.md.
#   PRODSRC     emphaticsoft checkout the payload was made from (submit: its RawDataUnpacker/daq2rawdigit_job.fcl) [required]
#   PAYLOAD     payload tarball from make_payload.sh [WORK/payload.tar.gz]
#   WORK        local work area: lists, job records, logs [/exp/emph/data/users/$USER/grid_unpack]
#   UNPACK_PNFS PNFS area: in/ = staged inputs, out/<tag>/ = job outputs [/pnfs/emphatic/scratch/users/$USER/grid_unpack]
#   RAW1B RAW1C raw art folders [/exp/emph/data/raw/June2022/OutputData, /exp/emph/data/raw/Mar2023/OutputData]
#   SSD1B SSD1C merged SSD folders, {RUN} = run number [/exp/emph/data/production/prod7.04/ssdMerged/{RUN}]
#   NOSSD=1     submit with source.readSSDData false (V1720 + TRB3 only, for runs without SSD data)
#   OUTTAG      name tag of the collected art files [<tag>]
#   PAIRS_PAR   ifdh batches copied at once [1]; MEMORY [4GB], DISK [6GB], SUBMIT_TRIES [4], NRUN [60]
#   DRY=1       write lists / pairs files and the jobsub command, submit and copy nothing
#   EMPHPROD    emphprod checkout with submit_emph_art.py [the one holding this script]
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
renice -n 19 -p $$ > /dev/null   # shared gpvms: everything at nice 19
export WORK=${WORK:-/exp/emph/data/users/${USER}/grid_unpack}
export UNPACK_PNFS=${UNPACK_PNFS:-/pnfs/emphatic/scratch/users/${USER}/grid_unpack}
export UPSTAGE=${UNPACK_PNFS}/in OUTU=${UNPACK_PNFS}/out
export RAW1B=${RAW1B:-/exp/emph/data/raw/June2022/OutputData} RAW1C=${RAW1C:-/exp/emph/data/raw/Mar2023/OutputData}
ssd_default='/exp/emph/data/production/prod7.04/ssdMerged/{RUN}'   # {RUN} = run number, filled in per subrun
export SSD1B=${SSD1B:-${ssd_default}} SSD1C=${SSD1C:-${ssd_default}}
export IFDH_PROXY_ENABLE=${IFDH_PROXY_ENABLE:-0} IFDH_TOKEN_ENABLE=${IFDH_TOKEN_ENABLE:-1}
PAYLOAD=${PAYLOAD:-${WORK}/payload.tar.gz}; PINFO=${PAYLOAD%.tar.gz}.info
EMPHPROD=${EMPHPROD:-$(cd "${here}/../../.." && pwd)}
stamp() { date '+%F %T %Z'; }
need_file() { local f; for f; do [ -s "${f}" ] || { echo "Missing ${f}"; exit 1; }; done; }

mode=${1:?usage: unpack.sh lists|stage|submit|wait|monitor|collect|collectart <tag> ...}
mkdir -p "${WORK}" || exit 1
if [ "${mode}" != submit ] && [ "${mode}" != wait ]; then
	exec python3 "${here}/unpack.py" "$@"
fi
tag=${2:?tag}
L=${WORK}/lists; jd=${WORK}/jobs/${tag}; out=${OUTU}/${tag}
need_file "${L}/${tag}.raw" "${L}/${tag}.extra"
nj=$(wc -l < "${L}/${tag}.raw")

if [ "${mode}" = submit ]; then
	command -v jobsub_submit > /dev/null || { echo "jobsub_submit not found: run this in the AL9 gpvm shell"; exit 1; }
	[ -n "${PRODSRC:-}" ] || { echo "set PRODSRC=<emphaticsoft checkout of the payload>"; exit 1; }
	fcl=${PRODSRC}/RawDataUnpacker/daq2rawdigit_job.fcl
	need_file "${EMPHPROD}/emphgridutils/bin/submit_emph_art.py" "${PAYLOAD}" "${fcl}"
	[ -e "${out}" ] && { echo "${out} exists: use a new tag"; exit 1; }
	mkdir -p "${jd}" && cd "${jd}" || exit 1   # submit_emph_art.py writes its staging_dir/ in the current folder
	cmd=(python3 "${EMPHPROD}/emphgridutils/bin/submit_emph_art.py" reco "${fcl}" --stdin
		--output "${out}" --outfile emphdata.artdaq.root --payload-tarball "${PAYLOAD}"
		--memory "${MEMORY:-4GB}" --disk "${DISK:-6GB}" --cpu 1
		--extra-file-individual "${L}/${tag}.extra"
		--fcl-override 'source.previousFile: "${EXTRA_prev}"'
		--fcl-override 'source.nextFile: "${EXTRA_next}"'
		--fcl-override 'source.SSDFilePrefix: "${EXTRA_DIR}/"'
		--retry-if-log 'SSDNotSynced|no SSD file of run' --retry-files ssdrun)
	[ "${NOSSD:-0}" = 1 ] && cmd+=(--fcl-override 'source.readSSDData: false')
	[ "${DRY:-0}" = 1 ] && cmd+=(--dry-run --print-jobsub)
	pl=$(sed -n 2p "${PINFO}" 2> /dev/null)
	echo "$(stamp) ${tag}: ${nj} jobs -> ${out} (payload ${pl:-no ${PINFO}}; emphprod $(git -C "${EMPHPROD}" rev-parse --short HEAD 2> /dev/null)$( [ "${NOSSD:-0}" = 1 ] && echo '; NOSSD: readSSDData false'))"
	# The vault credential step (condor_vault_storer) fails now and then, and nothing is submitted; submit_emph_art.py
	# still exits 0. Success = a cluster number in the log; only that failure is retried.
	cluster=
	for ((try = 1; try <= ${SUBMIT_TRIES:-4}; ++try)); do
		"${cmd[@]}" < "${L}/${tag}.raw" 2>&1 | tee "${jd}/submit.log"
		[ "${DRY:-0}" = 1 ] && { echo "DRY=1: not submitted"; exit 0; }
		cluster=$(grep -oE "submitted to cluster [0-9]+" "${jd}/submit.log" | grep -oE "[0-9]+$")
		[ -n "${cluster}" ] && break
		grep -q "condor_vault_storer" "${jd}/submit.log" || break
		cp "${jd}/submit.log" "${jd}/submit.try${try}.log"
		[ "${try}" -lt "${SUBMIT_TRIES:-4}" ] && { echo "$(stamp) submit try ${try}: vault credential step failed, retrying in 30 s"; sleep 30; }
	done
	[ -n "${cluster}" ] || { rmdir "${out}" 2> /dev/null; echo "$(stamp) submission FAILED: no cluster number (kinit; htgettoken -a htvaultprod.fnal.gov -i emphatic)"; exit 1; }
	printf 'tag %s\nnjobs %s\npnfs %s\ncluster %s\npayload %s\nemphprod %s\nnossd %s\nsubmitted %s\n' "${tag}" "${nj}" "${out}" "${cluster}" \
		"${pl}" "$(git -C "${EMPHPROD}" rev-parse --short HEAD 2> /dev/null)" "${NOSSD:-0}" "$(stamp)" > "${jd}/info"
	echo "$(stamp) submitted cluster ${cluster}"
else   # wait
	need_file "${jd}/info"
	cluster=$(awk '$1 == "cluster" {print $2}' "${jd}/info")
	gone=0
	for ((t = 0; t <= ${MAXH:-6} * 12; ++t)); do
		n=$(find "${out}" -mindepth 2 -maxdepth 2 -name art.log 2> /dev/null | wc -l)
		if qout=$(jobsub_q -G emphatic --user "${USER}" 2> /dev/null); then q=$(grep -c "^${cluster}\." <<< "${qout}"); else q=unknown; fi   # jobsub_q failing (token) is not "gone"
		echo "$(stamp) ${tag}: ${n} of ${nj} jobs with art.log on PNFS; ${q} in the queue (cluster ${cluster})"
		[ "${n}" -ge "${nj}" ] && exit 0
		if [ "${q}" = 0 ]; then gone=$((gone + 1)); [ "${gone}" -ge 2 ] && { echo "$(stamp) cluster ${cluster} left the queue; ${n} of ${nj} jobs have art.log"; exit 0; }; else gone=0; fi
		sleep 300
	done
	echo "$(stamp) ${tag}: gave up waiting after ${MAXH:-6} h"
fi
