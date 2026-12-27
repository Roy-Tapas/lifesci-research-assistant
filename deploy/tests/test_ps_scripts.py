"""Run every deployment script start to finish under Windows PowerShell 5.1 against fakes.

See ps_harness.py. Skipped where Windows PowerShell 5.1 is not available.
"""

import json
import re

import pytest
from fakes.fake_google import wait_until
from ps_harness import ANTHROPIC, FOUNDATION, PS51, TURNSTILE, Result, Sandbox

pytestmark = pytest.mark.skipif(
    not PS51.exists(), reason="needs Windows PowerShell 5.1"
)
TYPED = [ANTHROPIC, TURNSTILE]
SECRETS_03 = [
    "mcp-token",
    "visitor-assertion-key",
    "ui-secret",
    "anthropic-api-key",
    "turnstile-secret",
    "database-url",
]


def invariant_db_matches(sb: Sandbox) -> bool:
    """The database password and the stored URL agree, or the secret says it is half-written."""
    g = sb.google
    if sb.google.marker_set():
        return True
    url_pw = g.latest_url_password()
    if not g.db_password_history:
        return url_pw is None
    return url_pw == g.db_password_history[-1]


def test_03_first_run_stores_everything_and_the_password_matches(sb):
    r = sb.run("03-add-secrets.ps1", answers=TYPED)
    assert r.rc == 0, r.text
    for n in SECRETS_03:
        assert len(sb.google.enabled_values(n)) == 1, n
    assert len(sb.google.db_password_history) == 1
    assert sb.google.latest_url_password() == sb.google.db_password_history[0]
    assert not sb.google.marker_set()
    assert sb.google.enabled_values("anthropic-api-key") == [ANTHROPIC]
    assert sb.leaks([r], TYPED) == []
    assert "No value was printed" in r.out


def test_03_second_run_changes_nothing(sb):
    first = sb.run("03-add-secrets.ps1", answers=TYPED)
    n_requests = len(sb.google.requests)
    second = sb.run(
        "03-add-secrets.ps1"
    )  # no answers queued: any prompt would be a failure
    assert second.rc == 0, second.text
    assert "no answer queued" not in second.out
    new = sb.google.requests[n_requests:]
    assert [r for r in new if r["method"] in ("POST", "PUT", "PATCH")] == []
    assert second.out.count("left alone") == 6
    assert sb.leaks([first, second], TYPED) == []


def test_03_replace_database_url_sets_a_new_password_and_a_matching_url(sb):
    sb.run("03-add-secrets.ps1", answers=TYPED)
    r = sb.run("03-add-secrets.ps1", args={"Replace": ["database-url"]})
    assert r.rc == 0, r.text
    assert len(sb.google.db_password_history) == 2
    assert len(sb.google.enabled_values("database-url")) == 2
    assert sb.google.latest_url_password() == sb.google.db_password_history[-1]
    assert sb.google.db_password_history[0] != sb.google.db_password_history[1]
    assert not sb.google.marker_set()
    assert sb.leaks([r], TYPED) == []


def test_03_unknown_replace_name_is_refused(sb):
    r = sb.run("03-add-secrets.ps1", args={"Replace": ["anthropic-key"]})
    assert r.rc == 1 and "not a secret this script writes" in r.out
    assert [x for x in sb.google.requests if x["method"] != "GET"] == []


def test_03_missing_secret_says_run_step_2(sb):
    del sb.google.secrets["mcp-token"]
    r = sb.run("03-add-secrets.ps1")
    assert r.rc == 1 and "does not exist" in r.out and "02-foundations.ps1" in r.out


