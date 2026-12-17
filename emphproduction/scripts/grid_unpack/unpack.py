#!/usr/bin/env python3
"""unpack.py: the Python half of unpack.sh (lists, stage, collect, collectart, monitor; unpack.sh does submit and wait).
Call it through unpack.sh, which sets the folders (WORK, UPSTAGE, OUTU, RAW1B, RAW1C, SSD1B, SSD1C).

One process per call: directory listings and stats in Python, copies in ONE unpack_cp.sh call (one SL7 apptainer, ifdh cp -f in
batches of 50 pairs, PAIRS_PAR batches at once), never one process per file (a production has ~20 000 subruns).

Usage (AL9 gpvm shell; normally via unpack.sh <mode> ...):
  unpack.py lists <tag> <subrun file>        WORK/lists/<tag>.{raw,extra,stage,skipped}
  unpack.py stage <tag>                      copy WORK/lists/<tag>.stage to PNFS (skips files there with the right size), verify
  unpack.py collect <tag>                    art.log, art_try1.log, retry.txt, wrapper_failure.txt -> WORK/out/<tag>/job_<N>/, summary.txt
  unpack.py collectart <tag> <dest>          job_<N>/emphdata.artdaq.root -> <dest>/<R>/emphdata_<OUTTAG>_r<R>_s<S4>.artdaq.root
                                                and job_<N>/daq2root_<R>_<S4>.root -> <dest>/<R>/
                                                (via <name>.part, renamed after the size check); exit 1 if any job has no art file
  unpack.py monitor <tag>                    follow a running batch: WORK/out/<tag>/monitor.{txt,tsv}
Env: WORK, UPSTAGE, OUTU, RAW1B, RAW1C, SSD1B, SSD1C ({RUN} = run number), NRUN (60), OUTTAG (collectart; default <tag>),
PAIRS_CP (unpack_cp.sh), DRY=1 (stage/collect/collectart: write the pairs file, copy nothing).
"""
import os, re, subprocess, sys, time

E = os.environ
WORK = E["WORK"]; UPSTAGE = E["UPSTAGE"]; OUTU = E["OUTU"]
RAW1B = E.get("RAW1B", "/exp/emph/data/raw/June2022/OutputData")
RAW1C = E.get("RAW1C", "/exp/emph/data/raw/Mar2023/OutputData")
SSD1B = E.get("SSD1B", "/exp/emph/data/production/prod7.04/ssdMerged/{RUN}")
SSD1C = E.get("SSD1C", "/exp/emph/data/production/prod7.04/ssdMerged/{RUN}")
NRUN = int(E.get("NRUN", "60"))
PAIRS_CP = E.get("PAIRS_CP", os.path.join(os.path.dirname(os.path.abspath(__file__)), "unpack_cp.sh"))
L = os.path.join(WORK, "lists")
RAWRE = re.compile(r"^emdaq_otsdaq_rootOutput_r(\d+)_s(\d+)_.*\.art$")
SSDRE = re.compile(r"^Run(\d+)_(\d+)\.dat$")


def stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S %Z")


def size(p):
    try:
        return os.stat(p).st_size
    except OSError:
        return -1


_dircache = {}


def listing(d):
    if d not in _dircache:
        try:
            _dircache[d] = sorted(os.listdir(d))
        except OSError:
            _dircache[d] = []
    return _dircache[d]


_rawidx = {}


def rawfile(d, r, s):
    """The subrun's raw art file: unpadded subrun number first, then the 4-digit one."""
    if d not in _rawidx:
        idx = {}
        for n in listing(d):
            m = RAWRE.match(n)
            if m:
                idx.setdefault((int(m[1]), m[2]), []).append(n)
        _rawidx[d] = idx
    idx = _rawidx[d]
    for key in ((r, str(s)), (r, "%04d" % s)):
        if key in idx:
            return os.path.join(d, sorted(idx[key])[0])
    return None


_ssdidx = {}


