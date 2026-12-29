#!/usr/bin/env python3
"""Deskfleet Learning — compact stdlib local priors & label-draft generator.

Coding bots fetch Calls via Deskfleet MCP (deskbot_list_calls, deskbot_get_call).
This zero-network script turns saved Call JSONs + local priors.labels.json into
a path-scoped briefing and needs_verification draft (cap: 25 active priors).
"""
from __future__ import annotations
import argparse, copy, glob, json, os, posixpath, re, sys, tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone

MAX_ACTIVE_PRIORS, MAX_NEGATIVE_PRIORS, STALE_DAYS = 25, 50, 60
DEFECTS = {"verified_by_fix", "confirmed_bug", "escaped_defect"}
ACTIVE = DEFECTS | {"advisory_prior"}
STATUSES = ACTIVE | {"owner_downgraded", "false_positive", "owner_dismissed"}
ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:([T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?)?$", re.I)

class InputError(ValueError): pass

def _s(v: object) -> str:
    return v.strip() if isinstance(v, str) else ""

def norm(p: str) -> str:
    raw = (p or "").replace("\\", "/").strip()
    if not raw: return ""
    if raw == "*": return "*"
    cleaned = posixpath.normpath(raw.lstrip("/"))
    return "" if cleaned in ("", ".", "..") or cleaned.startswith("../") else cleaned

def parse_iso(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not (m := ISO_RE.match(raw.strip())): return None
    date_s, time_s, frac, tz = m.groups()
    frac_s = f".{frac[:6].ljust(6, '0')}" if frac else ""
    if tz and tz.upper() == "Z": tz_s = "+00:00"
    elif tz and len(tz) == 5: tz_s = f"{tz[:3]}:{tz[3:]}"
    else: tz_s = tz or ""
    try:
        dt = datetime.fromisoformat(f"{date_s}{time_s or ''}{frac_s}{tz_s}")
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None

def path_match(scope: list[str], changed: list[str]) -> bool:
    sc, ch = [norm(x) for x in scope if norm(x)], [norm(x) for x in changed if norm(x)]
    if not sc: return False
    if "*" in sc or not ch: return True
    return any(c == s or c.startswith(s + "/") or s.startswith(c + "/") for s in sc for c in ch)

def classify(j: dict) -> str:
    st, rs = j.get("status"), j.get("resultStatus")
    if not isinstance(st, str): return "pending"
    if st in ("failed", "cancelled"): return "infra"
    if st != "completed": return "pending"
    return {"fail": "code_fail", "pass": "code_pass", "inconclusive": "inconclusive"}.get(rs, "unreported") if isinstance(rs, str) else "unreported"

def load_calls(calls_dir: str | None, calls_file: str | None, repo: str | None) -> list[dict]:
    paths: list[tuple[str, bool]] = []
    if calls_dir:
        if not os.path.isdir(calls_dir): raise InputError(f"--calls-dir not found: {calls_dir}")
        esc = glob.escape(calls_dir)
        paths += [(p, False) for p in sorted(glob.glob(os.path.join(esc, "*.json"))) + sorted(glob.glob(os.path.join(esc, "*.txt")))]
    if calls_file:
        if not os.path.isfile(calls_file): raise InputError(f"--calls-file not found: {calls_file}")
        paths.append((calls_file, True))
    by_id, seen, want_repo = {}, 0, _s(repo).lower()
    for path, explicit in paths:
        try:
            with open(path, encoding="utf-8-sig") as f: doc = json.load(f)
        except Exception as exc:
            if explicit: raise InputError(f"failed to read {path}: {exc}") from exc
            print(f"warning: skipping unreadable/invalid JSON {path}: {exc}", file=sys.stderr)
            continue
        for item in (doc if isinstance(doc, list) else [doc]):
            call = item.get("call", item) if isinstance(item, dict) else None
            sess = call.get("session") if isinstance(call, dict) else None
            sid = _s(sess.get("id")) if isinstance(sess, dict) else ""
            if not sid: continue
            seen += 1
            rm = sess.get("repository")
            got_repo = _s(rm.get("repository")).lower() if isinstance(rm, dict) else ""
            if want_repo and got_repo != want_repo: continue
            by_id[sid] = call
    if want_repo and seen > 0 and not by_id:
        print(f"warning: 0 of {seen} loaded Call(s) matched --repo {repo!r}", file=sys.stderr)
    return sorted(by_id.values(), key=lambda c: str(c["session"].get("createdAt") or ""))

def validate_labels(labels: object) -> list[str]:
    if not isinstance(labels, dict): return ["labels root must be a JSON object"]
    priors, negs, errs, active = labels.get("verifiedDefectPriors", []), labels.get("negativePriors", []), [], 0
    if not isinstance(priors, list): return ["verifiedDefectPriors must be a list"]
    if not isinstance(negs, list): errs.append("negativePriors must be a list")
    elif len(negs) > MAX_NEGATIVE_PRIORS: errs.append(f"too many negativePriors ({len(negs)} > {MAX_NEGATIVE_PRIORS})")
    else:
        seen_neg: set[str] = set()
        for i, n in enumerate(negs):
            nid = _s(n.get("id")) if isinstance(n, dict) else ""
            if not isinstance(n, dict) or not nid or not isinstance(n.get("note"), str):
                errs.append(f"negativePriors[{i}]: need object with string id and note")
            elif nid in seen_neg:
                errs.append(f"negativePriors[{i}]: duplicate id {nid!r}")
            else:
                seen_neg.add(nid)
    seen_priors: set[str] = set()
    for i, p in enumerate(priors):
        if not isinstance(p, dict): errs.append(f"verifiedDefectPriors[{i}]: must be an object"); continue
        pid, st = _s(p.get("id")), p.get("status")
        tag = pid or f"verifiedDefectPriors[{i}]"
        if not pid: errs.append(f"{tag}: missing string id")
        elif pid in seen_priors: errs.append(f"{tag}: duplicate id")
        else: seen_priors.add(pid)
        if not isinstance(st, str) or st not in STATUSES: errs.append(f"{tag}: invalid status {st!r}")
        elif st in ACTIVE: active += 1
        ev = p.get("evidence")
        cids = ev.get("callIds") if isinstance(ev, dict) else None
        if not isinstance(cids, list) or not cids or not all(_s(x) for x in cids):
            errs.append(f"{tag}: evidence.callIds must be a non-empty list of strings")
        if isinstance(st, str) and st in DEFECTS and not _s(p.get("redFirstTestHint")):
            errs.append(f"{tag}: missing redFirstTestHint")
        has_scope = False
        if "fileScope" in p and p["fileScope"] is not None:
            fs = p["fileScope"]
            if not isinstance(fs, list) or not all(isinstance(x, str) and norm(x) for x in fs):
                errs.append(f"{tag}: fileScope must be a list of valid repo-relative paths (or ['*'])")
            elif fs:
                has_scope = True
        if "file" in p and p["file"] is not None:
            if not isinstance(p["file"], str) or not norm(p["file"]):
                errs.append(f"{tag}: file must be a non-empty path")
            else:
                has_scope = True
        if isinstance(st, str) and st in ACTIVE and not has_scope:
            errs.append(f"{tag}: active prior requires non-empty fileScope (or ['*']) or file")
        if "rule" in p and p["rule"] is not None and not isinstance(p["rule"], str):
            errs.append(f"{tag}: rule must be a string")
        for tf in ("createdAt", "updatedAt"):
            if tf in p and p[tf] is not None and parse_iso(p[tf]) is None: errs.append(f"{tag}: invalid ISO {tf}")
    if active > MAX_ACTIVE_PRIORS:
        errs.append(f"too many active priors ({active} > {MAX_ACTIVE_PRIORS}): prune tested or stale priors first")
    return errs

def is_stale(prior: dict, now: datetime) -> bool:
    dt = parse_iso(prior.get("updatedAt") or prior.get("createdAt"))
    return True if dt is None else (now - dt).days >= STALE_DAYS

def _prior_scope(p: dict) -> list[str]:
    raw = [*(p.get("fileScope") or []), *([p["file"]] if p.get("file") else [])]
    return list(dict.fromkeys(norm(f) for f in raw if isinstance(f, str) and norm(f)))

def build(calls: list[dict], labels: dict, changed: list[str], repo: str | None,
          include_pass_notes: bool = False, now: datetime | None = None) -> tuple[dict, dict]:
    known, bots, index, cands, infra = {_s(c["session"]["id"]) for c in calls}, defaultdict(Counter), [], [], 0
    for c in calls:
        s = c["session"]
        sid = _s(s["id"])
        v = c.get("verdict") if isinstance(c.get("verdict"), dict) else {}
        rm = s.get("repository") if isinstance(s.get("repository"), dict) else {}
        fb = {k: p["reviewLens"] for p in (v.get("participants") if isinstance(v.get("participants"), list) else [])
              if isinstance(p, dict) and p.get("reviewLens") for k in (_s(p.get("runtimeAlias")), _s(p.get("runtimeId"))) if k}
        sha = str(s.get("headSha") or rm.get("headSha") or "")[:8]
        counts = v.get("counts") if isinstance(v.get("counts"), dict) else {}
        index.append({"callId": sid, "pr": rm.get("pullRequestNumber"), "headSha": sha,
                      "verdict": v.get("status"), "codeVerdict": v.get("codeVerdict"), "counts": {k: n for k, n in counts.items() if n}})
        for j in (c.get("jobs") if isinstance(c.get("jobs"), list) else []):
            if not isinstance(j, dict): continue
            ra, ri = _s(j.get("runtimeAlias")), _s(j.get("runtimeId"))
            k, alias = classify(j), ra or ri or "unknown"
            bots[alias][k] += 1
            if k == "infra": infra += 1
            elif k == "code_fail" or (include_pass_notes and k == "code_pass"):
                lens = j.get("reviewLens") or fb.get(ra) or fb.get(ri)
                cands.append({"repo": rm.get("repository") or repo, "pr": rm.get("pullRequestNumber"), "callId": sid,
                              "headSha": sha, "bot": alias, "lens": lens, "findingExcerpt": str(j.get("responseText") or "")[:400],
                              "status": "needs_verification" if k == "code_fail" else "review_note", "fileScope": [], "redFirstTestHint": None})
    now_dt = now or datetime.now(timezone.utc)
    priors, stale, ungrounded, missing_cids = [], [], [], set()
    for p in labels.get("verifiedDefectPriors", []):
        if p.get("status") not in ACTIVE: continue
        stale_flag = is_stale(p, now_dt)
        if stale_flag: stale.append(p.get("id"))
        cids = [_s(cid) for cid in p["evidence"]["callIds"]]
        grounded = [cid for cid in cids if cid in known]
        missing_cids.update(cid for cid in cids if cid not in known)
        if not grounded: ungrounded.append(p.get("id"))
        if not path_match(_prior_scope(p), changed): continue
        item = copy.deepcopy(p)
        item["groundedInLoadedCalls"] = bool(grounded)
        item["groundedCallIds"] = grounded
        item["stale"] = stale_flag
        priors.append(item)
    ts = now_dt.isoformat()
    brief = {"schema": "deskfleet.priors@0.5", "generatedAt": ts, "repo": repo,
             "scopeMode": "filtered" if changed else "all", "changedFiles": changed,
             "priors": priors, "ungroundedPriorIds": ungrounded, "missingCallIds": sorted(missing_cids), "stalePriorsToReview": stale,
             "negativePriors": labels.get("negativePriors", []), "calls": index,
             "bots": [{"alias": a, "codePass": b["code_pass"], "codeFail": b["code_fail"], "infra": b["infra"]} for a, b in sorted(bots.items())]}
    return brief, {"schema": "deskfleet.label-draft@0.5", "generatedAt": ts, "excludedInfraJobs": infra, "candidates": cands}

def _chk(cond: bool, msg: str) -> None:
    if not cond: raise AssertionError(msg)

def self_check() -> None:
    fixed_now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    _chk(norm(".github/workflows/ci.yml") == ".github/workflows/ci.yml" and norm("./a\\b//c/") == "a/b/c" and norm("../x") == "", "norm")
    _chk(path_match(["services"], ["services/calls.ts"]) and not path_match(["services"], ["services2/calls.ts"]) and not path_match(["index.ts"], ["a/index.ts"]) and not path_match([], ["a.ts"]) and path_match(["*"], ["a.ts"]), "path")
    _chk(parse_iso("2026-01-01") is not None and parse_iso("2026-01-01T00:00:00.1234567z") is not None and parse_iso("2026-01-01T00:00:00+0800") is not None and parse_iso("2026-01-01+08:00") is None, "iso")
    _chk(classify({"status": "completed", "resultStatus": []}) == "unreported" and classify({"status": []}) == "pending", "classify shapes")
    _chk(is_stale({"createdAt": "2020-01-01T00:00:00"}, fixed_now) and is_stale({}, fixed_now), "stale")
    call = {"session": {"id": "call_1", "createdAt": None, "repository": {"repository": "org/repo", "pullRequestNumber": 7, "headSha": "abcdef12"}},
            "verdict": {"status": "fail", "codeVerdict": "fail", "counts": {"pass": 1, "fail": 1, "failed": 1}, "participants": [{"runtimeId": "rt_a", "reviewLens": {"altitude": "wide"}}]},
            "jobs": [{"runtimeId": "rt_a", "runtimeAlias": ["bad"], "status": "completed", "resultStatus": "fail", "responseText": "blocking race"},
                     {"runtimeAlias": "C", "status": "completed", "resultStatus": "pass", "reviewLens": {"altitude": "wide"}, "responseText": "PASS; note"},
                     {"runtimeAlias": "B", "status": "failed", "failureCode": "bot_process_failed"}]}
    lbl = {"verifiedDefectPriors": [
        {"id": "p1", "status": "verified_by_fix", "createdAt": "2026-12-29", "fileScope": [".github/ci.yml"], "redFirstTestHint": "t", "evidence": {"callIds": ["call_1", "call_missing"]}},
        {"id": "p2", "status": "advisory_prior", "createdAt": "2020-01-01", "fileScope": [".github"], "evidence": {"callIds": ["call_old"]}},
        {"id": "p3", "status": "false_positive", "createdAt": "2020-01-01", "fileScope": [], "evidence": {"callIds": ["call_1"]}},
    ]}
    _chk(not validate_labels(lbl) and bool(validate_labels([])) and bool(validate_labels({"verifiedDefectPriors": [{"id": "dup", "status": "advisory_prior", "fileScope": ["*"], "evidence": {"callIds": ["c"]}}, {"id": "dup", "status": "advisory_prior", "fileScope": ["*"], "evidence": {"callIds": ["c"]}}]})), "shapes/dups")
    _chk(bool(validate_labels({"verifiedDefectPriors": [{"id": "b", "status": "advisory_prior", "fileScope": [], "evidence": {"callIds": ["x"]}}]})), "empty scope rejected")
    _chk(bool(validate_labels({"verifiedDefectPriors": [{"id": f"x{i}", "status": "advisory_prior", "fileScope": ["*"], "evidence": {"callIds": ["c"]}} for i in range(MAX_ACTIVE_PRIORS + 1)]})), "cap")
    b, d = build([call], lbl, [".github/ci.yml"], "org/repo", now=fixed_now)
    _chk([p["id"] for p in b["priors"]] == ["p1", "p2"] and b["priors"][0]["evidence"]["callIds"] == ["call_1", "call_missing"] and b["priors"][0]["groundedCallIds"] == ["call_1"], "grounding")
    _chk(b["ungroundedPriorIds"] == ["p2"] and b["missingCallIds"] == ["call_missing", "call_old"] and b["stalePriorsToReview"] == ["p2"] and b["scopeMode"] == "filtered", "audit/scope")
    _chk(d["excludedInfraJobs"] == 1 and len(d["candidates"]) == 1 and d["candidates"][0]["bot"] == "rt_a" and d["candidates"][0]["fileScope"] == [], "fallback/draft")
    _, d2 = build([call], lbl, [".github/ci.yml"], "org/repo", include_pass_notes=True, now=fixed_now)
    _chk(len(d2["candidates"]) == 2 and d2["candidates"][1]["status"] == "review_note", "pass notes")
    print("self-check: OK")

def write_text(path: str, text: str) -> None:
    if os.path.isdir(path): raise InputError(f"output path is a directory: {path}")
    parent = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".priors.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(text)
        os.replace(tmp, path)
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise

def _path_key(path: str) -> str:
    rp = os.path.normcase(os.path.realpath(path))
    return rp.lower() if sys.platform == "darwin" else rp

def _same_target(a: str, b: str) -> bool:
    if os.path.exists(a) and os.path.exists(b):
        try:
            if os.path.samefile(a, b): return True
        except OSError:
            pass
    return _path_key(a) == _path_key(b)

def _is_inside_dir(path: str, directory: str) -> bool:
    dk = _path_key(directory)
    pk = _path_key(path)
    try:
        if os.path.commonpath([pk, dk]) == dk: return True
    except ValueError:
        pass
    if os.path.isdir(directory):
        cur = os.path.abspath(path)
        while True:
            if os.path.exists(cur):
                try:
                    if os.path.samefile(cur, directory): return True
                except OSError:
                    pass
            nxt = os.path.dirname(cur)
            if nxt == cur: break
            cur = nxt
    return False

def _check_output_collisions(out: str | None, draft: str | None, inputs: list[str | None], calls_dir: str | None = None) -> None:
    outs = [(flag, path) for flag, path in (("--out", out), ("--emit-draft", draft)) if path]
    for flag, path in outs:
        for inp in inputs:
            if inp and _same_target(path, inp): raise InputError(f"{flag} collides with input path {inp!r}")
        if calls_dir and _is_inside_dir(path, calls_dir):
            raise InputError(f"{flag} collides with --calls-dir {calls_dir!r}")
    if len(outs) == 2 and _same_target(outs[0][1], outs[1][1]):
        raise InputError(f"{outs[1][0]} collides with {outs[0][0]} ({outs[1][1]!r})")

def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try: s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError): pass
    ap = argparse.ArgumentParser(description=__doc__)
    for f in ("--calls-dir", "--calls-file", "--labels", "--repo", "--out", "--emit-draft"): ap.add_argument(f)
    ap.add_argument("--changed-files", action="append", default=[]); ap.add_argument("--include-pass-notes", action="store_true"); ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args()
    if a.self_check: self_check(); return 0
    if not (a.calls_dir or a.calls_file): ap.error("pass --calls-dir, --calls-file, or --self-check")
    try:
        _check_output_collisions(a.out, a.emit_draft, [a.labels, a.calls_file], a.calls_dir)
        raw_changed = [seg for arg in a.changed_files for seg in arg.split(",") if seg.strip()]
        changed = [norm(x) for x in raw_changed if norm(x)]
        if a.changed_files and not changed: raise InputError("--changed-files contained no valid repo-relative paths")
        labels: object = {}
        if a.labels:
            if not os.path.isfile(a.labels): raise InputError(f"--labels not found: {a.labels}")
            with open(a.labels, encoding="utf-8-sig") as f: labels = json.load(f)
        if errs := validate_labels(labels): print("LABEL ERRORS:", errs, file=sys.stderr); return 2
        calls = load_calls(a.calls_dir, a.calls_file, a.repo)
        brief, draft = build(calls, labels, changed, a.repo, a.include_pass_notes)
        txt = json.dumps(brief, ensure_ascii=False, indent=2)
        if a.out: write_text(a.out, txt + "\n")
        else: print(txt)
        if a.emit_draft: write_text(a.emit_draft, json.dumps(draft, ensure_ascii=False, indent=2) + "\n")
    except (InputError, OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        print(f"INPUT ERROR: {exc}", file=sys.stderr); return 2
    return 0

if __name__ == "__main__": sys.exit(main())