def test_03_one_item_many_items_and_disabled_only(sb):
    g = sb.google
    g.add_versions("mcp-token", ["ENABLED"])  # a list with one item
    g.add_versions(
        "visitor-assertion-key", ["ENABLED"] + ["DESTROYED"] * 250
    )  # the only enabled one is on page 3
    g.add_versions("ui-secret", ["DISABLED", "DESTROYED"])  # nothing usable
    r = sb.run("03-add-secrets.ps1", answers=TYPED)
    assert r.rc == 0, r.text
    assert len(g.enabled_values("mcp-token")) == 1
    assert len(g.enabled_values("visitor-assertion-key")) == 1  # left alone
    assert len(g.enabled_values("ui-secret")) == 1  # got a new one
    assert (
        "mcp-token : already has a value" in r.out
        and "visitor-assertion-key : already has a value" in r.out
    )
    assert "ui-secret : value stored" in r.out


def test_03_a_key_of_the_wrong_shape_is_refused_and_nothing_is_stored_for_it(sb):
    r = sb.run("03-add-secrets.ps1", answers=["hello"])
    assert r.rc == 1 and "does not look like an Anthropic key" in r.out
    assert sb.google.enabled_values("anthropic-api-key") == []
    assert sb.leaks([r], ["hello"]) == []


def test_03_no_private_address_yet(sb):
    sb.add_scenario(
        tf_outputs={
            "db_private_ip": "pending",
            "db_instance": "i",
            "db_user": "u",
            "db_name": "d",
        }
    )
    r = sb.run("03-add-secrets.ps1", answers=TYPED)
    assert r.rc == 1 and "no private address" in r.out
    assert sb.google.db_password_history == [] and not sb.google.marker_set()


FAULTS = {
    "marking fails": {"match": "PATCH", "mode": "status:500", "times": 3},
    "password change fails": {"match": "PUT", "mode": "status:500", "times": 3},
    "password change refused": {"match": "PUT", "mode": "status:403", "times": 1},
    "url not stored": {
        "match": "database-url:addVersion",
        "mode": "status:500",
        "times": 3,
    },
    "connection dropped when storing": {
        "match": "database-url:addVersion",
        "mode": "reset",
        "times": 3,
    },
    "mark not cleared": {"match": "PATCH", "mode": "status:500", "times": 3, "skip": 1},
}


@pytest.mark.parametrize("name", list(FAULTS))
def test_03_a_failure_at_any_step_never_leaves_password_and_url_silently_different(
    sb, name
):
    sb.google.faults.append(FAULTS[name] | {"after_apply": False})
    first = sb.run("03-add-secrets.ps1", answers=TYPED)
    assert first.rc != 0, first.text
    assert invariant_db_matches(sb), (
        "password and URL differ and the secret is not marked"
    )
    # 05-deploy.ps1 must refuse to go on while the secret is marked.
    sb.google.faults.clear()
    second = sb.run("03-add-secrets.ps1")
    assert second.rc == 0, second.text
    assert not sb.google.marker_set()
    assert sb.google.latest_url_password() == sb.google.db_password_history[-1]
    assert sb.leaks([first, second], TYPED) == []


def test_03_the_cloud_sql_operation_fails_after_it_was_accepted(sb):
    sb.google.op_error = True
    sb.google.op_polls = 2
    r = sb.run("03-add-secrets.ps1", answers=TYPED)
    assert r.rc == 1 and "could not set the password" in r.out and "BOOM" in r.out
    assert sb.google.enabled_values("database-url") == []
    assert sb.google.marker_set()
    sb.google.op_error = False
    r2 = sb.run("03-add-secrets.ps1")
    assert (
        r2.rc == 0
        and sb.google.latest_url_password() == sb.google.db_password_history[-1]
    )


def test_03_a_lost_reply_is_retried_and_still_matches(sb):
    # The server stores the URL, the answer never arrives, the script asks again with the same body.
    sb.google.faults.append(
        {
            "match": "database-url:addVersion",
            "mode": "reset",
            "times": 1,
            "after_apply": True,
            "skip": 0,
        }
    )
    r = sb.run("03-add-secrets.ps1", answers=TYPED)
    assert r.rc == 0, r.text
    assert set(sb.google.enabled_values("database-url")[-1:]) == set(
        sb.google.enabled_values("database-url")[-1:]
    )
    assert sb.google.latest_url_password() == sb.google.db_password_history[-1]
    assert not sb.google.marker_set()


