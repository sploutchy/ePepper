"""Merge Dependabot's serious security fixes and deploy them.

Run by .github/workflows/security-updates.yml. Each run:

1. Merges at most one Dependabot PR that only bumps pins in
   server/requirements*.txt, has green tests, and resolves an open high or
   critical alert, then dispatches deploy.yml. (A merge made with
   GITHUB_TOKEN doesn't trigger push workflows, a dispatch does.)
2. Keeps a reminder issue open while a serious alert is older than
   REMIND_AFTER_DAYS. The repo is public and alerts are not, so neither the
   issue nor the log names the affected package.

`--dry-run` prints the decisions without changing anything.
"""

import argparse
import base64
import datetime
import json
import os
import re
import subprocess
import time

DEPENDABOT_ID = 49699333
REQUIREMENTS = {"server/requirements.txt", "server/requirements-dev.txt"}
REMIND_AFTER_DAYS = 3
ISSUE_TITLE = "Serious security alerts need a look"

_PIN = re.compile(r"^([A-Za-z0-9._-]+)==(\S+)$")


def api(path, method="GET", **fields):
    cmd = ["gh", "api", path, "-X", method]
    if fields:
        cmd += ["--input", "-"]
    out = subprocess.run(
        cmd, input=json.dumps(fields) if fields else None,
        check=True, text=True, stdout=subprocess.PIPE,
    ).stdout
    return json.loads(out) if out.strip() else None


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def version(text):
    """Comparable tuple for a plain release number, None for anything else."""
    if not text or not re.fullmatch(r"\d+(\.\d+)*", text):
        return None
    parts = [int(p) for p in text.split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def pin_bumps(old, new):
    """{package: new version} if the files differ only by raised pins, else None."""
    old_lines, new_lines = old.splitlines(), new.splitlines()
    if len(old_lines) != len(new_lines):
        return None
    bumps = {}
    for before, after in zip(old_lines, new_lines):
        if before == after:
            continue
        a, b = _PIN.match(before.strip()), _PIN.match(after.strip())
        if not a or not b or normalize(a[1]) != normalize(b[1]):
            return None
        va, vb = version(a[2]), version(b[2])
        if va is None or vb is None or vb <= va:
            return None
        bumps[normalize(b[1])] = b[2]
    return bumps


def fixes_alert(bumps, alerts):
    for alert in alerts:
        if alert["dependency"]["manifest_path"] not in REQUIREMENTS:
            continue
        patched = alert["security_vulnerability"]["first_patched_version"]
        needed = version(patched["identifier"]) if patched else None
        got = version(bumps.get(normalize(alert["dependency"]["package"]["name"])))
        if needed is not None and got is not None and got >= needed:
            return True
    return False


def tests_green(check_runs):
    runs = [r for r in check_runs if r["app"]["slug"] == "github-actions"]
    return (
        any(r["name"] == "test" and r["conclusion"] == "success" for r in runs)
        and all(r["conclusion"] in ("success", "skipped", "neutral") for r in runs)
    )


def file_at(repo, path, ref):
    return base64.b64decode(
        api(f"repos/{repo}/contents/{path}?ref={ref}")["content"]
    ).decode()


def skip_reason(repo, pr, alerts):
    """Why this PR must wait for a person, or None when it can be merged."""
    if pr["draft"]:
        return "draft"
    if (pr["head"]["repo"] or {}).get("full_name") != pr["base"]["repo"]["full_name"]:
        return "comes from a fork"
    number, sha = pr["number"], pr["head"]["sha"]

    commits = api(f"repos/{repo}/pulls/{number}/commits?per_page=100")
    if commits[-1]["sha"] != sha or not all(
        (c["author"] or {}).get("id") == DEPENDABOT_ID
        and c["commit"]["verification"]["verified"]
        for c in commits
    ):
        return "has commits that aren't Dependabot's"

    files = {f["filename"] for f in api(f"repos/{repo}/pulls/{number}/files?per_page=100")}
    if not files or not files <= REQUIREMENTS:
        return "changes more than the server requirements"

    # Compare with the commit the branch forked from, so pins that moved on
    # main since then don't look like downgrades.
    base = api(f"repos/{repo}/compare/{pr['base']['ref']}...{sha}")["merge_base_commit"]["sha"]
    bumps = {}
    for path in sorted(files):
        changed = pin_bumps(file_at(repo, path, base), file_at(repo, path, sha))
        if changed is None:
            return "does more than raise pinned versions"
        bumps.update(changed)
    if not fixes_alert(bumps, alerts):
        return "doesn't fix a high or critical alert"

    checks = api(f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
    if not tests_green(checks["check_runs"]):
        return "tests aren't green"

    # GitHub computes mergeability lazily: null means "ask again".
    for _ in range(5):
        mergeable = api(f"repos/{repo}/pulls/{number}")["mergeable"]
        if mergeable is not None:
            break
        time.sleep(3)
    return None if mergeable else "conflicts with main"


def merge_one(repo, alerts, dry_run):
    """Merge the first eligible PR. The next one waits for the next run, so
    each deploy carries one change and can be rolled back on its own."""
    for pr in api(f"repos/{repo}/pulls?state=open&base=main&per_page=100"):
        if pr["user"]["id"] != DEPENDABOT_ID:
            continue
        reason = skip_reason(repo, pr, alerts)
        if reason:
            print(f"PR {pr['number']}: left alone, {reason}")
            continue
        print(f"PR {pr['number']}: merging and deploying")
        if not dry_run:
            # `sha` makes GitHub refuse if the branch moved since the checks.
            api(f"repos/{repo}/pulls/{pr['number']}/merge", "PUT",
                merge_method="squash", sha=pr["head"]["sha"])
            api(f"repos/{repo}/actions/workflows/deploy.yml/dispatches", "POST", ref="main")
        return


def overdue(alerts, now):
    limit = now - datetime.timedelta(days=REMIND_AFTER_DAYS)
    return sorted(
        a["number"] for a in alerts
        if datetime.datetime.fromisoformat(a["created_at"]) <= limit
    )


def remind(repo, alerts, dry_run):
    numbers = overdue(alerts, datetime.datetime.now(datetime.timezone.utc))
    issue = next(
        (i for i in api(f"repos/{repo}/issues?state=open&creator=github-actions[bot]&per_page=100")
         if i["title"] == ISSUE_TITLE), None,
    )
    print(f"Overdue alerts: {len(numbers)}")
    if dry_run:
        return
    if not numbers:
        if issue:
            api(f"repos/{repo}/issues/{issue['number']}", "PATCH", state="closed")
        return

    marker = f"<!-- alerts: {' '.join(map(str, numbers))} -->"
    body = (
        f"At least one high or critical security alert has been open for more than "
        f"{REMIND_AFTER_DAYS} days without an automatic fix.\n\n"
        f"See the [open alerts](https://github.com/{repo}/security/dependabot). "
        f"This issue closes itself once they are resolved.\n\n{marker}"
    )
    if issue is None:
        api(f"repos/{repo}/issues", "POST", title=ISSUE_TITLE, body=body,
            assignees=[repo.split("/")[0]])
        return
    known = re.search(r"<!-- alerts: ([\d ]*) -->", issue["body"] or "")
    seen = set(map(int, known[1].split())) if known else set()
    if set(numbers) != seen:
        api(f"repos/{repo}/issues/{issue['number']}", "PATCH", body=body)
    if set(numbers) - seen:
        # Edits are silent, a comment notifies.
        api(f"repos/{repo}/issues/{issue['number']}/comments", "POST",
            body="Another serious alert is now overdue.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    dry_run = parser.parse_args().dry_run
    repo = os.environ["GITHUB_REPOSITORY"]
    alerts = api(f"repos/{repo}/dependabot/alerts?state=open&severity=high,critical&per_page=100")
    # Reminder first: a failed merge must not suppress it.
    remind(repo, alerts, dry_run)
    merge_one(repo, alerts, dry_run)


if __name__ == "__main__":
    main()
