#!/bin/sh
if [ ${#} -gt 2 ] || [ ${#} = 0 ]; then
	echo "Usage: \n${0} RUN SUBRUN\n${0} RUN"
	exit 1
fi

FCL=$(mktemp XXXX.fcl)
trap 'rm "$FCL"' EXIT

USER=${USER:=$(id -un)}
EMPHATIC_SOFT=${EMPHATIC_SOFT:=/exp/emph/app/users/${USER}/emphaticsoft}
OUTPUT_DIR=${OUTPUT_DIR:="/exp/emph/data/users/${USER}"}
TAG=${TAG:=$(cd "${EMPHATIC_SOFT}" && git describe --exact-match --tags)}
[ -z ${TAG} ] && { echo "Error: unable to determine tag"; exit 1; }

# Input locations (environment, as above): RAW_DIR = raw DAQ files, SSD_DIR = merged SSD files (Run<RUN>_<SUBRUN>.dat);
# "{RUN}" in either is replaced by the run number (per-run folders). Phase 1c has no default SSD_DIR: the merge to use must be given.
RUN=${1}
case ${RUN} in
	[0-9][0-9][0-9])
		exit
		;;
	1[0-9][0-9][0-9])
		SUBRUN=${2}
		DATA_DIR=${RAW_DIR:-/exp/emph/data/raw/June2022/OutputData}
		[ -z "${SSD_DIR}" ] && SSD_DIR='/exp/emph/data/production/prod5/ssdMerged/{RUN}'
		;;
	2[0-9][0-9][0-9])
		SUBRUN=$(printf "%04.f" ${2})
		DATA_DIR=${RAW_DIR:-/exp/emph/data/raw/Mar2023/OutputData}
		[ -z "${SSD_DIR}" ] && { echo "Error: set SSD_DIR to the merged SSD files of run ${RUN} (Run<RUN>_<SUBRUN>.dat; {RUN} = run number)"; exit 1; }
		;;
esac
DATA_DIR=$(echo "${DATA_DIR}" | sed "s|{RUN}|${RUN}|g")
SSD_DIR=$(echo "${SSD_DIR}" | sed "s|{RUN}|${RUN}|g")
[ -d "${SSD_DIR}" ] || { echo "Error: SSD_DIR ${SSD_DIR} not found"; exit 1; }

# The DAQ files a spill's TRB3 data one subrun early after beamless spills: RawDataUnpacker takes them from the
# neighbouring subrun files (previousFile/nextFile) when its own don't sync
pad() { # subrun as in the file names: 4 digits for 2xxx runs
	n=$(echo "${1}" | sed 's/^0*//')
	case ${RUN} in
		2[0-9][0-9][0-9]) printf "%04d" ${n:-0};;
		*) echo ${n:-0};;
	esac
}
neighbour() { # neighbour <subrun> <offset>: raw file of subrun + offset, or nothing
	n=$(echo "${1}" | sed 's/^0*//'); n=$(( ${n:-0} + ${2} ))
	[ ${n} -lt 1 ] && return
	ls ${DATA_DIR}/emdaq_otsdaq_rootOutput_r${RUN}_s$(pad ${n})_* 2> /dev/null | head -1
}
OUTPUT_DIR="${OUTPUT_DIR}/${RUN}"
if [ ${#} = 2 ]; then
	[ -z "$(ls ${DATA_DIR}/emdaq_otsdaq_rootOutput_r${RUN}_s${SUBRUN}_*)" ] && { exit 1; }
	mkdir -p ${OUTPUT_DIR}
	for file in ${DATA_DIR}/emdaq_otsdaq_rootOutput_r${RUN}_s${SUBRUN}_*; do
		LOG=$(mktemp "XXXX.log")
		PREV=$(neighbour ${SUBRUN} -1); NEXT=$(neighbour ${SUBRUN} 1)
		sed -e "s|fileNames: .*|fileNames: [\"${file}\"]\n  previousFile: \"${PREV}\"\n  nextFile: \"${NEXT}\"|" -e "s|SSDFilePrefix: .*|SSDFilePrefix: \"${SSD_DIR}/\"|" "${EMPHATIC_SOFT}/RawDataUnpacker/daq2rawdigit_job.fcl" > "${FCL}"
		nice -n 20 art -c "${FCL}" -o "${OUTPUT_DIR}/emphdata_${TAG}_r${RUN}_s${SUBRUN}.artdaq.root" | tee --append "${LOG}"
	done
	SUBRUN=$(printf "%04.f" ${2})
	mv "daq2root_${RUN}_${SUBRUN}.root" "${OUTPUT_DIR}/"
	mv "${LOG}" "${OUTPUT_DIR}/${TAG}_r${RUN}_s${SUBRUN}.${LOG}"
elif [ ${#} = 1 ]; then
	[ -z "$(ls ${DATA_DIR}/emdaq_otsdaq_rootOutput_r${RUN}_s*_*)" ] && { exit 1; }
	mkdir -p ${OUTPUT_DIR}
	for file in ${DATA_DIR}/emdaq_otsdaq_rootOutput_r${RUN}_s*_*; do
		SUBRUN=${file##*_s}; SUBRUN=${SUBRUN%%_*}
		LOG=$(mktemp "XXXX.log")
		PREV=$(neighbour ${SUBRUN} -1); NEXT=$(neighbour ${SUBRUN} 1)
		sed -e "s|fileNames: .*|fileNames: [\"${file}\"]\n  previousFile: \"${PREV}\"\n  nextFile: \"${NEXT}\"|" -e "s|SSDFilePrefix: .*|SSDFilePrefix: \"${SSD_DIR}/\"|" "${EMPHATIC_SOFT}/RawDataUnpacker/daq2rawdigit_job.fcl" > "${FCL}"
		nice -n 20 art -c "${FCL}" -o "${OUTPUT_DIR}/emphdata_${TAG}_r${RUN}_s${SUBRUN}.artdaq.root" | tee --append ${LOG}
		SUBRUN=$(printf "%04d" $(echo ${SUBRUN} | sed 's/^0*//'))
		mv "daq2root_${RUN}_${SUBRUN}.root" "${OUTPUT_DIR}/"
		mv "${LOG}" "${OUTPUT_DIR}/${TAG}_r${RUN}_s${SUBRUN}.${LOG}"
	done
else
	echo "Usage: ./${0} <RUN> [Optional: <SUBRUN>]"
	exit 1
fi