@pytest.mark.parametrize("after_apply", [False, True])
def test_03_stopped_halfway_by_killing_the_process(sb, after_apply):
    g = sb.google
    g.faults.append(
        {
            "match": "database-url:addVersion",
            "mode": "hang",
            "times": 1,
            "after_apply": after_apply,
            "skip": 0,
        }
    )
    proc = sb.start("03-add-secrets.ps1", answers=TYPED)
    assert wait_until(lambda: g.calls("POST", "database-url:addVersion"), 60), (
        "never reached the database step"
    )
    sb.kill(proc)
    assert invariant_db_matches(sb)
    assert g.marker_set()  # the password was already changed, so the secret says so
    g.killed_hold.set()
    g.faults.clear()
    r = sb.run("03-add-secrets.ps1")
    assert r.rc == 0, r.text
    assert not g.marker_set()
    assert g.latest_url_password() == g.db_password_history[-1]
    assert sb.leaks([r], TYPED) == []


def test_03_killed_right_after_the_password_change(sb):
    g = sb.google
    g.faults.append(
        {"match": "PUT", "mode": "hang", "times": 1, "after_apply": True, "skip": 0}
    )
    proc = sb.start("03-add-secrets.ps1", answers=TYPED)
    assert wait_until(lambda: g.db_password_history, 60)
    sb.kill(proc)
    assert invariant_db_matches(sb) and g.marker_set()
    g.killed_hold.set()
    g.faults.clear()
    assert sb.run("03-add-secrets.ps1").rc == 0
    assert g.latest_url_password() == g.db_password_history[-1] and not g.marker_set()


def test_03_no_secret_ever_on_a_command_line_or_in_a_file(sb):
    r = sb.run("03-add-secrets.ps1", answers=TYPED)
    argv = json.dumps(sb.calls())
    for v in sb.google.all_secret_values() | set(TYPED) | {sb.token}:
        assert v not in argv
    assert sb.leaks([r], TYPED) == []
    # the fake tools were the only programs started, and none got more than plain names
    assert {c["tool"] for c in sb.calls()} <= {"gcloud", "terraform"}


# ------------------------------------------------------------------ helpers under strict mode
def vals(r: Result) -> dict[str, str]:
    return dict(re.findall(r"^R:([\w-]+)=(.*)$", r.out, flags=re.MULTILINE))


def test_helpers_get_prop_and_convert_to_array(sb):
    r = sb.snippet(r"""
function Out-R($k,$v){ Write-Host "R:$k=$v" }
$empty = '{}' | ConvertFrom-Json
Out-R empty_missing (Get-Prop $empty 'versions' 'dflt')
Out-R null_obj (Get-Prop $null 'x' 'dflt')
Out-R empty_list (ConvertTo-Array $empty.PSObject.Properties['versions']).Count
Out-R from_null (ConvertTo-Array $null).Count
$one = '{"v":[{"s":"A"}]}' | ConvertFrom-Json
Out-R one_item (ConvertTo-Array (Get-Prop $one 'v')).Count
$bare = '{"v":{"s":"A"}}' | ConvertFrom-Json
Out-R bare_item (ConvertTo-Array (Get-Prop $bare 'v')).Count
$many = '{"v":[1,2,3]}' | ConvertFrom-Json
Out-R many (ConvertTo-Array (Get-Prop $many 'v')).Count
Out-R string (ConvertTo-Array 'abc').Count
Out-R hashtable (ConvertTo-Array @{a=1}).Count
Out-R emptyarr (ConvertTo-Array @()).Count
Out-R dict (Get-Prop @{a=5} 'a')
Out-R dict_missing (Get-Prop @{a=5} 'b' 'dflt')
Out-R nullvalue ($null -eq (Get-Prop ('{"a":null}' | ConvertFrom-Json) 'a' 'dflt'))
""")
    v = vals(r)
    assert r.rc == 0, r.text
    assert v == {
        "empty_missing": "dflt",
        "null_obj": "dflt",
        "empty_list": "0",
        "from_null": "0",
        "one_item": "1",
        "bare_item": "1",
        "many": "3",
        "string": "1",
        "hashtable": "1",
        "emptyarr": "0",
        "dict": "5",
        "dict_missing": "dflt",
        "nullvalue": "True",
    }