def ssdfiles(d, r):
    """{subrun: path} of the run's non-empty merged SSD files Run<R>_<S>.dat in folder d (flat or per run; sizes checked once per run)."""
    if d not in _ssdidx:
        idx = {}
        for n in listing(d):
            m = SSDRE.match(n)
            if m:
                idx.setdefault(int(m[1]), {})[int(m[2])] = os.path.join(d, n)
        _ssdidx[d] = {"all": idx, "checked": {}}
    c = _ssdidx[d]
    if r not in c["checked"]:
        c["checked"][r] = {k: p for k, p in c["all"].get(r, {}).items() if size(p) > 0}
    return c["checked"][r]


def lists(tag, infile):
    os.makedirs(L, exist_ok=True)
    raw, extra, stage, skipped = [], [], {}, []
    capped = 0   # subruns whose run has more than NRUN other SSD files (the NRUN nearest listed)
    for line in open(infile):
        f = line.split()
        if not f or not f[0][:1].isdigit():
            continue
        a, b = f[0], (f[1] if len(f) > 1 else "")
        r, s = (a.split("_", 1) if "_" in a else (a, b))
        if not s.isdigit():
            skipped.append(f"{a} {b}: no subrun number"); continue
        r, s = int(r), int(s)
        if r < 2000:
            rawdir, ssddir, sk = RAW1B, SSD1B.replace("{RUN}", str(r)), "ssd"
        elif r < 3000:
            rawdir, ssddir, sk = RAW1C, SSD1C.replace("{RUN}", str(r)), "ssd"
        else:
            skipped.append(f"{r} {s}: not phase 1b/1c"); continue
        rf = rawfile(rawdir, r, s)
        if not rf:
            skipped.append(f"{r} {s}: no raw file"); continue
        rawp = f"{UPSTAGE}/raw/run{r}"; ssdp = f"{UPSTAGE}/{sk}/run{r}"
        stage[rf] = rawp
        ex = []
        for o, k in ((-1, "prev"), (1, "next")):
            n = s + o
            nf = rawfile(rawdir, r, n) if n >= 1 else None
            if nf:
                ex.append(f"{k}={rawp}/{os.path.basename(nf)}"); stage[nf] = rawp
            else:
                ex.append(f"{k}=-")
        runssd = ssdfiles(ssddir, r)
        own = runssd.get(s)
        if own:
            ex.append(f"ssd={ssdp}/{os.path.basename(own)}"); stage[own] = ssdp
        else:
            ex.append("ssd=-")
        others = sorted((k for k in runssd if k != s), key=lambda k: (abs(k - s), k))
        if len(others) > NRUN:
            capped += 1
        others = others[:NRUN]
        if not others:
            ex.append("ssdrun=-")
        for k in others:
            ex.append(f"ssdrun={ssdp}/{os.path.basename(runssd[k])}"); stage[runssd[k]] = ssdp
        raw.append(f"{rawp}/{os.path.basename(rf)}"); extra.append(" ".join(ex))
    stlines = sorted(f"{src} {size(src)} {d}" for src, d in stage.items())
    for ext, lines in (("raw", raw), ("extra", extra), ("stage", stlines), ("skipped", skipped)):
        p = f"{L}/{tag}.{ext}"
        with open(p + ".tmp", "w") as fh:
            fh.write("".join(x + "\n" for x in lines))
        os.replace(p + ".tmp", p)
    gb = sum(int(x.split()[1]) for x in stlines) / 1e9
    print(f"{stamp()} {tag}: {len(raw)} jobs, {len(stlines)} files to stage ({gb:.2f} GB), {len(skipped)} skipped, {capped} with ssdrun capped at {NRUN}")
    for x in skipped[:20]:
        print("  skipped:", x)
    return 0 if raw else 1


