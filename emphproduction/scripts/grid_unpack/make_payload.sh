#!/bin/bash
# make_payload.sh: payload tarball for the unpack jobs: an emphaticsoft checkout (PRODSRC) and its build (PRODBUILD), as
# emphaticsoft/ and build/ at the top of the tarball (where emphgridutils' worker_setup.sh.template looks). .git and object
# files left out. Stops on uncommitted code changes (alignment constants in ConstBase/Align are accepted and listed), if the
# checkout lacks the time-sync unpacker (DataQuality/SyncQuality.h), or if the build changes while tarring.
# Usage (AL9 gpvm shell): PRODSRC=<checkout> [PRODBUILD=<build>] [PAYLOAD=<path>.tar.gz] bash make_payload.sh
# Output: PAYLOAD (default WORK/payload.tar.gz) and <PAYLOAD without .tar.gz>.info (source, git describe, build, OUTTAG).
# A second payload for tests: give it its own PAYLOAD, so the production payload is never replaced.
renice -n 19 -p $$ > /dev/null
WORK=${WORK:-/exp/emph/data/users/${USER}/grid_unpack}; mkdir -p "${WORK}" || exit 1
UPAYLOAD=${PAYLOAD:-${WORK}/payload.tar.gz}; PINFO=${UPAYLOAD%.tar.gz}.info
stamp() { date '+%F %T %Z'; }
need_file() { local f; for f; do [ -s "${f}" ] || { echo "Missing ${f}"; exit 1; }; done; }
[ -n "${PRODSRC:-}" ] || { echo "set PRODSRC=<emphaticsoft checkout>"; exit 1; }
src=$(readlink -f "${PRODSRC}")
need_file "${src}/setup/setup_emphatic.sh" "${src}/setup/setup_for_grid.sh" "${src}/RawDataUnpacker/daq2rawdigit_job.fcl"
[ -s "${src}/DataQuality/SyncQuality.h" ] || { echo "${src}: no DataQuality/SyncQuality.h: needs the time-sync unpacker (v07.04.00 or later)"; exit 1; }
have=$(git -C "${src}" describe --tags 2> /dev/null); [ -n "${have}" ] || have=$(git -C "${src}" rev-parse --short HEAD)
OUTTAG=${OUTTAG:-${have}}
# uncommitted changes: only alignment constants (ConstBase/Align, not read by the unpacker) are accepted, and listed
git -C "${src}" diff --quiet HEAD -- . ':(exclude)ConstBase/Align' || { echo "${src} has uncommitted code changes: not committed code"; git -C "${src}" status --short --untracked-files=no; exit 1; }
dirty=$(git -C "${src}" status --short --untracked-files=no -- ConstBase/Align)
[ -z "${dirty}" ] || echo "note: uncommitted alignment constants (not used by the unpacker), packed as they are: ${dirty//$'\n'/; }"
bld=${PRODBUILD:-}
if [ -z "${bld}" ]; then
	for c in "$(dirname "${src}")"/* "${src}"/*; do
		[ -f "${c}/CMakeCache.txt" ] || continue
		home=$(sed -n 's/^CMAKE_HOME_DIRECTORY:INTERNAL=//p' "${c}/CMakeCache.txt")
		[ -n "${home}" ] && [ "$(readlink -f "${home}")" = "${src}" ] && { bld=${c}; break; }
	done
fi
[ -n "${bld}" ] || { echo "no build of ${src} found next to or inside it: set PRODBUILD=<build dir>"; exit 1; }
bld=$(readlink -f "${bld}")
need_file "${bld}/CMakeCache.txt"
find "${bld}" -name '*RawDataUnpacker*source*.so' | grep -q . || { echo "${bld}: no RawDataUnpacker source library (not built?)"; exit 1; }
newest() { find "${bld}" -name '*.so' -printf '%T@ %p\n' | sort -n | tail -1; }
before=$(newest)
sb=$(basename "${src}"); bb=$(basename "${bld}")
excl=(); [[ ${bld} == "${src}"/* ]] && excl=(--exclude="${sb}/${bld#"${src}"/}")   # build inside the source tree: tar it once, as build/
echo "$(stamp) writing ${UPAYLOAD}: ${src} (${have}) as emphaticsoft/, ${bld} as build/; outputs tagged ${OUTTAG}"
# two tar calls: tar applies every --transform to every member, so with equal basenames of source and build one call
# would rename the build to emphaticsoft/ too
rm -f "${UPAYLOAD}.tar"
tar -cf "${UPAYLOAD}.tar" --exclude=.git --exclude='*.o' "${excl[@]}" \
	--transform="s,^${sb}\(/\|\$\),emphaticsoft\1," -C "$(dirname "${src}")" "${sb}" \
	&& tar -rf "${UPAYLOAD}.tar" --exclude=.git --exclude='*.o' \
	--transform="s,^${bb}\(/\|\$\),build\1," -C "$(dirname "${bld}")" "${bb}" \
	&& gzip -c "${UPAYLOAD}.tar" > "${UPAYLOAD}.tmp" && rm -f "${UPAYLOAD}.tar" \
	|| { rm -f "${UPAYLOAD}.tmp" "${UPAYLOAD}.tar"; echo "tar FAILED"; exit 1; }
[ "$(newest)" = "${before}" ] || { rm -f "${UPAYLOAD}.tmp"; echo "the build changed while tarring: rerun later"; exit 1; }
tar -tzf "${UPAYLOAD}.tmp" | grep -q '^emphaticsoft/setup/setup_emphatic.sh$' && tar -tzf "${UPAYLOAD}.tmp" | grep -q '^build/CMakeCache.txt$' \
	|| { rm -f "${UPAYLOAD}.tmp"; echo "tarball layout wrong (need emphaticsoft/setup/ and build/CMakeCache.txt)"; exit 1; }
mv "${UPAYLOAD}.tmp" "${UPAYLOAD}"
{
	echo "made $(stamp)"
	echo "source ${src} ${have} $(git -C "${src}" rev-parse --short HEAD)${dirty:+ + uncommitted ConstBase/Align}"
	echo "outtag ${OUTTAG}"
	echo "build ${bld} newest_so $(date -d "@${before%% *}" '+%F %T')"
} > "${PINFO}"
cat "${PINFO}"
echo "$(stamp) done: ${UPAYLOAD} ($(du -h "${UPAYLOAD}" | cut -f1))"