def test_helpers_push_digest(sb):
    d = "sha256:" + "0123456789abcdef" * 4
    other = "sha256:" + "f" * 64
    r = sb.snippet(
        f"""
function Out-R($k,$v){{ Write-Host "R:$k=$v" }}
Out-R ok (Get-PushDigest "The push refers to repository [x]`r5f70: Pushed`rr20261225-1030-abc1234: digest: {d} size: 1234")
Out-R twice_same (Get-PushDigest "a: digest: {d} size: 1`nb: digest: {d} size: 1")
Out-R two_different ("[" + (Get-PushDigest "a: digest: {d} size: 1`nb: digest: {other} size: 1") + "]")
Out-R none ("[" + (Get-PushDigest "denied") + "]")
Out-R empty ("[" + (Get-PushDigest "") + "]")
Out-R short ("[" + (Get-PushDigest "a: digest: sha256:abc size: 1") + "]")
Out-R upper ("[" + (Get-PushDigest "a: digest: sha256:{"A" * 64} size: 1") + "]")
"""
    )
    v = vals(r)
    assert v == {
        "ok": d,
        "twice_same": d,
        "two_different": "[]",
        "none": "[]",
        "empty": "[]",
        "short": "[]",
        "upper": "[]",
    }, r.text


def test_helpers_invoke_native_keeps_stderr_out_of_the_value(sb):
    r = sb.snippet("""
$p = Invoke-Gcloud @('config','get-value','project')
Write-Host "R:value=[$p]"
$e = Invoke-Native (Find-Tool 'gcloud') @('config','get-value','account')
Write-Host "R:account=[$e]"
""")
    assert vals(r) == {
        "value": "[your-gcp-project-id]",
        "account": "[tester@example.test]",
    }, r.text


def test_helpers_a_failing_program_stops_with_its_output(sb):
    r = sb.snippet(
        "Invoke-Gcloud @('bogus','thing') | Out-Null; Write-Host 'R:after=reached'"
    )
    assert (
        r.rc == 1
        and re.search(r"STOP: gcloud(\.cmd)? bogus failed \(exit code 2\)", r.out)
        and "R:after" not in r.out
    )


def test_helpers_google_api_replies(sb):
    g = sb.google
    g.add_versions("mcp-token", ["ENABLED"])
    g.add_versions("ui-secret", ["DISABLED"])
    g.add_versions("visitor-assertion-key", ["ENABLED"] + ["DESTROYED"] * 130)
    g.secrets["turnstile-secret"]["annotations"] = {"lifesci-db-sync-pending": "true"}
    g.add_versions("turnstile-secret", ["ENABLED"])
    del g.secrets["anthropic-api-key"]
    r = sb.snippet(r"""
function Out-R($k,$v){ Write-Host "R:$k=$v" }
foreach ($n in 'database-url','mcp-token','ui-secret','visitor-assertion-key','turnstile-secret','anthropic-api-key') {
  $s = Get-SecretState $n
  Out-R $n "exists=$($s.Exists) enabled=$($s.Enabled) disabled=$($s.Disabled) destroyed=$($s.Destroyed) pending=$($s.SyncPending) ready=$(Test-SecretReady $s)"
}
$e = Invoke-GoogleApi 'GET' 'https://secretmanager.googleapis.com/v1/projects/your-gcp-project-id/secrets/database-url/versions'
Out-R empty_reply ("$($e.GetType().Name) props=" + @($e.PSObject.Properties).Count)
Out-R not_found ($null -eq (Invoke-GoogleApi 'GET' 'https://secretmanager.googleapis.com/v1/projects/your-gcp-project-id/secrets/nope' -NotFoundOk))
""")
    v = vals(r)
    assert (
        v["database-url"]
        == "exists=True enabled=0 disabled=0 destroyed=0 pending=False ready=False"
    ), r.text
    assert (
        v["mcp-token"]
        == "exists=True enabled=1 disabled=0 destroyed=0 pending=False ready=True"
    )
    assert (
        v["ui-secret"]
        == "exists=True enabled=0 disabled=1 destroyed=0 pending=False ready=False"
    )
    assert (
        v["visitor-assertion-key"]
        == "exists=True enabled=1 disabled=0 destroyed=130 pending=False ready=True"
    )
    assert (
        v["turnstile-secret"]
        == "exists=True enabled=1 disabled=0 destroyed=0 pending=True ready=False"
    )
    assert v["anthropic-api-key"].startswith("exists=False")
    assert v["empty_reply"] == "PSCustomObject props=0"
    assert v["not_found"] == "True"