def copy_pairs(tag, kind, pairs):
    """pairs: [(src, final dest path)]; copied in one unpack_cp.sh call; returns the pairs whose dest has the source's size."""
    if not pairs:
        return []
    pf = f"{WORK}/jobs/{tag}/{kind}.pairs"; os.makedirs(os.path.dirname(pf), exist_ok=True)
    with open(pf, "w") as fh:
        fh.write("".join(f"{s} {d}\n" for s, d in pairs))
    print(f"{stamp()} {tag} {kind}: {len(pairs)} files to copy (pairs file {pf})", flush=True)
    if E.get("DRY") == "1":
        print("DRY=1: nothing copied"); return []
    rc = subprocess.call(["bash", PAIRS_CP, pf])
    ok = [(s, d) for s, d in pairs if size(d) == size(s) and size(s) >= 0]
    print(f"{stamp()} {tag} {kind}: unpack_cp exit {rc}, {len(ok)} of {len(pairs)} copied with the right size", flush=True)
    return ok


def stage_(tag):
    st = f"{L}/{tag}.stage"
    rows = [l.split() for l in open(st) if l.strip()]
    todo, bad = [], []
    for src, sz, d in rows:
        t = f"{d}/{os.path.basename(src)}"
        ts = size(t)
        if ts == int(sz):
            continue
        if ts >= 0:   # partial copy of an interrupted stage: remove (PNFS NFS mount, metadata only) and copy again
            try:
                os.remove(t); print(f"{stamp()} removed partial {t} ({ts} of {sz} B)")
            except OSError as e:
                bad.append(f"{t} exists with {ts} B, source {sz} B, cannot remove: {e}"); continue
        todo.append((src, t))
    for d in sorted({t.rsplit("/", 1)[0] for _, t in todo}):
        os.makedirs(d, exist_ok=True)   # /pnfs NFS mount: metadata only
    copy_pairs(tag, "stage", todo)
    miss = [f"{d}/{os.path.basename(src)}" for src, sz, d in rows if size(f"{d}/{os.path.basename(src)}") != int(sz)]
    for x in bad + [f"missing or wrong size: {m}" for m in miss[:30]]:
        print(" ", x)
    print(f"{stamp()} {tag}: {len(rows)} files, {len(miss)} missing")
    return 0 if not miss else 1


def rawlist(tag):
    return [l.strip() for l in open(f"{L}/{tag}.raw") if l.strip()]


