#!/usr/bin/env python3
"""HTTP-only exposure service for Stage 4."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from operator import itemgetter
from pathlib import Path
from versions import ECOSYSTEMS, version_key
import copy
import hashlib
import json
import os
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


DB_PATH = os.environ.get("EXPOSURE_DB", "/data/exposure.sqlite3")
LOCK = threading.RLock()
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message


def fail(status: int, code: str, message: str):
    raise APIError(status, code, message)


def error(status: int, code: str, message: str):
    return status, {"error": {"code": code, "message": message}}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def empty_state():
    return {
        "schema": 1,
        "teams": {},
        "deployments": {},
        "tokens": {},
        "used_tokens": [],
        "releases": {},
        "advisories": {},
        "scans": {},
        "exposures": {},
        "plans": {},
        "idempotency": {},
        "high_day": 0,
    }


def db_connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("CREATE TABLE IF NOT EXISTS journal (seq INTEGER PRIMARY KEY, entry TEXT NOT NULL)")
    return conn


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def require_object(value, allowed, required=()):
    if not isinstance(value, dict) or any(k not in allowed for k in value) or any(k not in value for k in required):
        fail(422, "validation_failed", "The request body has missing, unknown, or invalid fields.")
    return value


def nonempty_string(value):
    return isinstance(value, str) and len(value) > 0


def valid_package(value):
    return isinstance(value, str) and PACKAGE_RE.fullmatch(value) is not None


def valid_id(value):
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def ecosystem(record):
    eco = record.get("ecosystem", "plain")
    if eco not in ECOSYSTEMS:
        fail(422, "validation_failed", "Unknown ecosystem.")
    return eco


def package_id(record):
    return ecosystem(record), record["package"]


def release_id(record):
    eco, name = package_id(record)
    return eco, name, parse_version(record["version"], eco)


def parse_version(value, eco="plain"):
    if isinstance(value, str) and len(value) <= 64:
        try:
            return version_key(value, eco)
        except ValueError:
            pass
    fail(422, "validation_failed", "Invalid version for this ecosystem.")


def validate_day(body):
    day = body.get("day")
    if not is_int(day) or day < 0:
        fail(422, "validation_failed", "day must be a non-negative integer.")
    return day


def check_fresh_day(state, day):
    if day < state["high_day"]:
        fail(409, "stale_time", "The requested day is below the highest accepted day.")


def validate_windows(value):
    if not isinstance(value, list) or not value or any(not is_int(x) or x < 0 or x > 6 for x in value) or len(set(value)) != len(value):
        fail(422, "validation_failed", "windows must contain distinct integers from 0 through 6.")
    return sorted(value)


def validate_range(value, eco="plain"):
    require_object(value, {"introduced", "fixed"}, {"introduced", "fixed"})
    introduced = value["introduced"]
    fixed = value["fixed"]
    iv = None if introduced is None else parse_version(introduced, eco)
    fv = None if fixed is None else parse_version(fixed, eco)
    if iv is not None and fv is not None and iv >= fv:
        fail(422, "validation_failed", "introduced must be older than fixed.")
    return {"introduced": introduced, "fixed": fixed}


def in_ranges(version, ranges, eco="plain"):
    v = parse_version(version, eco)
    for item in ranges:
        intro = None if item["introduced"] is None else parse_version(item["introduced"], eco)
        fixed = None if item["fixed"] is None else parse_version(item["fixed"], eco)
        if (intro is None or v >= intro) and (fixed is None or v < fixed):
            return True
    return False


def caller_for_token(state, token):
    if not isinstance(token, str):
        return None
    return state["tokens"].get(token)


def principal_id(principal):
    if principal["role"] == "team":
        return "team:" + principal["team_id"]
    return principal["role"]


def deployment_config(dep, day):
    result = dep["history"][0]
    for entry in dep["history"]:
        if entry["day"] <= day:
            result = entry
        else:
            break
    return result


def current_packages(state, deployment_id):
    return state["scans"].get(deployment_id, {}).get("packages", [])


def fix_after(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def read_day(state, query):
    if "as_of" not in query:
        return state["high_day"]
    values = query["as_of"]
    if len(values) != 1 or not re.fullmatch("[0-9]+", values[0]):
        fail(422, "validation_failed", "as_of must be a non-negative day.")
    digits = values[0].lstrip("0") or "0"
    if len(digits) > len(str(state["high_day"])) or not state["_floor"] <= int(digits) <= state["high_day"]:
        fail(422, "validation_failed", "Day outside available history.")
    return int(digits)


def at_day(history, day):
    pos = bisect_right(history, day, key=itemgetter(0))
    return history[pos - 1][1] if pos else None


def read_time(state, query):
    day = read_day(state, query)
    if "known" not in query:
        return day, state["high_day"]
    values = query["known"]
    if "as_of" not in query or len(values) != 1 or not re.fullmatch("[0-9]+", values[0]):
        fail(422, "validation_failed", "known requires as_of and an integer day.")
    digits = values[0].lstrip("0") or "0"
    if len(digits) > len(str(state["high_day"])) or not max(day, state["_import_day"]) <= int(digits) <= state["high_day"]:
        fail(422, "validation_failed", "Day outside available knowledge.")
    return day, int(digits)


def view_at(state, did, known):
    # Only backfills can rewrite a closed day's scan or membership.
    # The first replacement after the requested cutoff holds its prior view.
    archive = state["_archive"].get(did, ())
    pos = bisect_right(archive, known, key=itemgetter(0))
    if pos < len(archive):
        return archive[pos][1]
    return state["_periods"].get(did, ()), state["_scans"].get(did, ())


def accepted_until(state, did, aid, day):
    history = state["_accepted"].get(did, {}).get(aid, ())
    end = at_day(history, day)
    return end if end is not None and day <= end else None


def exploited_at(state, aid, day, known):
    since = state["advisories"][aid]["exploited_day"]
    return since is not None and since <= day and state["_flags"].get(aid, since) <= known


def record_revision(state, aid, day, advisory):
    state["advisories"][aid] = advisory
    state["_revisions"].setdefault(aid, []).append((day, advisory))
    state["_changes"].append((day, len(state["idempotency"]), aid, advisory))
    refresh_exposures(state, day, published={aid: advisory})


def record_scan(state, did, scan):
    day, high = scan["day"], state["high_day"]
    events = state["_scan_events"].setdefault(did, [])
    events.append((day, len(state["idempotency"]), None, scan))
    if day >= high:
        state["scans"][did] = scan
        remember_scan(state, did, scan)
        refresh_exposures(state, day, [did])
        return

    periods = state["_periods"].get(did, [])
    scans = state["_scans"].get(did, [])
    archive = state["_archive"].setdefault(did, [])
    if not archive or archive[-1][0] != high:
        archive.append((high, (periods, scans)))

    # The late scan follows every previously accepted event on its day.
    # Rebuild only this deployment's suffix, preserving same-day transitions.
    previous = at_day(periods, day)
    prefix = periods[:bisect_left(periods, day, key=itemgetter(0))]
    before = previous["open"].copy() if previous else {}
    prefix.append((day, {"open": before, "ids": {}}))
    state["_periods"][did] = prefix
    state["_scans"][did] = scans[:bisect_left(scans, day, key=itemgetter(0))]
    advisories = {a: record for a, history in state["_revisions"].items()
                  if (record := at_day(history, day)) is not None}
    for aid in state["advisories"]:
        state["exposures"].pop(did + "\0" + aid, None)
    for aid, (opened, due) in before.items():
        adv = advisories[aid]
        state["exposures"][did + "\0" + aid] = dict(
            deployment_id=did, advisory_id=aid, ecosystem=adv["ecosystem"],
            package=adv["package"], opened_day=opened, fix_by=due)
    local = {**state, "advisories": advisories}
    later = [event for event in events if event[0] > day]
    changes = state["_changes"]
    later.extend(changes[bisect_right(changes, day, key=itemgetter(0)):])
    for when, _, aid, record in [events[-1], *sorted(later)]:
        if aid is None:
            state["scans"][did] = record
            remember_scan(state, did, record)
            refresh_exposures(local, when, [did])
        else:
            advisories[aid] = record
            refresh_exposures(local, when, [did], {aid: record})


def remember_scan(state, did, scan):
    history = state["_scans"].setdefault(did, [])
    if history and history[-1][0] == scan["day"]:
        history.pop()
    history.append((scan["day"], scan))


def dependency_paths(state, scan):
    """Follow present edges, including unsatisfied ranges, once per root."""
    if "_via" in scan:
        return scan["_via"]
    installed = {package_id(p): state["releases"][release_id(p)] for p in scan["packages"]}
    edges = {pkg: [(pkg[0], req["package"]) for req in release.get("requires", ())
                   if (pkg[0], req["package"]) in installed]
             for pkg, release in installed.items()}
    children = {child for targets in edges.values() for child in targets}
    via = {pkg: [] for pkg in installed}
    for root in sorted(installed.keys() - children):
        stack, seen = [root], set()
        while stack:
            pkg = stack.pop()
            if pkg not in seen:
                seen.add(pkg)
                via[pkg].append(root[1])
                stack.extend(edges[pkg])
    scan["_via"] = via
    return via


def index_exposure(state, exposure, day, *, remove=False):
    # Copy only a deployment's membership on its first transition each day.
    # Version changes without closure leave the opening and deadline intact.
    did, aid = exposure["deployment_id"], exposure["advisory_id"]
    history = state["_periods"].setdefault(did, [])
    if not history or history[-1][0] != day:
        prior = history[-1][1]["open"] if history else {}
        history.append((day, {"open": prior.copy(), "ids": {}}))
    snapshot = history[-1][1]
    snapshot["ids"].clear()
    if remove:
        del snapshot["open"][aid]
    else:
        snapshot["open"][aid] = (exposure["opened_day"], exposure["fix_by"])


def refresh_exposures(state, day, deployment_ids=None, published=None):
    ids = sorted(deployment_ids if deployment_ids is not None else state["deployments"])
    for deployment_id in ids:
        if deployment_id not in state["deployments"]:
            continue
        packages = {package_id(p): p["version"] for p in current_packages(state, deployment_id)}
        for advisory_id, advisory in (published or state["advisories"]).items():
            key = deployment_id + "\u0000" + advisory_id
            version = packages.get(package_id(advisory))
            open_now = advisory.get("withdrawn_day") is None and version is not None and in_ranges(version, advisory["ranges"], advisory["ecosystem"])
            if open_now:
                if key in state["exposures"]:
                    state["exposures"][key]["version"] = version
                else:
                    state["exposures"][key] = {
                        "deployment_id": deployment_id,
                        "advisory_id": advisory_id,
                        "ecosystem": advisory["ecosystem"],
                        "package": advisory["package"],
                        "version": version,
                        "opened_day": day,
                        "fix_by": day + fix_after(advisory["severity"]),
                    }
                    index_exposure(state, state["exposures"][key], day)
            else:
                closed = state["exposures"].pop(key, None)
                if closed is not None:
                    index_exposure(state, closed, day, remove=True)


def exposure_page(state, principal, deployment, eco, after, limit, day, known):
    rows = []
    deployments = [deployment] if deployment else sorted(state["deployments"])
    for did in deployments:
        if after and did < after[0]:
            continue
        if principal["role"] == "team" and state["deployments"][did]["team_id"] != principal["team_id"]:
            continue
        periods, scans = view_at(state, did, known)
        snapshot = at_day(periods, day)
        if not snapshot or not snapshot["open"]:
            continue
        if eco not in snapshot["ids"]:
            snapshot["ids"][eco] = sorted(aid for aid in snapshot["open"]
                                          if eco is None or state["advisories"][aid]["ecosystem"] == eco)
        ids = snapshot["ids"][eco]
        start = bisect_right(ids, after[1]) if after and did == after[0] else 0
        if start == len(ids):
            continue
        scan = at_day(scans, day)
        versions = {package_id(p): p["version"] for p in scan["packages"]}
        via = dependency_paths(state, scan)
        for aid in ids[start:start + limit + 1 - len(rows)]:
            if len(rows) == limit:
                return {"exposures": rows, "has_more": True}
            advisory = state["advisories"][aid]
            pkg = package_id(advisory)
            opened, _ = snapshot["open"][aid]
            due = opened + fix_after(at_day(state["_revisions"][aid], day)["severity"])
            accepted = accepted_until(state, did, aid, day)
            rows.append({"deployment_id": did, "advisory_id": aid, "ecosystem": pkg[0],
                         "package": pkg[1], "version": versions[pkg], "via": via[pkg],
                         "opened_day": opened, "fix_by": due, "overdue": accepted is None and day > due,
                         "accepted_until": accepted, "exploited": exploited_at(state, aid, day, known)})
    return {"exposures": rows, "has_more": False}


def risk_factors(state, day):
    criticality = {did: deployment_config(dep, day)["criticality"]
                   for did, dep in state["deployments"].items()}
    scores = {aid: adv["severity"] * (10 if adv["exploited_day"] is not None
                                     and adv["exploited_day"] <= day else 1)
              for aid, adv in state["advisories"].items()}
    return criticality, scores


def fleet_summary(state, day, known):
    cache = state["_summaries"]
    if (day, known) not in cache:
        factors = {}
        for aid, history in state["_revisions"].items():
            adv = at_day(history, day)
            if adv is not None:
                flagged = exploited_at(state, aid, day, known)
                factors[aid] = (fix_after(adv["severity"]), flagged,
                                adv["severity"] * (10 if flagged else 1))
        total = overdue = exploited_open = risk = 0
        for did, dep in state["deployments"].items():
            periods, _ = view_at(state, did, known)
            snapshot = at_day(periods, day)
            if not snapshot:
                continue
            criticality = deployment_config(dep, day)["criticality"]
            accepted = state["_accepted"].get(did, {})
            total += len(snapshot["open"])
            for aid, (opened, _) in snapshot["open"].items():
                delay, flagged, score = factors[aid]
                exploited_open += flagged
                if aid in accepted and accepted_until(state, did, aid, day) is not None:
                    continue
                late = day > opened + delay
                overdue += late
                risk += criticality * score * (5 if late else 1)
        cache[day, known] = {"day": day, "open_exposures": total, "overdue": overdue,
                             "exploited_open": exploited_open, "risk": risk}
    return cache[day, known]


def plan_upgrade_closes_exposure(state, deployment_id, package, target_version, day):
    """Check an upgrade against scan evidence and advisories available by plan day.

    The current scan can be newer than a stored plan, so validate against the
    successful scan request records retained for the deployment. A matching
    /plans idempotency record alone is not evidence: that record is part of the
    imported document too.
    """
    target = parse_version(target_version)
    scan_path = re.compile(r"/deployments/([^/]+)/scans$")
    for record in state["idempotency"].values():
        if not isinstance(record, dict) or record.get("status") != 200:
            continue
        match = scan_path.fullmatch(record.get("path", "")) if isinstance(record.get("path"), str) else None
        if match is None or match.group(1) != deployment_id:
            continue
        try:
            request = json.loads(record["body"])
            response = record["response"]["deployment"]
        except (KeyError, TypeError, json.JSONDecodeError):
            continue
        scan_day = request.get("day") if isinstance(request, dict) else None
        packages = request.get("packages") if isinstance(request, dict) else None
        if (not isinstance(response, dict) or not is_int(scan_day) or scan_day > day
                or not isinstance(packages, list)
                or response.get("deployment_id") != deployment_id
                or response.get("last_scan_day") != scan_day):
            continue
        try:
            ordered_packages = sorted(packages, key=lambda item: item["package"])
        except (KeyError, TypeError):
            continue
        if response.get("packages") != ordered_packages:
            continue
        installed = None
        valid_scan = True
        for item in ordered_packages:
            if not isinstance(item, dict) or set(item) != {"package", "version"}:
                valid_scan = False
                break
            release = state["releases"].get(item["package"] + "@" + item["version"])
            if release is None or release["day"] > scan_day:
                valid_scan = False
                break
            if item["package"] == package:
                installed = item["version"]
        if not valid_scan or installed is None:
            continue
        if not isinstance(installed, str):
            continue
        try:
            installed_version = parse_version(installed)
        except APIError:
            continue
        if installed_version >= target:
            continue
        for advisory in state["advisories"].values():
            if (advisory["package"] == package
                    and advisory["published_day"] <= day
                    and in_ranges(installed, advisory["ranges"])
                    and not in_ranges(target_version, advisory["ranges"])):
                return True
    return False


def validate_reset(body):
    require_object(body, {"teams", "deployments", "feed_token", "scanner_token", "ops_token"},
                   {"teams", "deployments", "feed_token", "scanner_token", "ops_token"})
    if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
        fail(422, "validation_failed", "teams and deployments must be arrays.")
    s = empty_state()
    seen_tokens = set()
    for token in (body["feed_token"], body["scanner_token"], body["ops_token"]):
        if not nonempty_string(token) or token in seen_tokens:
            fail(422, "validation_failed", "Tokens must be unique non-empty strings.")
        seen_tokens.add(token)
    for entry in body["teams"]:
        require_object(entry, {"team_id", "token"}, {"team_id", "token"})
        team_id, token = entry["team_id"], entry["token"]
        if not valid_id(team_id) or not nonempty_string(token) or team_id in s["teams"] or token in seen_tokens:
            fail(422, "validation_failed", "Team ids and tokens must be valid, unique, non-empty strings.")
        seen_tokens.add(token)
        s["teams"][team_id] = {"team_id": team_id}
        s["tokens"][token] = {"role": "team", "team_id": team_id}
    s["tokens"][body["feed_token"]] = {"role": "feed"}
    s["tokens"][body["scanner_token"]] = {"role": "scanner"}
    s["tokens"][body["ops_token"]] = {"role": "ops"}
    s["used_tokens"] = sorted(seen_tokens)
    for entry in body["deployments"]:
        require_object(entry, {"deployment_id", "team_id", "criticality", "windows"},
                       {"deployment_id", "team_id", "criticality", "windows"})
        did, tid, crit = entry["deployment_id"], entry["team_id"], entry["criticality"]
        if not valid_id(did) or did in s["deployments"] or not valid_id(tid) or tid not in s["teams"] or not is_int(crit) or not 1 <= crit <= 5:
            fail(422, "validation_failed", "Deployment ids, team references, or criticality are invalid.")
        windows = validate_windows(entry["windows"])
        s["deployments"][did] = {
            "deployment_id": did,
            "team_id": tid,
            "history": [{"day": 0, "criticality": crit, "windows": windows}],
        }
    return s


def validate_legacy(doc):
    if not isinstance(doc, dict) or set(doc) != {"format", "state", "sha256"} or doc.get("format") != "exposure-stage-1":
        fail(422, "validation_failed", "Import is not a Stage 1 export.")
    state = doc.get("state")
    digest = hashlib.sha256(canonical(state).encode()).hexdigest()
    if digest != doc.get("sha256") or not isinstance(state, dict) or type(state.get("schema")) is not int or state["schema"] != 1:
        fail(422, "validation_failed", "Import export is malformed or failed its integrity check.")
    if canonical(state) == canonical(empty_state()):
        return empty_state()
    expected = set(empty_state())
    if set(state) != expected:
        fail(422, "validation_failed", "Import export has an invalid state shape.")
    # Validate every persisted collection and its cross-references before replacement.
    try:
        if not is_int(state["high_day"]) or state["high_day"] < 0:
            raise ValueError("invalid high day")
        high_day = state["high_day"]
        for name in ("teams", "deployments", "tokens", "releases", "advisories", "scans", "exposures", "plans", "idempotency"):
            if not isinstance(state[name], dict):
                raise ValueError("invalid collection")
        if not isinstance(state["used_tokens"], list) or any(not nonempty_string(x) for x in state["used_tokens"]):
            raise ValueError("invalid used tokens")
        if len(set(state["used_tokens"])) != len(state["used_tokens"]):
            raise ValueError("duplicate used token")
        used_tokens = set(state["used_tokens"])
        principals = set()
        for team_id, team in state["teams"].items():
            if not valid_id(team_id) or not isinstance(team, dict) or team != {"team_id": team_id}:
                raise ValueError("invalid team")
        for token, principal in state["tokens"].items():
            if not nonempty_string(token) or not isinstance(principal, dict) or principal.get("role") not in {"feed", "scanner", "ops", "team"}:
                raise ValueError("invalid token principal")
            role = principal["role"]
            expected_principal = {"role": role, "team_id": principal.get("team_id")} if role == "team" else {"role": role}
            if principal != expected_principal or (role == "team" and principal["team_id"] not in state["teams"]):
                raise ValueError("invalid token principal")
            if token not in used_tokens or principal_id(principal) in principals:
                raise ValueError("duplicate or unrecorded token")
            principals.add(principal_id(principal))
        expected_principals = {"feed", "scanner", "ops"} | {"team:" + team_id for team_id in state["teams"]}
        if principals != expected_principals:
            raise ValueError("missing active caller token")
        for deployment_id, dep in state["deployments"].items():
            if not valid_id(deployment_id) or not isinstance(dep, dict) or set(dep) != {"deployment_id", "team_id", "history"}:
                raise ValueError("invalid deployment")
            if dep["deployment_id"] != deployment_id or dep["team_id"] not in state["teams"] or not isinstance(dep["history"], list) or not dep["history"]:
                raise ValueError("invalid deployment reference or history")
            days = []
            for entry in dep["history"]:
                if not isinstance(entry, dict) or set(entry) != {"day", "criticality", "windows"}:
                    raise ValueError("invalid deployment history entry")
                if not is_int(entry["day"]) or not 0 <= entry["day"] <= high_day or not is_int(entry["criticality"]) or not 1 <= entry["criticality"] <= 5:
                    raise ValueError("invalid deployment history value")
                if entry["windows"] != validate_windows(entry["windows"]):
                    raise ValueError("non-canonical deployment windows")
                days.append(entry["day"])
            if days[0] != 0 or days != sorted(set(days)):
                raise ValueError("invalid deployment history order")
        for release_key, release in state["releases"].items():
            if not isinstance(release, dict) or set(release) != {"package", "version", "day"}:
                raise ValueError("invalid release")
            if not valid_package(release["package"]):
                raise ValueError("invalid release package")
            parse_version(release["version"])
            if release_key != release["package"] + "@" + release["version"] or not is_int(release["day"]) or not 0 <= release["day"] <= high_day:
                raise ValueError("invalid release value")
        for advisory_id, advisory in state["advisories"].items():
            required = {"advisory_id", "package", "ranges", "severity", "likelihood", "published_day", "exploited_day"}
            if not valid_id(advisory_id) or not isinstance(advisory, dict) or set(advisory) != required or advisory["advisory_id"] != advisory_id or not valid_package(advisory["package"]):
                raise ValueError("invalid advisory")
            if not isinstance(advisory["ranges"], list) or not 1 <= len(advisory["ranges"]) <= 10:
                raise ValueError("invalid advisory ranges")
            for item in advisory["ranges"]:
                validate_range(item)
            if not is_int(advisory["severity"]) or not 0 <= advisory["severity"] <= 100 or not is_int(advisory["likelihood"]) or not 0 <= advisory["likelihood"] <= 1000:
                raise ValueError("invalid advisory score")
            published = advisory["published_day"]
            exploited = advisory["exploited_day"]
            if not is_int(published) or not 0 <= published <= high_day or (exploited is not None and (not is_int(exploited) or not published <= exploited <= high_day)):
                raise ValueError("invalid advisory day")
        for deployment_id, scan in state["scans"].items():
            if deployment_id not in state["deployments"] or not isinstance(scan, dict) or set(scan) != {"day", "packages"}:
                raise ValueError("invalid scan")
            if not is_int(scan["day"]) or not 0 <= scan["day"] <= high_day or not isinstance(scan["packages"], list):
                raise ValueError("invalid scan value")
            names = []
            for item in scan["packages"]:
                if not isinstance(item, dict) or set(item) != {"package", "version"} or not valid_package(item["package"]):
                    raise ValueError("invalid scanned package")
                parse_version(item["version"])
                if item["package"] + "@" + item["version"] not in state["releases"]:
                    raise ValueError("scan references unknown release")
                names.append(item["package"])
            if names != sorted(set(names)):
                raise ValueError("duplicate or unsorted scan package")
        for exposure_key, exposure in state["exposures"].items():
            required = {"deployment_id", "advisory_id", "package", "version", "opened_day", "fix_by"}
            if not isinstance(exposure, dict) or set(exposure) != required:
                raise ValueError("invalid exposure")
            deployment_id, advisory_id = exposure["deployment_id"], exposure["advisory_id"]
            if deployment_id not in state["deployments"] or advisory_id not in state["advisories"] or exposure_key != deployment_id + "\u0000" + advisory_id:
                raise ValueError("invalid exposure reference")
            advisory = state["advisories"][advisory_id]
            if exposure["package"] != advisory["package"] or not is_int(exposure["opened_day"]) or not 0 <= exposure["opened_day"] <= high_day:
                raise ValueError("invalid exposure fields")
            if not is_int(exposure["fix_by"]) or exposure["fix_by"] != exposure["opened_day"] + fix_after(advisory["severity"]):
                raise ValueError("invalid exposure deadline")
            current = {p["package"]: p["version"] for p in current_packages(state, deployment_id)}
            if current.get(exposure["package"]) != exposure["version"] or not in_ranges(exposure["version"], advisory["ranges"]):
                raise ValueError("stale exposure")
        for plan_key, plan in state["plans"].items():
            if not isinstance(plan, dict) or set(plan) != {"day", "slots", "upgrades"}:
                raise ValueError("invalid plan")
            day = plan["day"]
            if not is_int(day) or not 0 <= day <= high_day or plan_key != str(day) or not is_int(plan["slots"]) or not 0 <= plan["slots"] <= 1000 or not isinstance(plan["upgrades"], list) or len(plan["upgrades"]) > plan["slots"]:
                raise ValueError("invalid plan value")
            request_body = canonical({"day": day, "slots": plan["slots"]})
            if not any(
                isinstance(idem, dict)
                and idem.get("path") == "/plans"
                and idem.get("body") == request_body
                and idem.get("status") == 201
                and idem.get("response") == {"plan": plan}
                for idem in state["idempotency"].values()
            ):
                raise ValueError("plan has no matching successful request")
            seen_upgrades = set()
            for upgrade in plan["upgrades"]:
                if not isinstance(upgrade, dict) or set(upgrade) != {"deployment_id", "package", "version"}:
                    raise ValueError("invalid plan upgrade")
                did, package = upgrade["deployment_id"], upgrade["package"]
                if did not in state["deployments"] or not valid_package(package) or not isinstance(upgrade["version"], str):
                    raise ValueError("invalid plan upgrade reference")
                parse_version(upgrade["version"])
                release = state["releases"].get(package + "@" + upgrade["version"])
                if release is None or release["day"] > day:
                    raise ValueError("plan references unknown release")
                # Stage 1 retains only the last window settings per day.
                # A change after planning may have overwritten that day's window.
                config = deployment_config(state["deployments"][did], day)
                changed_today = day % 7 not in config["windows"] and config["day"] == day and any(
                    row["path"] == f"/deployments/{did}/changes" and row["status"] == 200
                    and (change := json.loads(row["body"])).get("day") == day
                    and "windows" in change
                    for row in state["idempotency"].values()
                )
                if (did, package) in seen_upgrades or (day % 7 not in config["windows"] and not changed_today):
                    raise ValueError("invalid plan eligibility")
                if not plan_upgrade_closes_exposure(state, did, package, upgrade["version"], day):
                    raise ValueError("plan upgrade has no scan-backed exposure to close")
                seen_upgrades.add((did, package))
        for idem in state["idempotency"].values():
            if not isinstance(idem, dict) or set(idem) != {"path", "body", "status", "response"}:
                raise ValueError("invalid idempotency response")
            if not isinstance(idem["path"], str) or not idem["path"].startswith("/") or not isinstance(idem["body"], str):
                raise ValueError("invalid idempotency request")
            if not is_int(idem["status"]) or not 100 <= idem["status"] <= 599:
                raise ValueError("invalid idempotency status")
            parsed_body = json.loads(idem["body"])
            if not isinstance(parsed_body, dict) or canonical(parsed_body) != idem["body"]:
                raise ValueError("invalid idempotency body")
            if idem["response"] is not None and not isinstance(idem["response"], dict):
                raise ValueError("invalid idempotency response")
            if idem["status"] == 204 and idem["response"] is not None:
                raise ValueError("invalid empty response")
    except (APIError, KeyError, TypeError, ValueError, AttributeError):
        fail(422, "validation_failed", "Import export state is invalid.")
    return copy.deepcopy(state)


def validate_body(path, method, raw):
    if method not in {"POST", "PUT", "PATCH"}:
        return None
    if raw is None or raw == b"":
        fail(422, "validation_failed", "A JSON request body is required.")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        fail(422, "validation_failed", "Malformed JSON body.")
    if not isinstance(body, dict):
        fail(422, "validation_failed", "The request body must be a JSON object.")
    return body


def validate_request_body(state, path, method, body):
    """Validate request shape and field constraints before idempotency lookup."""
    if method != "POST" or body is None:
        return
    if path in ("/releases", "/yanks"):
        fields = {"ecosystem", "package", "version", "day"}
        if path == "/releases":
            fields.add("requires")
        require_object(body, fields, {"package", "version", "day"})
        requirements = body.get("requires", [])
        if not isinstance(requirements, list) or len(requirements) > 10:
            fail(422, "validation_failed", "Expected up to ten requirements.")
        seen = set()
        for req in requirements:
            require_object(req, {"package", "range"}, {"package", "range"})
            name = req["package"]
            if not valid_package(name) or name == body["package"] or name in seen:
                fail(422, "validation_failed", "Invalid or repeated dependency.")
            seen.add(name)
            validate_range(req["range"], ecosystem(body))
        if not valid_package(body["package"]):
            fail(422, "validation_failed", "Invalid package name.")
        release_id(body)
        validate_day(body)
        return
    if path == "/freezes":
        fields = {"deployment_id", "day", "from", "until"}
        require_object(body, fields, fields)
        day = validate_day(body)
        if (not valid_id(body["deployment_id"]) or not is_int(body["from"])
                or not is_int(body["until"]) or not day <= body["from"] <= body["until"]):
            fail(422, "validation_failed", "Invalid deployment or freeze interval.")
        return
    if path == "/advisories":
        fields = {"advisory_id", "package", "ranges", "severity", "likelihood", "day"}
        require_object(body, fields | {"ecosystem"}, fields)
        if not valid_id(body["advisory_id"]) or not valid_package(body["package"]):
            fail(422, "validation_failed", "Invalid advisory id or package name.")
        if not isinstance(body["ranges"], list) or not 1 <= len(body["ranges"]) <= 10:
            fail(422, "validation_failed", "Invalid advisory ranges.")
        for item in body["ranges"]:
            validate_range(item, ecosystem(body))
        if not is_int(body["severity"]) or not 0 <= body["severity"] <= 100 or not is_int(body["likelihood"]) or not 0 <= body["likelihood"] <= 1000:
            fail(422, "validation_failed", "Invalid advisory scores.")
        validate_day(body)
        return
    if path == "/acceptances":
        fields = {"deployment_id", "advisory_id", "day", "until"}
        require_object(body, fields, fields)
        day = validate_day(body)
        if (not valid_id(body["deployment_id"]) or not valid_id(body["advisory_id"])
                or not is_int(body["until"]) or body["until"] < day):
            fail(422, "validation_failed", "Invalid acceptance.")
        return
    if re.fullmatch(r"/advisories/[^/]+/amendments", path):
        require_object(body, {"day", "ranges", "severity"}, {"day"})
        validate_day(body)
        if len(body) < 2:
            fail(422, "validation_failed", "Supply ranges or severity.")
        if "severity" in body and (not is_int(body["severity"]) or not 0 <= body["severity"] <= 100):
            fail(422, "validation_failed", "Invalid advisory severity.")
        if "ranges" in body:
            if not isinstance(body["ranges"], list) or not 1 <= len(body["ranges"]) <= 10:
                fail(422, "validation_failed", "Invalid advisory ranges.")
            for item in body["ranges"]:
                validate_range(item, state["advisories"][path.split("/")[2]]["ecosystem"])
        return
    if re.fullmatch(r"/advisories/[^/]+/(withdrawal|exploited)", path):
        fields = {"day", "since"} if path.endswith("/exploited") else {"day"}
        require_object(body, fields, {"day"})
        day = validate_day(body)
        since = body.get("since", day)
        if not is_int(since) or not 0 <= since <= day:
            fail(422, "validation_failed", "Invalid exploitation day.")
        return
    if re.fullmatch(r"/deployments/[^/]+/scans", path):
        require_object(body, {"day", "packages"}, {"day", "packages"})
        validate_day(body)
        if not isinstance(body["packages"], list): fail(422, "validation_failed", "packages must be an array.")
        seen = set()
        for item in body["packages"]:
            require_object(item, {"ecosystem", "package", "version"}, {"package", "version"})
            if not valid_package(item["package"]) or package_id(item) in seen:
                fail(422, "validation_failed", "Invalid or duplicate package.")
            release_id(item)
            seen.add(package_id(item))
        return
    if re.fullmatch(r"/deployments/[^/]+/changes", path):
        require_object(body, {"day", "criticality", "windows"}, {"day"})
        if "criticality" not in body and "windows" not in body:
            fail(422, "validation_failed", "A change must include criticality or windows.")
        validate_day(body)
        if "criticality" in body and (not is_int(body["criticality"]) or not 1 <= body["criticality"] <= 5):
            fail(422, "validation_failed", "criticality must be an integer from 1 through 5.")
        if "windows" in body: validate_windows(body["windows"])
        return
    if path == "/plans":
        require_object(body, {"day", "slots"}, {"day", "slots"})
        validate_day(body)
        if not is_int(body["slots"]) or not 0 <= body["slots"] <= 1000:
            fail(422, "validation_failed", "slots must be an integer from 0 through 1000.")
        return
    if path == "/tokens":
        require_object(body, {"role", "feed", "scanner", "team_id", "token", "day"}, {"token", "day"})
        validate_day(body)
        if not nonempty_string(body["token"]): fail(422, "validation_failed", "token must be a non-empty string.")
        targets = []
        if "role" in body:
            if body["role"] not in ("team", "feed", "scanner"): fail(422, "validation_failed", "role must be team, feed, or scanner.")
            targets.append(body["role"])
        for name in ("feed", "scanner"):
            if name in body:
                if body[name] is not True: fail(422, "validation_failed", f"{name} must be true when present.")
                targets.append(name)
        if "team_id" in body and "team" not in targets and not targets:
            targets.append("team")
        if len(targets) != 1: fail(422, "validation_failed", "Name exactly one token target.")
        if targets[0] == "team" and not valid_id(body.get("team_id")):
            fail(422, "validation_failed", "team_id is required for a team token.")
        if targets[0] != "team" and "team_id" in body:
            fail(422, "validation_failed", "team_id is only valid for a team token.")


def role_allowed(method, path, principal):
    role = principal["role"]
    if path in ("/releases", "/yanks") and method == "POST": return role == "feed"
    if path in ("/freezes", "/acceptances") and method == "POST": return role in {"team", "ops"}
    if path == "/advisories" and method == "POST": return role == "feed"
    if re.fullmatch(r"/advisories/[^/]+/(?:exploited|withdrawal|amendments)", path) and method == "POST": return role == "feed"
    if re.fullmatch(r"/advisories/[^/]+", path) and method == "GET": return role == "ops"
    if re.fullmatch(r"/deployments/[^/]+/scans", path) and method == "POST": return role == "scanner"
    if re.fullmatch(r"/deployments/[^/]+/changes", path) and method == "POST": return role == "ops"
    if re.fullmatch(r"/deployments/[^/]+", path) and method == "GET": return role in {"ops", "team"}
    if path == "/exposures" and method == "GET": return role in {"ops", "team"}
    if path == "/plans" and method == "POST": return role == "ops"
    if path == "/tokens" and method == "POST": return role == "ops"
    if path == "/summary" and method == "GET": return role == "ops"
    return False


def validate_known_path(state, method, path, principal):
    aid = route_id(path, r"/advisories/([^/]+)/(?:exploited|withdrawal|amendments)")
    if aid is None:
        aid = route_id(path, r"/advisories/([^/]+)")
    if aid is not None and aid not in state["advisories"]:
        fail(404, "not_found", "Advisory not found.")
    did = route_id(path, r"/deployments/([^/]+)/scans")
    if did is None:
        did = route_id(path, r"/deployments/([^/]+)/changes")
    if did is None:
        did = route_id(path, r"/deployments/([^/]+)")
    if did is not None:
        dep = state["deployments"].get(did)
        if dep is None or (principal["role"] == "team" and dep["team_id"] != principal["team_id"]):
            fail(404, "not_found", "Deployment not found.")


def route_id(path, pattern):
    match = re.fullmatch(pattern, path)
    return match.group(1) if match else None


def oldest_fix(versions, current, advisory):
    """Jump past entire vulnerable intervals, including overlapping ranges."""
    eco = advisory["ecosystem"]
    pos = bisect_right(versions, parse_version(current, eco), key=itemgetter(0))
    while pos < len(versions):
        key, spelling = versions[pos]
        for interval in advisory["ranges"]:
            start, end = interval["introduced"], interval["fixed"]
            if start is not None and key < parse_version(start, eco):
                continue
            if end is None:
                return None
            upper = parse_version(end, eco)
            if key < upper:
                pos = bisect_left(versions, (upper,), lo=pos + 1)
                break
        else:
            return key, spelling
    return None


def plan_upgrades(state, day, slots):
    if not slots:
        return []
    available = {}
    for key, release in state["releases"].items():
        if key not in state["yanks"]:
            available.setdefault(key[:2], []).append((key[2], release["version"]))
    for versions in available.values():
        versions.sort()
    eligible = {did for did, dep in state["deployments"].items()
                if day % 7 in deployment_config(dep, day)["windows"]
                and not any(start <= day <= end for start, end in state["freezes"].get(did, []))}
    criticality, scores = risk_factors(state, day)
    # An advisory identifies one ecosystem and package. All deployments
    # running the same version therefore share the same candidate search.
    candidates = {}
    ranked = []
    for exposure in state["exposures"].values():
        did, aid = exposure["deployment_id"], exposure["advisory_id"]
        if did not in eligible or accepted_until(state, did, aid, day) is not None:
            continue
        lookup = aid, exposure["version"]
        if lookup not in candidates:
            versions = available.get(package_id(exposure), ())
            candidates[lookup] = oldest_fix(versions, lookup[1], state["advisories"][aid])
        if candidates[lookup] is not None:
            due = exposure["opened_day"] + fix_after(state["advisories"][aid]["severity"])
            weight = criticality[did] * scores[aid] * (5 if day > due else 1)
            ranked.append((-weight, did, aid, lookup))

    if ranked and any(r.get("requires") for r in state["releases"].values()):
        from planning import coordinated
        return coordinated(state, ranked, available, slots)

    upgrades, assigned, used = [], set(), set()
    shared, reuse = {}, {}
    for _, did, aid, lookup in sorted(ranked):
        advisory = state["advisories"][aid]
        eco, name = package = package_id(advisory)
        pair = did, package
        if pair in assigned:
            continue
        if len(used) == slots:
            # Once full, only the already selected non-plain targets can
            # be used. This set stays fixed for the rest of the walk.
            if package not in shared:
                continue
            if lookup not in reuse:
                reuse[lookup] = oldest_fix(shared[package], lookup[1], advisory)
            target = reuse[lookup]
            if target is None:
                continue
        else:
            target = candidates[lookup]
            slot = pair if eco == "plain" else (package, target[0])
            if eco != "plain" and slot not in used:
                shared.setdefault(package, []).append(target)
            used.add(slot)
            if len(used) == slots:
                for versions in shared.values():
                    versions.sort()
        upgrades.append({"deployment_id": did, "ecosystem": eco, "package": name, "version": target[1]})
        assigned.add(pair)
        if len(used) == slots and not shared:
            break
    return upgrades


def execute(state, method, path, query, body, principal):
    """Apply a validated request under the service lock."""
    if method == "POST":
        day = body["day"]
        if state["schema"] == 4 and path.endswith("/scans"):
            if day < max(state["_import_day"], state["high_day"] - 14):
                fail(409, "stale_time", "Scan predates the permitted history.")
        else:
            check_fresh_day(state, day)
    if path == "/releases":
        key = release_id(body)
        if key in state["releases"]:
            fail(409, "already_released", "This version is already released.")
        release = {**body, "ecosystem": ecosystem(body)}
        if state["schema"] >= 3:
            release.setdefault("requires", [])
        state["releases"][key] = release
        return 201, {"release": release}, state

    if path == "/yanks":
        key = release_id(body)
        if key not in state["releases"]:
            fail(409, "unknown_release", "Unknown release.")
        if key in state["yanks"]:
            fail(409, "already_yanked", "Release already yanked.")
        state["yanks"].add(key)
        return 200, {"yank": {**body, "ecosystem": ecosystem(body), "version": state["releases"][key]["version"]}}, state

    if path == "/freezes":
        did = body["deployment_id"]
        dep = state["deployments"].get(did)
        if not dep or (principal["role"] == "team" and principal["team_id"] != dep["team_id"]):
            fail(404, "not_found", "Deployment not found.")
        state["freezes"].setdefault(did, []).append((body["from"], body["until"]))
        return 201, {"freeze": body}, state

    if path == "/advisories":
        aid = body["advisory_id"]
        if aid in state["advisories"]:
            fail(409, "already_exists", "This advisory id already exists.")
        advisory = {**body, "ecosystem": ecosystem(body), "published_day": day, "exploited_day": None}
        del advisory["day"]
        if state["schema"] == 4:
            advisory.update(amended_day=None, withdrawn_day=None)
        record_revision(state, aid, day, advisory)
        return 201, {"advisory": advisory}, state

    if path == "/acceptances":
        did, aid = body["deployment_id"], body["advisory_id"]
        dep = state["deployments"].get(did)
        if not dep or (principal["role"] == "team" and principal["team_id"] != dep["team_id"]):
            fail(404, "not_found", "Deployment not found.")
        if did + "\0" + aid not in state["exposures"]:
            fail(409, "not_exposed", "No open exposure for this deployment and advisory.")
        history = state["_accepted"].setdefault(did, {}).setdefault(aid, [])
        history.append((day, max(body["until"], history[-1][1] if history else day)))
        acceptance = {"deployment_id": did, "advisory_id": aid, "from": day, "until": body["until"]}
        return 201, {"acceptance": acceptance}, state

    aid = route_id(path, r"/advisories/([^/]+)/(?:exploited|amendments|withdrawal)")
    if aid is not None and method == "POST":
        advisory = state["advisories"][aid]
        if advisory.get("withdrawn_day") is not None:
            fail(409, "withdrawn", "This advisory is withdrawn.")
        if path.endswith("/exploited"):
            since = body.get("since", day)
            if since < advisory["published_day"]:
                fail(409, "before_publication", "Exploitation predates publication.")
            if advisory["exploited_day"] is not None:
                fail(409, "already_exploited", "This advisory is already flagged as exploited.")
            advisory = {**advisory, "exploited_day": since}
            state["advisories"][aid] = advisory
            state["_flags"][aid] = day
        else:
            if path.endswith("/withdrawal"):
                advisory = {**advisory, "withdrawn_day": day}
            else:
                advisory = {**advisory, "amended_day": day,
                            "ranges": body.get("ranges", advisory["ranges"]),
                            "severity": body.get("severity", advisory["severity"])}
            record_revision(state, aid, day, advisory)
        return 200, {"advisory": advisory}, state

    aid = route_id(path, r"/advisories/([^/]+)")
    if aid is not None and method == "GET":
        if aid not in state["advisories"]: fail(404, "not_found", "Advisory not found.")
        return 200, {"advisory": state["advisories"][aid]}, state

    did = route_id(path, r"/deployments/([^/]+)/scans")
    if did is not None and method == "POST":
        packages = sorted(({**item, "ecosystem": ecosystem(item)} for item in body["packages"]), key=package_id)
        if any(release_id(item) not in state["releases"] for item in packages):
            fail(409, "unknown_release", "Scan contains an unknown release.")
        record_scan(state, did, {"day": day, "packages": packages})
        state["high_day"] = max(state["high_day"], day)
        return 200, {"deployment": deployment_view(state, did)}, state

    did = route_id(path, r"/deployments/([^/]+)/changes")
    if did is not None and method == "POST":
        allowed = {"day", "criticality", "windows"}
        require_object(body, allowed, {"day"})
        if "criticality" not in body and "windows" not in body: fail(422, "validation_failed", "A change must include criticality or windows.")
        day = validate_day(body)
        if "criticality" in body and (not is_int(body["criticality"]) or not 1 <= body["criticality"] <= 5):
            fail(422, "validation_failed", "criticality must be an integer from 1 through 5.")
        new_windows = validate_windows(body["windows"]) if "windows" in body else None
        check_fresh_day(state, day)
        dep = state["deployments"].get(did)
        if dep is None: fail(404, "not_found", "Deployment not found.")
        before = deployment_config(dep, day)
        item = {"day": day, "criticality": body.get("criticality", before["criticality"]),
                "windows": new_windows if new_windows is not None else list(before["windows"])}
        history = [h for h in dep["history"] if h["day"] != day]
        history.append(item)
        dep["history"] = sorted(history, key=lambda h: h["day"])
        state["high_day"] = max(state["high_day"], day)
        return 200, {"deployment": deployment_view(state, did)}, state

    did = route_id(path, r"/deployments/([^/]+)")
    if did is not None and method == "GET":
        dep = state["deployments"].get(did)
        if dep is None: fail(404, "not_found", "Deployment not found.")
        if principal["role"] == "team" and dep["team_id"] != principal["team_id"]:
            fail(404, "not_found", "Deployment not found.")
        return 200, {"deployment": deployment_view(state, did, read_day(state, query))}, state

    if path == "/exposures" and method == "GET":
        p = query
        raw_limit = p.get("limit", ["100"])[0]
        if not re.fullmatch(r"[0-9]+", raw_limit): fail(422, "validation_failed", "limit must be an integer from 1 through 500.")
        limit = int((raw_limit.lstrip("0") or "0")[:4])
        if not 1 <= limit <= 500: fail(422, "validation_failed", "limit must be an integer from 1 through 500.")
        deployment_filter = p.get("deployment_id", [None])[0]
        if deployment_filter is not None:
            if not valid_id(deployment_filter): fail(422, "validation_failed", "Invalid deployment_id.")
            dep = state["deployments"].get(deployment_filter)
            if dep is None or (principal["role"] == "team" and dep["team_id"] != principal["team_id"]):
                fail(404, "not_found", "Deployment not found.")
        after = p.get("after", [None])[0]
        if after is not None:
            parts = after.split("/")
            if len(parts) != 2 or not valid_id(parts[0]) or not valid_id(parts[1]):
                fail(422, "validation_failed", "after must be two valid ids separated by a slash.")
            after_key = (parts[0], parts[1])
        else:
            after_key = None
        eco = p.get("ecosystem", [None])[0]
        if eco is not None and eco not in ECOSYSTEMS:
            fail(422, "validation_failed", "Unknown ecosystem.")
        return 200, exposure_page(state, principal, deployment_filter, eco, after_key, limit, *read_time(state, query)), state

    if path == "/plans" and method == "POST":
        require_object(body, {"day", "slots"}, {"day", "slots"})
        day = validate_day(body)
        if not is_int(body["slots"]) or not 0 <= body["slots"] <= 1000:
            fail(422, "validation_failed", "slots must be an integer from 0 through 1000.")
        check_fresh_day(state, day)
        plan_key = str(day)
        if plan_key in state["plans"]: fail(409, "already_planned", "A plan already exists for this day.")
        upgrades = plan_upgrades(state, day, body["slots"])
        plan = {"day": day, "slots": body["slots"], "upgrades": upgrades}
        state["plans"][plan_key] = plan
        state["high_day"] = max(state["high_day"], day)
        return 201, {"plan": plan}, state

    if path == "/tokens" and method == "POST":
        allowed = {"role", "feed", "scanner", "team_id", "token", "day"}
        require_object(body, allowed, {"token", "day"})
        day = validate_day(body)
        targets = []
        if "role" in body:
            if body["role"] not in ("team", "feed", "scanner"): fail(422, "validation_failed", "role must be team, feed, or scanner.")
            targets.append(body["role"])
        for name in ("feed", "scanner"):
            if name in body:
                if body[name] is not True: fail(422, "validation_failed", f"{name} must be true when present.")
                targets.append(name)
        if "team_id" in body and "team" not in targets and not targets:
            targets.append("team")
        if len(targets) != 1: fail(422, "validation_failed", "Name exactly one token target.")
        target = targets[0]
        team_id = body.get("team_id")
        if target == "team":
            if not valid_id(team_id): fail(422, "validation_failed", "team_id is required for a team token.")
        elif "team_id" in body:
            fail(422, "validation_failed", "team_id is only valid for a team token.")
        if not nonempty_string(body["token"]): fail(422, "validation_failed", "token must be a non-empty string.")
        check_fresh_day(state, day)
        if target == "team":
            if team_id not in state["teams"]: fail(404, "not_found", "Team not found.")
        token = body["token"]
        if token in state["used_tokens"]: fail(409, "token_taken", "This token has been used before.")
        if target == "team":
            for old, who in list(state["tokens"].items()):
                if who == {"role": "team", "team_id": team_id}: del state["tokens"][old]
            state["tokens"][token] = {"role": "team", "team_id": team_id}
            response = {"token": {"team_id": team_id, "day": day}}
        else:
            for old, who in list(state["tokens"].items()):
                if who == {"role": target}: del state["tokens"][old]
            state["tokens"][token] = {"role": target}
            response = {"token": {"role": target, "day": day}}
        state["used_tokens"].append(token)
        state["used_tokens"] = sorted(set(state["used_tokens"]))
        state["high_day"] = max(state["high_day"], day)
        return 200, response, state

    if path == "/summary" and method == "GET":
        return 200, fleet_summary(state, *read_time(state, query)), state

    fail(404, "not_found", "Path not found.")


def deployment_view(state, did, day=None):
    if day is None:
        day = state["high_day"]
    dep = state["deployments"][did]
    config = deployment_config(dep, day)
    scan = at_day(state["_scans"].get(did, ()), day)
    return {"deployment_id": did, "team_id": dep["team_id"], "criticality": config["criticality"],
            "windows": config["windows"], "packages": scan["packages"] if scan else [],
            "last_scan_day": scan["day"] if scan else None}


def parse_auth_header(header):
    if not isinstance(header, str): return None
    match = re.fullmatch(r"Bearer (.+)", header)
    return match.group(1) if match else None


def bootstrap(base, schema=4):
    """Replay older journals under their original rules before upgrading live data."""
    formats = {"exposure-stage-2": 2, "exposure-stage-3": 3}
    source = formats.get(base.get("format")) if isinstance(base, dict) else None
    if source is not None and source < schema:
        state = restore(checked_entries(base), source)
        state["schema"] = schema
        state["_import_day"] = state["high_day"]
        if source == 2:
            state["_floor"] = state["high_day"]
            state["releases"] = {k: {**r, "requires": []} for k, r in state["releases"].items()}
        if schema == 4:
            state["advisories"] = {k: {**a, "amended_day": None, "withdrawn_day": None}
                                   for k, a in state["advisories"].items()}
        return state
    if base is None:
        state = empty_state()
    elif isinstance(base, dict) and set(base) == {"reset"}:
        state = validate_reset(base["reset"])
    else:
        state = validate_legacy(base)
        for collection in ("releases", "advisories", "exposures"):
            for record in state[collection].values():
                record["ecosystem"] = "plain"
        for scan in state["scans"].values():
            for item in scan["packages"]:
                item["ecosystem"] = "plain"
        for plan in state["plans"].values():
            for upgrade in plan["upgrades"]:
                upgrade["ecosystem"] = "plain"
    state["releases"] = {release_id(r): r for r in state["releases"].values()}
    state.update(schema=schema, yanks=set(), freezes={}, _scans={},
                 _archive={}, _scan_events={}, _changes=[], _accepted={}, _flags={},
                 _revisions={}, _import_day=state["high_day"],
                 _periods={}, _summaries={}, _floor=state["high_day"])
    for aid, adv in state["advisories"].items():
        if schema == 4:
            adv.update(amended_day=None, withdrawn_day=None)
        state["_revisions"][aid] = [(adv["published_day"], adv)]
    if schema >= 3:
        for release in state["releases"].values():
            release["requires"] = []
    for did, scan in state["scans"].items():
        remember_scan(state, did, scan)
    for exposure in state["exposures"].values():
        index_exposure(state, exposure, state["high_day"])
    return state


def apply_event(state, event):
    # Only first attempts enter the journal. Replaying them in acceptance
    # order restores both successes and refusals, even after token rotation.
    scope, key, path, body = event
    scoped = scope + "\0" + key
    if scoped in state["idempotency"]:
        raise ValueError("duplicate request")
    role, _, team = scope.partition(":")
    principal = {"role": role}
    if role == "team":
        principal["team_id"] = team
    try:
        status, value, _ = execute(state, "POST", path, {}, body, principal)
        state["high_day"] = max(state["high_day"], body["day"])
        state["_summaries"].clear()
    except APIError as exc:
        status, value = error(exc.status, exc.code, exc.message)
    state["idempotency"][scoped] = {"path": path, "body": canonical(body),
                                   "status": status, "response": value}
    return status, value


def restore(entries, schema=4):
    if not isinstance(entries, list) or not entries:
        raise ValueError("missing base")
    state = bootstrap(entries[0], schema)
    callers = {principal_id(p): p for p in state["tokens"].values()}
    for event in entries[1:]:
        if not isinstance(event, list) or len(event) != 4:
            raise ValueError("invalid event")
        scope, key, path, body = event
        principal = callers[scope]
        if (not isinstance(key, str) or not 1 <= len(key) <= 200
                or not isinstance(path, str) or not role_allowed("POST", path, principal)
                or not isinstance(body, dict)):
            raise ValueError("invalid request")
        if schema < 4 and (path == "/acceptances" or path.endswith(("/amendments", "/withdrawal"))
                           or (path.endswith("/exploited") and "since" in body)):
            raise ValueError("Unsupported legacy event")
        if schema == 2 and path == "/releases" and "requires" in body:
            raise ValueError("Stage 2 cannot declare requirements")
        validate_known_path(state, "POST", path, principal)
        validate_request_body(state, path, "POST", body)
        apply_event(state, event)
    return state


def export_doc():
    entries = [json.loads(row[0]) for row in DB.execute("SELECT entry FROM journal ORDER BY seq")]
    digest = hashlib.sha256(canonical(entries).encode()).hexdigest()
    return {"format": "exposure-stage-4", "state": entries, "sha256": digest}


def checked_entries(doc):
    fields = {"format", "state", "sha256"}
    require_object(doc, fields, fields)
    if hashlib.sha256(canonical(doc["state"]).encode()).hexdigest() != doc["sha256"]:
        raise ValueError("invalid export")
    return doc["state"]


def import_doc(doc):
    try:
        if doc.get("format") in ("exposure-stage-1", "exposure-stage-2", "exposure-stage-3"):
            entries = [doc]
        elif doc.get("format") == "exposure-stage-4":
            entries = checked_entries(doc)
        else:
            raise ValueError("unknown export")
        return restore(entries), entries
    except (APIError, KeyError, TypeError, ValueError, AttributeError, RecursionError, IndexError):
        fail(422, "validation_failed", "Invalid exposure export.")


def replace_state(entries, state):
    global STATE
    with DB:
        DB.execute("DELETE FROM journal")
        DB.executemany("INSERT INTO journal(entry) VALUES (?)", ((canonical(e),) for e in entries))
    STATE = state


DB = db_connect()
DB.isolation_level = "IMMEDIATE"
if not DB.execute("SELECT 1 FROM journal LIMIT 1").fetchone():
    replace_state([None], bootstrap(None))
else:
    STATE = restore(export_doc()["state"])


def dispatch(method, path, query, headers, raw):
    global STATE
    if path == "/_test/export" and method == "GET":
        return 200, export_doc()
    if path in ("/_test/reset", "/_test/import") and method == "POST":
        body = validate_body(path, method, raw)
        if path == "/_test/reset":
            base = {"reset": body}
            replace_state([base], bootstrap(base))
        else:
            state, entries = import_doc(body)
            replace_state(entries, state)
        return 204, None

    principal = caller_for_token(STATE, parse_auth_header(headers.get("Authorization")))
    if principal is None:
        fail(401, "unauthenticated", "A valid bearer token is required.")
    if not role_allowed(method, path, principal):
        fail(403, "forbidden", "This caller may not perform this operation.")
    validate_known_path(STATE, method, path, principal)
    if method == "GET":
        return execute(STATE, method, path, query, None, principal)[:2]

    body = validate_body(path, method, raw)
    validate_request_body(STATE, path, method, body)
    key = headers.get("Idempotency-Key", "")
    if not 1 <= len(key) <= 200:
        fail(422, "validation_failed", "Idempotency-Key must contain 1 through 200 characters.")
    scope = principal_id(principal)
    prior = STATE["idempotency"].get(scope + "\0" + key)
    if prior is not None:
        if prior["path"] != path or prior["body"] != canonical(body):
            fail(409, "idempotency_key_reuse", "This key was used for a different request.")
        return prior["status"], prior["response"]

    event = [scope, key, path, body]
    try:
        result = apply_event(STATE, event)
        with DB:
            DB.execute("INSERT INTO journal(entry) VALUES (?)", (canonical(event),))
        return result
    except Exception:
        # No other request can observe an uncommitted change under LOCK.
        STATE = restore(export_doc()["state"])
        raise


DASHBOARD = Path(__file__).with_name("dashboard.html").read_bytes()

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ExposureStage3"

    def log_message(self, fmt, *args):
        return

    def send_json(self, status, value):
        body = b"" if value is None else canonical(value).encode("utf-8")
        self.send_response(status)
        if value is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def handle_request(self):
        try:
            parsed = urlsplit(self.path)
            path = parsed.path
            query = parse_qs(parsed.query, keep_blank_values=True)
            length = self.headers.get("Content-Length", "0")
            if not re.fullmatch(r"[0-9]{1,12}", length):
                fail(422, "validation_failed", "Invalid Content-Length.")
            raw = self.rfile.read(int(length)) if int(length) else None
            if self.command == "GET" and path == "/dashboard":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(DASHBOARD)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(DASHBOARD)
                return
            if self.command == "GET" and path == "/health":
                self.send_json(200, {"status": "ok"})
                return
            with LOCK:
                status, value = dispatch(self.command, path, query, self.headers, raw)
            self.send_json(status, value)
        except APIError as exc:
            self.send_json(exc.status, {"error": {"code": exc.code, "message": exc.message}})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            self.send_json(500, {"error": {"code": "internal_error", "message": "The request could not be completed."}})

    do_GET = handle_request
    do_POST = handle_request


class Server(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True
    allow_reuse_address = True


def main():
    port = int(os.environ.get("PORT", "8080"))
    server = Server(("0.0.0.0", port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