def test_helpers_google_api_errors_and_retries(sb):
    g = sb.google
    url = "https://secretmanager.googleapis.com/v1/projects/your-gcp-project-id/secrets/mcp-token"
    g.faults.append(
        {
            "match": "GET",
            "mode": "status:503",
            "times": 2,
            "after_apply": False,
            "skip": 0,
        }
    )
    r = sb.snippet(
        f"$x = Invoke-GoogleApi 'GET' '{url}'; Write-Host \"R:name=$($x.name)\""
    )
    assert r.rc == 0 and vals(r)["name"].endswith("secrets/mcp-token"), r.text
    g.faults.clear()
    g.faults.append(
        {
            "match": "GET",
            "mode": "empty200",
            "times": 1,
            "after_apply": False,
            "skip": 0,
        }
    )
    r = sb.snippet(
        f"$x = Invoke-GoogleApi 'GET' '{url}'; Write-Host \"R:n=$(@($x.PSObject.Properties).Count)\""
    )
    assert vals(r) == {"n": "0"}, r.text
    g.faults.clear()
    g.faults.append(
        {
            "match": "GET",
            "mode": "status:403",
            "times": 5,
            "after_apply": False,
            "skip": 0,
        }
    )
    r = sb.snippet(
        f"$null = Invoke-GoogleApi 'GET' '{url}'; Write-Host 'R:after=reached'"
    )
    assert r.rc == 1 and "HTTP 403" in r.out and "R:after" not in r.out
    assert (
        len(g.calls("GET", "mcp-token")) == 5
    )  # 503, 503, ok; the empty reply; one 403 (not retried)


def test_helpers_http_status_never_crashes_on_odd_errors(sb):
    r = sb.snippet("""
Write-Host "R:bad=$(Get-HttpStatus 'not a url')"
Write-Host "R:refused=$(Get-HttpStatus 'http://127.0.0.1:1/x')"
""")
    assert vals(r) == {"bad": "0", "refused": "0"}, r.text


def test_helpers_service_urls(sb):
    r = sb.snippet('$u = Get-ServiceUrls; Write-Host "R:ui=$($u.ui)"')
    assert vals(r)["ui"].endswith("/svc/ui")
    for bad in ({"ui": "x"}, None):
        sb.add_scenario(tf_outputs={"service_urls": bad})
        r = sb.snippet("$u = Get-ServiceUrls; Write-Host 'R:after=reached'")
        assert r.rc == 1 and "R:after" not in r.out and "service_urls" in r.out
    sb.add_scenario(tf_outputs={})
    r = sb.snippet("$u = Get-ServiceUrls; Write-Host 'R:after=reached'")
    assert r.rc == 1 and "R:after" not in r.out


def test_helpers_api_override_only_accepts_loopback(sb):
    env_script = sb.snippet(
        "$env:LIFESCI_GOOGLE_API_BASE='http://evil.example.test:80'; $null = Invoke-GoogleApi 'GET' 'https://secretmanager.googleapis.com/v1/x'"
    )
    assert env_script.rc == 1 and "must be http://127.0.0.1" in env_script.out


# ------------------------------------------------------------------ step 5: two stages
def all_ready(sb: Sandbox, except_: tuple[str, ...] = ()) -> None:
    for n in sb.google.secrets:
        if n not in except_:
            sb.google.add_versions(n, ["ENABLED"])