def collect(tag):
    out = f"{OUTU}/{tag}"; dest = f"{WORK}/out/{tag}"; raws = rawlist(tag)
    pairs = []
    for j in range(len(raws)):
        jd = f"{out}/job_{j}"
        have = set(listing(jd))
        os.makedirs(f"{dest}/job_{j}", exist_ok=True)
        for n in ("art.log", "art_try1.log", "retry.txt", "wrapper_failure.txt"):
            if n in have and size(f"{dest}/job_{j}/{n}") != size(f"{jd}/{n}"):
                pairs.append((f"{jd}/{n}", f"{dest}/job_{j}/{n}"))
    copy_pairs(tag, "collect", pairs)
    pat = [re.compile(p) for p in (r"^Sync status", r"^SSD from run: this spill", r"^Coverage", r"^EventSync:",
                                   r"^Art has completed|exit status")]
    nlog = nart = nretry = 0; lines = []
    for j, raw in enumerate(raws):
        d = f"{dest}/job_{j}"; a = f"{out}/job_{j}/emphdata.artdaq.root"; asz = size(a)
        nart += asz >= 0
        rt = open(f"{d}/retry.txt").read().strip() if os.path.exists(f"{d}/retry.txt") else "no retry"
        nretry += rt != "no retry"
        lines.append(f"== job {j}: {os.path.basename(raw)} | output {str(asz) + ' B' if asz >= 0 else 'none'} | {rt}")
        if os.path.exists(f"{d}/art_try1.log"):
            lines.append("  try 1:")
            t1 = open(f"{d}/art_try1.log", errors="replace").read().splitlines()
            for p in (re.compile(r"^Sync status"), re.compile(r"^Error: no SSD file")):
                lines += [x for x in t1 if p.search(x)][:1]
        if not os.path.exists(f"{d}/art.log"):
            lines.append("  no art.log"); continue
        nlog += 1
        al = open(f"{d}/art.log", errors="replace").read().splitlines()
        for p in pat:
            lines += [x for x in al if p.search(x)][:1]
    with open(f"{dest}/summary.txt", "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"{stamp()} {tag}: {len(raws)} jobs, {nlog} with art.log, {nart} with an art file on PNFS, {nretry} retried; {dest}/summary.txt")
    return 0


def collectart(tag, dest):
    """Both outputs of each job into <dest>/<R>/ (the layout of the official productions' artdaq/<run>/): job_<N>/emphdata.artdaq.root -> emphdata_<OUTTAG>_r<R>_s<S4>.artdaq.root and
    job_<N>/daq2root_<R>_<S4>.root (TFileService) -> daq2root_<R>_<S4>.root. A daq2root file is taken only from the job whose art
    file is kept: when the art file already exists in <dest> it must have this job's emphdata size (a rerun tag can collect into
    the same <dest>). Copies to .part, renamed after a size check; never overwrites. Exit 1 if a job has no art file, a kept art
    file has no daq2root on PNFS, or a copy failed."""
    otag = E.get("OUTTAG") or tag; out = f"{OUTU}/{tag}"; raws = rawlist(tag)
    pairs, miss, final = [], [], {}
    nart = nd2r = other = 0
    for j, raw in enumerate(raws):
        m = re.search(r"_r(\d+)_s(\d+)_", os.path.basename(raw))
        if not m:
            miss.append(f"job {j}: no run/subrun in {raw}"); continue
        r, s4 = m[1], "%04d" % int(m[2])
        jd = f"{out}/job_{j}"
        f = f"{dest}/{r}/emphdata_{otag}_r{r}_s{s4}.artdaq.root"
        g = f"{dest}/{r}/daq2root_{r}_{s4}.root"
        a = f"{jd}/emphdata.artdaq.root"; asz = size(a)
        if asz < 0:
            if not os.path.exists(f):
                miss.append(f"job {j} r{r} s{s4}: no art file on PNFS")
            continue
        fsz = size(f)
        if fsz >= 0 and fsz != asz:
            other += 1; continue          # the kept art file comes from another job (e.g. a rerun): leave both files alone
        want = []
        if fsz < 0:
            want.append((a, f)); nart += 1
        if not os.path.exists(g):
            d2 = [n for n in listing(jd) if re.match(r"^daq2root_\d+_\d+\.root$", n)]
            if len(d2) != 1:
                miss.append(f"job {j} r{r} s{s4}: daq2root files on PNFS: {d2}")
            else:
                want.append((f"{jd}/{d2[0]}", g)); nd2r += 1
        if want:
            os.makedirs(f"{dest}/{r}", exist_ok=True)
        for s, t in want:
            part = t + ".part"
            if os.path.exists(part):
                os.remove(part)   # a partial copy of an earlier collectart call (own .part file, never a finished one)
            pairs.append((s, part)); final[part] = t
    ok = copy_pairs(tag, "collectart", pairs)
    for _, p in ok:
        os.replace(p, final[p])
    failed = len(pairs) - len(ok) if E.get("DRY") != "1" else 0
    for x in miss[:50]:
        print(" ", x)
    print(f"{stamp()} {tag}: {len(raws)} jobs; copied {nart} art + {nd2r} daq2root files to {dest} ({failed} copies failed); "
          f"{len(miss)} missing (no art file / no daq2root); {other} jobs whose art file in {dest} comes from another job")
    return 0 if not miss and not failed else 1


FLAGBITS = ["CAENWrapped", "CAENReset", "TRB3FromNeighbour", "GrandfatherReplaced", "SeedFailed", "CAENResetUnpinned",
            "TRB3Missing", "BoardDropped", "SSDNotSynced", "SSDTimestampMasked", "BoardTimesUnordered", "CentringShift",
            "SSDFromRun", "LowCoverage", "TRB3ClockShifted", "TRB3ToNeighbour", "SSDAmbiguous"]   # DataQuality/SyncQuality.h (v07.04.00)
LOSS = {"CAENResetUnpinned", "TRB3Missing", "BoardDropped", "SSDNotSynced"}                   # SyncQuality::kLossFlags
# alarm thresholds (fraction of finished jobs, after MON_MIN finished): many botched jobs or sync failures mean the batch needs a
# look before the next one; a clean Phase 1c test batch (35 random subruns) had no DATA LOST and no failures
ALARMS = [("botched (no art file, art exit != 0, wrapper failure)", lambda c: c["botched"], 0.02),
          ("SSDNotSynced", lambda c: c["bit:SSDNotSynced"], 0.02),
          ("BoardDropped", lambda c: c["bit:BoardDropped"], 0.02),
          ("SeedFailed", lambda c: c["bit:SeedFailed"], 0.02),
          ("CAENResetUnpinned", lambda c: c["bit:CAENResetUnpinned"], 0.01),
          ("TRB3Missing", lambda c: c["bit:TRB3Missing"], 0.03),
          ("SSD-from-run retries", lambda c: c["retried"], 0.05)]


def parse_job(d, artsize):
    """Final state of one job from its copied logs in d: dict with exit, flags, names, lost, retried, events, reason."""
    r = {"exit": None, "flags": None, "lost": False, "retried": os.path.exists(f"{d}/retry.txt"), "events": "",
         "reason": "", "art": artsize >= 0, "wrapper": os.path.exists(f"{d}/wrapper_failure.txt")}
    if not os.path.exists(f"{d}/art.log"):
        r["reason"] = "no art.log"; return r
    err = ""
    for x in open(f"{d}/art.log", errors="replace"):
        if x.startswith("Sync status: flags"):
            m = re.match(r"Sync status: flags 0x([0-9a-fA-F]+)", x)
            if m:
                r["flags"] = int(m[1], 16); r["lost"] = "DATA LOST" in x   # the last one wins (one per spill/subrun)
        elif x.startswith("EventSync:"):
            r["events"] = x.split(";")[0][len("EventSync: "):].strip()
        elif "will exit with status" in x:
            m = re.search(r"exit with status (\d+)", x); r["exit"] = int(m[1]) if m else None
        elif not err and re.search(r"(Exception|^%MSG-s|FATAL|Fatal|^Error)", x):
            err = x.strip()[:160]
    if r["exit"] is None:
        r["reason"] = err or "no art exit line"
    elif r["exit"] != 0:
        r["reason"] = f"art exit {r['exit']}: {err}"
    elif not r["art"]:
        r["reason"] = "art exit 0 but no art file"
    if r["wrapper"]:
        r["reason"] = (r["reason"] + "; " if r["reason"] else "") + "wrapper_failure.txt"
    return r


def monitor(tag):
    """Follow a running submission: every MON_EVERY s (600) copy the logs of newly finished jobs (one unpack_cp.sh call), parse
    them, write WORK/out/<tag>/monitor.txt (counts, flag tallies, ALARM lines, bad jobs) and monitor.tsv (one row per job).
    Ends when every job has art.log, or after MAXH h (default 30). Read-only on PNFS; the later `collect` skips logs copied here."""
    info = f"{WORK}/jobs/{tag}/info"
    t0 = time.time(); maxh = float(E.get("MAXH", "30")); every = int(E.get("MON_EVERY", "600")); nmin = int(E.get("MON_MIN", "50"))
    while not os.path.exists(info):   # submission not made yet
        if time.time() - t0 > maxh * 3600:
            print(f"{stamp()} {tag}: never submitted"); return 1
        time.sleep(60)
    out = f"{OUTU}/{tag}"; dest = f"{WORK}/out/{tag}"; raws = rawlist(tag); nj = len(raws)
    rs = {j: re.search(r"_r(\d+)_s(\d+)_", os.path.basename(raw)) for j, raw in enumerate(raws)}
    rs = {j: (f"{m[1]} s{int(m[2])}" if m else "?") for j, m in rs.items()}
    res = {}
    while True:
        new = [j for j in range(nj) if j not in res and os.path.exists(f"{out}/job_{j}/art.log")]
        pairs = []
        for j in new:
            os.makedirs(f"{dest}/job_{j}", exist_ok=True)
            for n in ("art.log", "art_try1.log", "retry.txt", "wrapper_failure.txt"):
                s = f"{out}/job_{j}/{n}"
                if os.path.exists(s) and size(f"{dest}/job_{j}/{n}") != size(s):
                    pairs.append((s, f"{dest}/job_{j}/{n}"))
        if pairs:
            copy_pairs(tag, "monitor", pairs)
        for j in new:
            if os.path.exists(f"{dest}/job_{j}/art.log"):
                res[j] = parse_job(f"{dest}/job_{j}", size(f"{out}/job_{j}/emphdata.artdaq.root"))
        c = {"finished": len(res), "botched": 0, "retried": 0, "lost": 0, "clean": 0}
        for b in FLAGBITS:
            c["bit:" + b] = 0
        bad = []
        for j, r in sorted(res.items()):
            c["retried"] += r["retried"]
            if r["reason"]:
                c["botched"] += 1; bad.append(f"job {j} ({rs[j]}): {r['reason']}")
            if r["flags"] is not None:
                c["lost"] += r["lost"]; c["clean"] += r["flags"] == 0
                for i, b in enumerate(FLAGBITS):
                    c["bit:" + b] += bool(r["flags"] >> i & 1)
                if r["lost"]:
                    bad.append(f"job {j} ({rs[j]}): DATA LOST flags 0x{r['flags']:x} "
                               + " ".join(b for i, b in enumerate(FLAGBITS) if r["flags"] >> i & 1 and b in LOSS))
        n = max(c["finished"], 1)
        alarms = [f"ALARM: {name}: {f(c)} of {c['finished']} finished ({100 * f(c) / n:.1f} %, limit {100 * lim:.0f} %)"
                  for name, f, lim in ALARMS if c["finished"] >= nmin and f(c) / n > lim]
        lines = [f"# {tag} monitor, {stamp()}", f"finished {c['finished']} of {nj} ({100 * c['finished'] / max(nj, 1):.0f} %)",
                 f"botched {c['botched']}, DATA LOST {c['lost']}, clean (flags 0) {c['clean']}, SSD-from-run retries {c['retried']}",
                 "flags (jobs with the bit):  " + ", ".join(f"{b} {c['bit:' + b]}" for b in FLAGBITS if c["bit:" + b])]
        lines += alarms or ["no alarm"]
        lines += ["", f"bad jobs ({len(bad)}; first 200):"] + bad[:200]
        with open(f"{dest}/monitor.txt.tmp", "w") as fh:
            fh.write("\n".join(lines) + "\n")
        os.replace(f"{dest}/monitor.txt.tmp", f"{dest}/monitor.txt")
        with open(f"{dest}/monitor.tsv.tmp", "w") as fh:
            fh.write("job\trun_sub\texit\tflags\tlost\tretried\tart\tevents\treason\n")
            for j, r in sorted(res.items()):
                fh.write(f"{j}\t{rs[j]}\t{r['exit']}\t{'' if r['flags'] is None else hex(r['flags'])}\t{int(r['lost'])}\t"
                         f"{int(r['retried'])}\t{int(r['art'])}\t{r['events']}\t{r['reason']}\n")
        os.replace(f"{dest}/monitor.tsv.tmp", f"{dest}/monitor.tsv")
        print("\n".join(lines[:5 + len(alarms)]), flush=True)
        if c["finished"] >= nj:
            print(f"{stamp()} {tag}: all {nj} jobs finished"); return 0
        if time.time() - t0 > maxh * 3600:
            print(f"{stamp()} {tag}: gave up after {maxh} h"); return 0
        time.sleep(every)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "monitor":
        sys.exit(monitor(sys.argv[2]))
    a = sys.argv[1:]
    if len(a) >= 3 and a[0] == "lists":
        sys.exit(lists(a[1], a[2]))
    if len(a) == 2 and a[0] == "stage":
        sys.exit(stage_(a[1]))
    if len(a) == 2 and a[0] == "collect":
        sys.exit(collect(a[1]))
    if len(a) == 3 and a[0] == "collectart":
        sys.exit(collectart(a[1], a[2]))
    sys.exit(__doc__)
