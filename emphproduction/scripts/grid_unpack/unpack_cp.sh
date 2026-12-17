#!/bin/bash
# unpack_cp.sh <pairs file>: the copier of unpack.py. Copies "src dest" pairs (full destination paths, folders already made)
# with `ifdh cp -f` in batches of BATCH (50) inside ONE SL7 apptainer with ifdhc pinned to v2_8_1 (IFDHC_VERSION), so a
# production's ~40 000 copies do not start one container or ifdh per file. Never overwrites: pairs whose dest exists are
# dropped before copying. The caller (unpack.py) checks sizes afterwards.
# PAIRS_PAR=N (default 1): N batches at once (xargs -P inside the one apptainer).
# Exit 0 = every batch's ifdh call succeeded.
set -u
pf=${1:?usage: unpack_cp.sh <pairs file>}; [ -r "${pf}" ] || { echo "unpack_cp.sh: cannot read ${pf}"; exit 1; }
BATCH=${BATCH:-50}; PAIRS_PAR=${PAIRS_PAR:-1}; SELF=$(readlink -f "${BASH_SOURCE[0]}")
export IFDH_PROXY_ENABLE=${IFDH_PROXY_ENABLE:-0} IFDH_TOKEN_ENABLE=${IFDH_TOKEN_ENABLE:-1}
if [ -z "${COPY_IN_SL7:-}" ]; then
	command -v htgettoken > /dev/null && { htgettoken --nooidc -a htvaultprod.fnal.gov -i emphatic > /dev/null 2>&1 \
		|| echo "unpack_cp.sh: WARNING could not renew the token; carrying on"; }
	if [ -z "${BEARER_TOKEN_FILE:-}" ]; then
		for t in "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bt_u$(id -u)" "/tmp/bt_u$(id -u)"; do
			[ -s "$t" ] && { export BEARER_TOKEN_FILE=$t; break; }
		done
	fi
	command -v apptainer > /dev/null || { echo "unpack_cp.sh: no apptainer"; exit 1; }
	exec apptainer exec -B /run -B /tmp -B /cvmfs -B /exp -B /pnfs \
		/cvmfs/singularity.opensciencegrid.org/fermilab/fnal-dev-sl7:latest /bin/bash -c \
		"export COPY_IN_SL7=1 BEARER_TOKEN_FILE=${BEARER_TOKEN_FILE:-} IFDHC_VERSION=${IFDHC_VERSION:-v2_8_1} BATCH=${BATCH} PAIRS_PAR=${PAIRS_PAR}
		 source /cvmfs/emphatic.opensciencegrid.org/emphaticsoft/setup/setup_emphatic.sh > /dev/null 2>&1
		 type ups > /dev/null 2>&1 || { echo 'unpack_cp.sh: UPS setup failed in SL7'; exit 1; }
		 qual=\$(ups list -aK QUALIFIERS ifdhc \$IFDHC_VERSION 2> /dev/null | tr -d '\"' | sort | grep prof | head -1)
		 [ -n \"\$qual\" ] || qual=\$(ups list -aK QUALIFIERS ifdhc \$IFDHC_VERSION 2> /dev/null | tr -d '\"' | head -1)
		 setup ifdhc \$IFDHC_VERSION \${qual:+-q \$qual} > /dev/null 2>&1
		 bash $(printf %q "${SELF}") $(printf %q "${pf}")"
fi
ups active 2> /dev/null | grep -q "^ifdhc *${IFDHC_VERSION:-v2_8_1}\b" || { echo "unpack_cp.sh: ifdhc ${IFDHC_VERSION:-v2_8_1} not active: not copying"; exit 1; }
echo "unpack_cp.sh: $(ups active 2> /dev/null | awk '$1 ~ /^ifdh/ {printf "%s %s ", $1, $2}')token ${IFDH_TOKEN_ENABLE}"
mapfile -t todo < <(while read -r s d; do [ -n "${d:-}" ] && [ ! -e "${d}" ] && echo "${s} ${d}"; done < "${pf}")
n=${#todo[@]}; fail=0; tmp=${pf}.batch
if [ "${PAIRS_PAR}" -le 1 ]; then
	for ((i = 0; i < n; i += BATCH)); do
		printf '%s\n' "${todo[@]:i:BATCH}" > "${tmp}"
		ifdh cp -f "${tmp}" || { echo "unpack_cp.sh: batch from line $((i + 1)) FAILED: $(head -1 "${tmp}")"; fail=1; }
		echo "unpack_cp.sh: $((i + BATCH < n ? i + BATCH : n)) of ${n} done"
	done
	rm -f "${tmp}"
	exit "${fail}"
fi
# parallel: batch files <pairs>.par/b_<k>, PAIRS_PAR ifdh calls at a time; a failed batch is reported, the others go on
bd=${pf}.par; rm -rf "${bd}"; mkdir -p "${bd}" || exit 1
for ((i = 0, k = 0; i < n; i += BATCH, ++k)); do printf '%s\n' "${todo[@]:i:BATCH}" > "${bd}/b_$(printf %05d "${k}")"; done
nb=$(ls "${bd}" | wc -l); echo "unpack_cp.sh: ${n} pairs in ${nb} batches, ${PAIRS_PAR} at a time"
ls "${bd}"/b_* 2> /dev/null | xargs -r -P "${PAIRS_PAR}" -n 1 bash -c \
	'if ifdh cp -f "$1" > "$1.log" 2>&1; then echo "unpack_cp.sh: batch $(basename "$1") done ($(wc -l < "$1") files)"; else echo "unpack_cp.sh: batch $(basename "$1") FAILED: $(head -1 "$1")"; tail -3 "$1.log"; exit 1; fi' _
rc=$?
[ "${rc}" = 0 ] || fail=1
[ "${fail}" = 0 ] && rm -rf "${bd}"   # kept on failure (batch files + ifdh logs)
exit "${fail}"