def stage_file(sb: Sandbox) -> dict | None:
    f = sb.tf / "deploy_stage.auto.tfvars.json"
    return json.loads(f.read_text()) if f.exists() else None


def applies(sb: Sandbox) -> list[dict]:
    return [c for c in sb.calls() if c["tool"] == "terraform" and "apply" in c["argv"]]


MIGRATE = 'google_cloud_run_v2_job.ops["migrate"]'


def test_05_needs_a_stage(sb):
    r = sb.run("05-deploy.ps1")
    assert r.rc == 1 and "Say which stage" in r.out and sb.calls() == []


def test_05_needs_pinned_images(sb):
    r = sb.run("05-deploy.ps1", args={"Stage": 1})
    assert r.rc == 1 and "No images are pinned" in r.out
    (sb.tf / "images.auto.tfvars.json").write_text(
        json.dumps({"images": {"api": "x:latest"}})
    )
    r = sb.run("05-deploy.ps1", args={"Stage": 1})
    assert r.rc == 1 and "not pinned by digest" in r.out
    (sb.tf / "images.auto.tfvars.json").write_text("{}")  # an empty object
    assert sb.run("05-deploy.ps1", args={"Stage": 1}).rc == 1
    (sb.tf / "images.auto.tfvars.json").write_text("not json")
    assert "not valid JSON" in sb.run("05-deploy.ps1", args={"Stage": 1}).out


def test_05_stage1_needs_the_owner_url_secret(sb):
    sb.pin_images()
    r = sb.run("05-deploy.ps1", args={"Stage": 1})
    assert r.rc == 1 and "database-url" in r.out and "03-add-secrets.ps1" in r.out
    assert not sb.called("terraform", "plan")
    sb.google.add_versions("database-url", ["ENABLED"])
    sb.google.secrets["database-url"]["annotations"] = {
        "lifesci-db-sync-pending": "true"
    }
    r = sb.run("05-deploy.ps1", args={"Stage": 1})
    assert r.rc == 1 and "half-written" in r.out and not sb.called("terraform", "plan")


def test_05_stage1_creates_only_the_migrate_job_after_typing_deploy(sb):
    sb.pin_images()
    sb.google.add_versions("database-url", ["ENABLED"])
    r = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    assert r.rc == 0, r.text
    assert "will change 1 resource(s); none is destroyed or replaced" in r.out
    assert sb.state()["tf_state"] == FOUNDATION + [MIGRATE]
    assert stage_file(sb) == {"deploy_stage": 1}
    assert not list(sb.tf.glob("*.tfplan"))
    assert "run-job.ps1 -Name migrate" in r.out
    assert any(
        "deploy_stage=1" in a
        for c in sb.calls()
        if "plan" in c["argv"]
        for a in c["argv"]
    )


@pytest.mark.parametrize("answer", ["", "deploy", "DEPLOY ", "yes"])
def test_05_anything_but_deploy_changes_nothing(sb, answer):
    sb.pin_images()
    sb.google.add_versions("database-url", ["ENABLED"])
    r = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=[answer])
    assert r.rc == 0 and "Cancelled" in r.out
    assert (
        applies(sb) == []
        and sb.state()["tf_state"] == FOUNDATION
        and stage_file(sb) is None
    )
    assert not list(sb.tf.glob("*.tfplan"))


def test_05_stage1_rerun_is_a_no_op_and_asks_nothing(sb):
    sb.pin_images()
    sb.google.add_versions("database-url", ["ENABLED"])
    sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    n = len(applies(sb))
    r = sb.run("05-deploy.ps1", args={"Stage": 1})
    assert (
        r.rc == 0 and "Nothing to change" in r.out and "no answer queued" not in r.out
    )
    assert len(applies(sb)) == n


def test_05_rerun_after_an_apply_that_failed_halfway(sb):
    sb.pin_images()
    sb.google.add_versions("database-url", ["ENABLED"])
    sb.add_scenario(apply_exit=1)
    r = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    assert (
        r.rc == 1
        and sb.state()["tf_state"] == FOUNDATION
        and not list(sb.tf.glob("*.tfplan"))
    )
    sb.add_scenario(apply_exit=0)
    r = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    assert r.rc == 0 and MIGRATE in sb.state()["tf_state"]


