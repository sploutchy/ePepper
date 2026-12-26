import datetime

import pytest

import security_updates as su


def alert(package="Pillow", patched="13.0.0", path="server/requirements.txt", **extra):
    return {
        "number": 1,
        "created_at": "2026-10-23T03:00:35Z",
        "dependency": {"package": {"name": package}, "manifest_path": path},
        "security_vulnerability": {
            "first_patched_version": {"identifier": patched} if patched else None
        },
        **extra,
    }


def run(name="test", conclusion="success", app="github-actions"):
    return {"name": name, "conclusion": conclusion, "app": {"slug": app}}


def test_pin_bumps_reads_raised_pins():
    old = "fastapi==0.1.0\nPillow==12.3.0\n"
    assert su.pin_bumps(old, "fastapi==0.1.0\nPillow==13.0.0\n") == {"pillow": "13.0.0"}


@pytest.mark.parametrize("new", [
    "Pillow==12.2.0\n",               # downgrade
    "Pillow==13.0.0rc1\n",            # pre-release
    "Pi11ow==13.0.0\n",               # different package
    "Pillow>=13.0.0\n",               # no longer pinned
    "Pillow==13.0.0\nextra==1.0\n",   # new dependency
])
def test_pin_bumps_rejects_anything_else(new):
    assert su.pin_bumps("Pillow==12.3.0\n", new) is None


@pytest.mark.parametrize("bumps, alerts, expected", [
    ({"pillow": "13.0.0"}, [alert()], True),
    ({"pillow": "13.0"}, [alert()], True),
    ({"pillow": "12.10.0"}, [alert(patched="12.9.0")], True),
    ({"pillow": "12.9.0"}, [alert()], False),
    ({"fastapi": "1.0.0"}, [alert()], False),
    ({"pillow": "13.0.0"}, [alert(patched=None)], False),
    ({"pillow": "13.0.0"}, [alert(path="other/requirements.txt")], False),
    ({"pillow": "13.0.0"}, [], False),
])
def test_fixes_alert(bumps, alerts, expected):
    assert su.fixes_alert(bumps, alerts) is expected


@pytest.mark.parametrize("runs, expected", [
    ([run(), run("deploy", "skipped")], True),
    ([], False),
    ([run("deploy", "skipped")], False),
    ([run(conclusion=None)], False),
    ([run(), run("build", "failure")], False),
    ([run(app="someone-else")], False),
])
def test_tests_green(runs, expected):
    assert su.tests_green(runs) is expected


def test_overdue_waits_three_days():
    created = datetime.datetime(2026, 10, 23, 3, 0, 35, tzinfo=datetime.timezone.utc)
    day = datetime.timedelta(days=1)
    assert su.overdue([alert()], created + 2 * day) == []
    assert su.overdue([alert()], created + 3 * day) == [1]


# --- merge_one / remind against a fake GitHub ------------------------------

REPO = "o/r"


@pytest.fixture
def github(monkeypatch):
    import base64

    commit = {"sha": "head", "author": {"id": su.DEPENDABOT_ID},
              "commit": {"verification": {"verified": True}}}
    pr = {"number": 7, "draft": False, "user": {"id": su.DEPENDABOT_ID},
          "head": {"sha": "head", "repo": {"full_name": REPO}},
          "base": {"ref": "main", "repo": {"full_name": REPO}}}

    def content(text):
        return {"content": base64.b64encode(text.encode()).decode()}

    routes = {
        f"repos/{REPO}/pulls?state=open&base=main&per_page=100": [pr],
        f"repos/{REPO}/pulls/7/commits?per_page=100": [commit],
        f"repos/{REPO}/pulls/7/files?per_page=100": [{"filename": "server/requirements.txt"}],
        f"repos/{REPO}/compare/main...head": {"merge_base_commit": {"sha": "base"}},
        f"repos/{REPO}/contents/server/requirements.txt?ref=base": content("Pillow==12.3.0\n"),
        f"repos/{REPO}/contents/server/requirements.txt?ref=head": content("Pillow==13.0.0\n"),
        f"repos/{REPO}/commits/head/check-runs?per_page=100": {"check_runs": [run()]},
        f"repos/{REPO}/pulls/7": {"mergeable": True},
        f"repos/{REPO}/issues?state=open&creator=github-actions[bot]&per_page=100": [],
    }
    writes = []

    def api(path, method="GET", **fields):
        if method == "GET":
            return routes[path]
        writes.append((method, path.removeprefix(f"repos/{REPO}/"), fields))

    monkeypatch.setattr(su, "api", api)
    return routes, writes


def test_merges_then_deploys(github):
    _, writes = github
    su.merge_one(REPO, [alert()], dry_run=False)
    assert writes == [
        ("PUT", "pulls/7/merge", {"merge_method": "squash", "sha": "head"}),
        ("POST", "actions/workflows/deploy.yml/dispatches", {"ref": "main"}),
    ]


@pytest.mark.parametrize("path, value", [
    ("pulls/7/files?per_page=100", [{"filename": ".github/workflows/firmware.yml"}]),
    ("pulls/7/commits?per_page=100", [{"sha": "head", "author": {"id": 1},
                                       "commit": {"verification": {"verified": True}}}]),
    ("commits/head/check-runs?per_page=100", {"check_runs": [run(conclusion="failure")]}),
    ("pulls/7", {"mergeable": False}),
])
def test_leaves_other_prs_alone(github, path, value):
    routes, writes = github
    routes[f"repos/{REPO}/{path}"] = value
    su.merge_one(REPO, [alert()], dry_run=False)
    assert writes == []


def test_reminder_opens_once_and_closes(github):
    routes, writes = github
    su.remind(REPO, [alert()], dry_run=False)
    method, path, fields = writes.pop()
    assert (method, path) == ("POST", "issues")
    assert "pillow" not in fields["body"].lower()

    issues = f"repos/{REPO}/issues?state=open&creator=github-actions[bot]&per_page=100"
    routes[issues] = [{"number": 9, "title": su.ISSUE_TITLE, "body": fields["body"]}]
    su.remind(REPO, [alert()], dry_run=False)
    assert writes == []

    su.remind(REPO, [], dry_run=False)
    assert writes == [("PATCH", "issues/9", {"state": "closed"})]