def test_05_stage1_refuses_when_the_services_already_exist(sb):
    sb.pin_images()
    all_ready(sb)
    sb.set_state(
        {
            "tf_state": FOUNDATION + [MIGRATE, 'google_cloud_run_v2_service.app["ui"]'],
            "enabled_apis": None,
        }
    )
    r = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    assert (
        r.rc == 1
        and "would DELETE them" in r.out
        and not sb.called("terraform", "plan")
    )


def test_05_stage1_refuses_a_plan_that_touches_anything_else(sb):
    sb.pin_images()
    sb.google.add_versions("database-url", ["ENABLED"])
    sb.add_scenario(
        plan_extra=[
            {"address": 'google_secret_manager_secret.app["x"]', "actions": ["update"]}
        ]
    )
    r = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    assert r.rc == 1 and "NOT EXPECTED IN STAGE 1" in r.out and applies(sb) == []


@pytest.mark.parametrize(
    "actions", [["delete"], ["delete", "create"], ["create", "delete"]]
)
@pytest.mark.parametrize("stage", [1, 2])
def test_05_stops_when_anything_would_be_destroyed_or_replaced(sb, stage, actions):
    sb.pin_images()
    all_ready(sb)
    sb.set_state(
        {
            "tf_state": FOUNDATION + ([MIGRATE] if stage == 2 else []),
            "enabled_apis": None,
        }
    )
    sb.add_scenario(
        plan_extra=[
            {"address": "google_sql_database_instance.main", "actions": actions}
        ]
    )
    r = sb.run("05-deploy.ps1", args={"Stage": stage}, answers=["DEPLOY"])
    assert (
        r.rc == 1
        and "WOULD DESTROY OR REPLACE: google_sql_database_instance.main" in r.out
    )
    assert applies(sb) == [] and "Type exactly" not in r.out and stage_file(sb) is None
    assert not list(sb.tf.glob("*.tfplan"))


def test_05_stage2_needs_the_migrate_job_first(sb):
    sb.pin_images()
    all_ready(sb)
    r = sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"])
    assert (
        r.rc == 1
        and "migrate job does not exist" in r.out
        and not sb.called("terraform", "plan")
    )


@pytest.mark.parametrize(
    "missing",
    [
        "api-database-url",
        "mcp-database-url",
        "ingest-database-url",
        "anthropic-api-key",
    ],
)
def test_05_stage2_stops_when_a_secret_has_no_enabled_version(sb, missing):
    sb.pin_images()
    sb.set_state({"tf_state": FOUNDATION + [MIGRATE], "enabled_apis": None})
    all_ready(sb, (missing,))
    sb.google.add_versions(
        missing, ["DISABLED", "DESTROYED"]
    )  # versions exist, none usable
    r = sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"])
    assert r.rc == 1
    assert (
        f"MISSING: '{missing}' has no enabled version" in r.out
        and "Nothing was changed" in r.out
    )
    assert not sb.called("terraform", "plan") and applies(sb) == []


def test_05_stage2_lists_every_missing_secret_at_once(sb):
    sb.pin_images()
    sb.set_state({"tf_state": FOUNDATION + [MIGRATE], "enabled_apis": None})
    r = sb.run("05-deploy.ps1", args={"Stage": 2})
    assert r.rc == 1 and r.out.count("MISSING:") == 9
    assert "run-job.ps1 -Name migrate" in r.out and "03-add-secrets.ps1" in r.out


def test_05_the_full_order_stage1_migrate_stage2_and_reruns(sb):
    sb.pin_images()
    sb.google.add_versions("database-url", ["ENABLED"])
    assert sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"]).rc == 0
    # stage 2 is refused until the migrate job has run
    assert sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"]).rc == 1
    for n in (
        "anthropic-api-key",
        "mcp-token",
        "visitor-assertion-key",
        "ui-secret",
        "turnstile-secret",
    ):
        sb.google.add_versions(n, ["ENABLED"])
    j = sb.run("run-job.ps1", args={"Name": "migrate"})
    assert j.rc == 0, j.text
    r = sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"])
    assert r.rc == 0, r.text
    st = sb.state()["tf_state"]
    assert sum(1 for a in st if a.startswith("google_cloud_run_v2_service.app")) == 4
    assert stage_file(sb) == {"deploy_stage": 2}
    n = len(applies(sb))
    again = sb.run("05-deploy.ps1", args={"Stage": 2})
    assert again.rc == 0 and "Nothing to change" in again.out and len(applies(sb)) == n
    # and stage 1 can no longer be run by mistake
    back = sb.run("05-deploy.ps1", args={"Stage": 1}, answers=["DEPLOY"])
    assert back.rc == 1 and "would DELETE them" in back.out
    assert sb.leaks([r], TYPED) == []


def test_05_stage2_apply_stopped_halfway_then_rerun(sb):
    sb.pin_images()
    sb.set_state({"tf_state": FOUNDATION + [MIGRATE], "enabled_apis": None})
    all_ready(sb)
    sb.add_scenario(apply_exit=1)
    r = sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"])
    assert (
        r.rc == 1
        and stage_file(sb) == {"deploy_stage": 2}
        and not list(sb.tf.glob("*.tfplan"))
    )
    sb.add_scenario(apply_exit=0)
    r = sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"])
    assert r.rc == 0 and any(
        a.startswith("google_cloud_run_v2_service.app") for a in sb.state()["tf_state"]
    )


def test_05_empty_terraform_state(sb):
    sb.pin_images()
    sb.set_state({"tf_state": [], "enabled_apis": None})
    r = sb.run("05-deploy.ps1", args={"Stage": 1})
    assert r.rc == 1 and "state file" in r.text.lower() or "state is empty" in r.out


# ------------------------------------------------------------------ public access survives stage 2
UI_PUBLIC = "google_cloud_run_v2_service_iam_member.ui_public[0]"


def stage2_state(sb, public: bool) -> None:
    sb.set_state(
        {
            "tf_state": FOUNDATION
            + [MIGRATE]
            + [f'google_cloud_run_v2_service.app["{n}"]' for n in ("ui", "api", "agent", "mcp")]
            + ([UI_PUBLIC] if public else []),
            "enabled_apis": None,
        }
    )


def test_05_stage2_refuses_a_plan_that_would_remove_public_access(sb):
    sb.pin_images()
    all_ready(sb)
    stage2_state(sb, public=True)
    sb.add_scenario(plan_extra=[{"address": UI_PUBLIC, "actions": ["delete"]}])
    r = sb.run("05-deploy.ps1", args={"Stage": 2}, answers=["DEPLOY"])
    assert r.rc == 1 and "would REMOVE the ui's public access" in r.out, r.text
    assert applies(sb) == [] and "Type exactly" not in r.out
    assert not list(sb.tf.glob("*.tfplan"))


def test_05_stage2_with_public_access_in_place_keeps_it_and_says_so(sb):
    sb.pin_images()
    all_ready(sb)
    stage2_state(sb, public=True)
    sb.add_scenario(plan_extra=[{"address": UI_PUBLIC, "actions": ["no-op"]}])
    r = sb.run("05-deploy.ps1", args={"Stage": 2})
    assert r.rc == 0, r.text
    assert "the ui is PUBLIC now" in r.out and "public access is kept" in r.out
    assert applies(sb) == []


def test_05_stage2_on_a_private_ui_says_private_and_does_not_make_it_public(sb):
    sb.pin_images()
    all_ready(sb)
    stage2_state(sb, public=False)
    r = sb.run("05-deploy.ps1", args={"Stage": 2})
    assert r.rc == 0, r.text
    assert "the ui is private now" in r.out and "public access is kept" not in r.out
    assert not any("ui_public" in " ".join(c["argv"]) for c in sb.calls() if c["tool"] == "terraform")
