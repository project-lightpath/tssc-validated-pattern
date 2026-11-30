#!/usr/bin/env python3
"""Generates orchestration/remediate_and_promote_gitlab.json for the ssc-demo
Automation Orchestrator. Building it programmatically guarantees the JSON and
the embedded python are well-formed."""
import json
import os

TRIGGER = "activity_7a1c2d3e_4f5b_4a6c_8d7e_9f0a1b2c3d4e"
URLBUILDER = "activity_11aa22bb_33cc_4dd4_88ee_55ff66aa77bb"
COMMENT = "activity_22bb33cc_44dd_4ee4_99ff_66aa77bb88cc"
WAITBUILD = "activity_33cc44dd_55ee_4ff4_aabb_77bb88cc99dd"
RUNTESTS = "activity_44dd55ee_66ff_4aa4_bbcc_88cc99dd00ee"
PROMOTE = "activity_55ee66ff_77aa_4bb4_ccdd_99dd00ee11ff"

CLUSTER_API_HELPERS = '''
import json, os, ssl, sys, time, urllib.parse, urllib.request, urllib.error

NAMESPACE = "tssc-app-ci"
API = "https://kubernetes.default.svc"

# Credential lookup. The worker deployment mounts no service-account token
# (the operator sets automountServiceAccountToken: false and resets manual
# changes to that field), and script subprocesses get only an allowlisted
# environment (locale/PATH vars -- no custom env vars ever reach them), so
# the credentials come from the orchestrator-worker-k8s-access Secret
# mounted at /var/run/ao-k8s by the orchestrator component's setup Job
# (automation/gitops/components/orchestrator; the patch also lives in that
# chart's README as a manual fallback). The projected token paths remain as
# a fallback for deployments that do mount them.
TOKEN_PATHS = ["/var/run/ao-k8s/token",
               "/var/run/secrets/kubernetes.io/serviceaccount/token"]
CA_PATHS = ["/var/run/ao-k8s/ca.crt",
            "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"]

def _read(path):
    with open(path) as fh:
        return fh.read().strip()

def _first_existing(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    return None

try:
    _token_path = _first_existing(TOKEN_PATHS)
    _ca_path = _first_existing(CA_PATHS)
    if _token_path is None or _ca_path is None:
        raise OSError("no token at %s; no CA at %s"
                      % (", ".join(TOKEN_PATHS), ", ".join(CA_PATHS)))
    TOKEN = _read(_token_path)
    _SSL = ssl.create_default_context(cafile=_ca_path)
except OSError as exc:
    sys.exit("This workflow script needs in-cluster Kubernetes access and found "
             "no service-account token/CA: %s\\n"
             "(the worker deployment needs the orchestrator-worker-k8s-access "
             "Secret mounted at /var/run/ao-k8s, and the worker service "
             "account needs RBAC in tssc-app-ci: both are set up by the "
             "orchestrator component, "
             "automation/gitops/components/orchestrator -- see its README "
             "for the manual fallback)" % exc)

def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, context=_SSL, timeout=60) as resp:
        return json.loads(resp.read().decode() or "{}")

def list_runs(pipeline):
    sel = urllib.parse.quote("tekton.dev/pipeline=" + pipeline, safe="")
    path = "/apis/tekton.dev/v1/namespaces/%s/pipelineruns?labelSelector=%s" % (NAMESPACE, sel)
    return api("GET", path).get("items", [])

def get_run(name):
    return api("GET", "/apis/tekton.dev/v1/namespaces/%s/pipelineruns/%s" % (NAMESPACE, name))

def create_run(body):
    created = api("POST", "/apis/tekton.dev/v1/namespaces/%s/pipelineruns" % NAMESPACE, body)
    return created["metadata"]["name"]

def state(run):
    """'True' (succeeded), 'False' (failed) or None (still running)."""
    for cond in run.get("status", {}).get("conditions", []):
        if cond.get("type") == "Succeeded":
            return cond.get("status")
    return None

def param(run, name):
    for p in run.get("spec", {}).get("params", []):
        if p.get("name") == name:
            return p.get("value")
    return None

def result(run, name):
    for r in run.get("status", {}).get("results", []):
        if r.get("name") == name:
            return r.get("value")
    return None

def created(run):
    return run["metadata"]["creationTimestamp"]
'''

build_url_code = '''import json, ssl, sys, urllib.parse, urllib.request, urllib.error

# ---------------------------------------------------------------------------
# Configuration -- edit here, not further down. GITLAB_HOST is the only
# cluster-specific literal left: the orchestrator setup Job rewrites it to
# the target cluster's GitLab host at import time (jq gsub over the
# workflow JSON), so never "fix" it by hand.
# ---------------------------------------------------------------------------
GITLAB_HOST = "gitlab-gitlab.apps.cluster-b7zgr.dyn.redhatworkshops.io"

# Per-application table: the facts the GitLab API cannot provide. Each app
# repo lives in the `development` group with its OWN project-bot token
# Secret in tssc-app-ci (a GitLab project bot is a member of exactly one
# project), and its own gitops repository and Helm chart path. Everything
# numeric (the GitLab project id) is resolved from the API below instead of
# hardcoded: GitLab assigns ids in creation order and a fresh cluster can
# number its projects differently.
APPS = {
    "spring-boot": {
        "project_path": "development/spring-boot-example-application",
        "secret_name": "scm-auth-secret",
        "gitops_path": "development/spring-boot-example-gitops",
        "gitops_secret": "scm-auth-gitops-secret",
        "chart_path": "app/spring-boot-example",
        "health_path": "/actuator/health",
    },
    "lightwell": {
        "project_path": "development/lightwell-java-demo-app",
        "secret_name": "scm-auth-lightwell-secret",
        "gitops_path": "development/lightwell-java-demo-app-gitops",
        "gitops_secret": "scm-auth-lightwell-gitops-secret",
        "chart_path": "app/lightwell-java-demo",
        # lightwell ships no Actuator: its controllers map only / and
        # /api/status, so a deployment probing /actuator/health never
        # becomes ready and the image-test run can never pass.
        "health_path": "/api/status",
    },
}

raw_project = """${TRIGGER_PROJECT}"""
project = raw_project.strip().lower()
if project not in APPS:
    sys.exit("Unknown or missing 'project' trigger input (%r); expected one of: %s"
             % (raw_project.strip(), ", ".join(sorted(APPS))))

raw_iid = """${TRIGGER_IID}"""
issue_iid = raw_iid.strip()
if not issue_iid.isdigit():
    sys.exit("Missing or invalid 'issue_iid' trigger input (%r); pass the issue "
             "number from the issue URL, e.g. 15" % raw_iid.strip())

app = APPS[project]

# GitLab API over the Route: the demo projects are public, so the anonymous
# API answers. TLS verification is off: the Route serves the cluster ingress
# certificate, which the in-cluster CA bundle does not validate (same as
# the MR-polling node below).
_noverify = ssl.create_default_context()
_noverify.check_hostname = False
_noverify.verify_mode = ssl.CERT_NONE

def _gitlab(path):
    req = urllib.request.Request("https://%s/api/v4%s" % (GITLAB_HOST, path))
    with urllib.request.urlopen(req, context=_noverify, timeout=30) as resp:
        return json.loads(resp.read().decode() or "{}")

enc = urllib.parse.quote(app["project_path"], safe="")
try:
    info = _gitlab("/projects/%s" % enc)
except urllib.error.HTTPError as exc:
    sys.exit("GitLab does not know project %s (HTTP %d) -- wrong cluster, or "
             "the repository was not imported." % (app["project_path"], exc.code))
project_id = str(info["id"])

# Validate the issue exists NOW, with a helpful message: a bad number used
# to surface two nodes later as an opaque "GitLab rejected the /remediate
# comment: HTTP 404" (exactly how a run against the other app's issue
# numbering failed).
try:
    _gitlab("/projects/%s/issues/%s" % (project_id, issue_iid))
except urllib.error.HTTPError as exc:
    if exc.code != 404:
        raise
    try:
        issues = _gitlab("/projects/%s/issues?state=opened&per_page=10" % project_id)
        listing = "; ".join("#%s %s" % (i["iid"], i["title"]) for i in issues) or "(none open)"
    except Exception:
        listing = "(could not list open issues)"
    sys.exit("Issue #%s does not exist in %s. Open issues: %s"
             % (issue_iid, app["project_path"], listing))

# The ONLY stdout line: every downstream node json.loads this node's stdout.
print(json.dumps({
    "project": project,
    "project_path": app["project_path"],
    "project_id": project_id,
    "secret_name": app["secret_name"],
    "issue_iid": issue_iid,
    "git_host": GITLAB_HOST,
    "notes_url": "https://%s/api/v4/projects/%s/issues/%s/notes"
                 % (GITLAB_HOST, project_id, issue_iid),
    "issue_ref_prefix": app["project_path"],
    "gitops_url": "https://%s/%s" % (GITLAB_HOST, app["gitops_path"]),
    "gitops_secret": app["gitops_secret"],
    "values_path": "%s/environments/prod/values.yaml" % app["chart_path"],
    "health_path": app["health_path"],
}))'''.replace("${TRIGGER_PROJECT}", "${trigger.project}") \
    .replace("${TRIGGER_IID}", "${trigger.issue_iid}")

wait_code = CLUSTER_API_HELPERS + '''
# ---------------------------------------------------------------------------
# Stage 1: the /remediate comment (posted by the previous node) makes the
# agentic-issue-commands EventListener start agentic-cve-remediation for the
# issue. Wait for that run to finish. A HUMAN then merges the remediation MR,
# so allow hours.
# ---------------------------------------------------------------------------
REMEDIATION_TIMEOUT_MIN = 120
BUILD_TIMEOUT_MIN = 60
POLL_SECONDS = 30

COORDS = json.loads("""${URLBUILDER_REF}""")
ISSUE_IID = COORDS["issue_iid"]
# Progress goes to stderr on purpose: downstream nodes parse this node's
# stdout as a single JSON line, so stdout must contain ONLY the final JSON.
print("Remediating issue %s in %s; waiting for agentic-cve-remediation to finish..."
      % (ISSUE_IID, COORDS["project_path"]), file=sys.stderr)

def _repo_path(url):
    # https://<host>/<group>/<project>.git -> <group>/<project> (the
    # webhook supplies GitLab's git_http_url, which carries the .git).
    p = (url or "").split("://", 1)[-1]
    p = p.split("/", 1)[1] if "/" in p else ""
    return p[:-4] if p.endswith(".git") else p

def _latest_issue_run():
    # Match BOTH the issue number AND the application: issue iids are
    # project-scoped, so with only the issue number a spring-boot run for
    # issue 15 would satisfy (and hand this workflow the wrong MR) or fail
    # (and abort it) a lightwell-15 workflow.
    runs = [r for r in list_runs("agentic-cve-remediation")
            if param(r, "issue-iid") == ISSUE_IID
            and _repo_path(param(r, "git-url")) == COORDS["project_path"]]
    return max(runs, key=created) if runs else None

# A failure visible in the first moments of this node is usually a STALE run
# from an earlier attempt: the /remediate comment posted seconds ago has not
# spawned its PipelineRun yet (webhook + EventListener take a few seconds).
# Snapshot the newest already-failed run name; the loop below only fails on
# a run OTHER than that snapshot.
_stale = _latest_issue_run()
initial_failed = (_stale["metadata"]["name"] if _stale and state(_stale) == "False" else None)

remediation = None
deadline = time.time() + REMEDIATION_TIMEOUT_MIN * 60
while True:
    latest = _latest_issue_run()
    if latest:
        s = state(latest)
        if s == "True":
            remediation = latest
            break
        if s == "False" and latest["metadata"]["name"] != initial_failed:
            sys.exit("Remediation pipeline run %s FAILED for issue %s -- see the "
                     "PipelineRun log; nothing will be tested or promoted."
                     % (latest["metadata"]["name"], ISSUE_IID))
        if s is None:
            print("  remediation %s still running..." % latest["metadata"]["name"],
                  file=sys.stderr)
        elif initial_failed:
            print("  stale failed run %s; waiting for this attempt's run to appear..."
                  % initial_failed, file=sys.stderr)
    if time.time() > deadline:
        sys.exit("Timed out after %d min waiting for an agentic-cve-remediation run "
                 "for issue %s (was the /remediate comment posted?)"
                 % (REMEDIATION_TIMEOUT_MIN, ISSUE_IID))
    time.sleep(POLL_SECONDS)

finished_at = (remediation.get("status", {}).get("completionTime")
               or created(remediation))
print("Remediation %s succeeded; resolving the remediation MR..."
      % remediation["metadata"]["name"], file=sys.stderr)

# ---------------------------------------------------------------------------
# Stage 2: the remediation pipeline opened a merge request
# (REMEDIATION_PR_URL). A HUMAN reviews and merges THAT MR; the merge fires
# the PaC push event, which starts ci-build-publish for the merge commit.
# Wait for the MR itself to reach state "merged", then for the build of
# exactly that merge commit. The old logic took the first successful build
# created anywhere after the remediation finished -- which matches the
# constant background of unrelated ci-build-publish runs (.tekton updates,
# other merges) and sailed through without waiting for the merge at all.
# ---------------------------------------------------------------------------
MR_TIMEOUT_MIN = 240
pr_url = result(remediation, "REMEDIATION_PR_URL")
if not pr_url:
    sys.exit("Remediation %s succeeded but emitted no REMEDIATION_PR_URL "
             "(was SELECTED=0, nothing to remediate?) -- nothing to wait for."
             % remediation["metadata"]["name"])

# https://<host>/<group>/<project>/-/merge_requests/<iid>
_rest = pr_url.split("/", 3)
gl_host, mr_rest = _rest[2], _rest[3]
project_path, _, mr_iid = mr_rest.partition("/-/merge_requests/")
print("Remediation opened %s; waiting for a human to merge it..." % pr_url,
      file=sys.stderr)

# GitLab API access: the app repository's own project token, read from the
# per-app Secret the resolve node picked (scm-auth-secret for spring-boot,
# scm-auth-lightwell-secret for lightwell) in the pipeline namespace (the
# worker RBAC grants exactly those two Secrets). TLS verification is off
# for these calls: the GitLab Route serves the cluster ingress certificate,
# which the in-cluster CA bundle does not validate.
import base64
_sec = api("GET", "/api/v1/namespaces/%s/secrets/%s" % (NAMESPACE, COORDS["secret_name"]))
gl_token = base64.b64decode(_sec.get("data", {}).get("token", "")).decode()
_noverify = ssl.create_default_context()
_noverify.check_hostname = False
_noverify.verify_mode = ssl.CERT_NONE

def gitlab(path):
    req = urllib.request.Request("https://%s/api/v4%s" % (gl_host, path))
    req.add_header("PRIVATE-TOKEN", gl_token)
    with urllib.request.urlopen(req, context=_noverify, timeout=60) as resp:
        return json.loads(resp.read().decode() or "{}")

mr = None
deadline = time.time() + MR_TIMEOUT_MIN * 60
while True:
    mr = gitlab("/projects/%s/merge_requests/%s"
                % (urllib.parse.quote(project_path, safe=""), mr_iid))
    if mr.get("state") == "merged":
        break
    if mr.get("state") == "closed":
        sys.exit("Remediation MR %s was closed without merging -- "
                 "nothing will be tested or promoted." % pr_url)
    print("  MR state: %s; waiting for the merge..." % mr.get("state"),
          file=sys.stderr)
    if time.time() > deadline:
        sys.exit("Timed out after %d min waiting for remediation MR %s "
                 "to be merged" % (MR_TIMEOUT_MIN, pr_url))
    time.sleep(POLL_SECONDS)

merge_sha = mr.get("merge_commit_sha") or mr.get("sha")
print("MR merged as %s; waiting for its ci-build-publish run..." % merge_sha,
      file=sys.stderr)

build = None
deadline = time.time() + BUILD_TIMEOUT_MIN * 60
while True:
    candidates = [r for r in list_runs("ci-build-publish")
                  if param(r, "revision") == merge_sha and state(r) == "True"]
    if candidates:
        build = max(candidates, key=created)
        break
    if time.time() > deadline:
        sys.exit("Timed out after %d min waiting for a successful ci-build-publish "
                 "run for merge commit %s" % (BUILD_TIMEOUT_MIN, merge_sha))
    print("  waiting for the merge-triggered build...", file=sys.stderr)
    time.sleep(POLL_SECONDS)

image = result(build, "IMAGE_URL")
commit = result(build, "CHAINS-GIT_COMMIT")
git_url = result(build, "CHAINS-GIT_URL")
if not (image and commit and git_url):
    sys.exit("ci-build-publish %s succeeded but is missing IMAGE_URL / "
             "CHAINS-GIT_COMMIT / CHAINS-GIT_URL results." % build["metadata"]["name"])

print("Built image: %s" % image, file=sys.stderr)
# The ONLY stdout line: downstream nodes json.loads this node's stdout.
print(json.dumps({"issue_iid": ISSUE_IID, "image": image, "commit": commit, "git_url": git_url}))'''.replace(
    "${URLBUILDER_REF}", "${%s.stdout}" % URLBUILDER)

tests_code = CLUSTER_API_HELPERS + '''
BUILD = json.loads("""${WAITBUILD_REF}""")
# Per-app coordinates from the resolve node: the GitLab host (replacing the
# old hardcoded, setup-Job-rewritten literal) and the readiness path the
# deployed image must serve -- spring-boot probes /actuator/health;
# lightwell ships no Actuator, so its deployments probe /api/status instead
# (the pipelines' health-path param, spring-boot's value, is overridden
# here per application).
COORDS = json.loads("""${URLBUILDER_REF}""")
TESTS_TIMEOUT_MIN = 90
POLL_SECONDS = 30

# ---------------------------------------------------------------------------
# Submit both image-level test pipelines against the freshly built image.
# Same PipelineRun shape the hand-run versions use (see pipelines/README.md):
# the pipeline service account via taskRunSpecs, a fresh 2Gi workspace claim,
# the maven-settings secret, tests pinned to the commit the image was built
# from, and evidence comments on the issue (issue-iid).
# ---------------------------------------------------------------------------
TASKS = ["clone-repository", "create-test-namespace", "deploy-app-image",
         "run-tests", "write-test-evidence", "cleanup-test-namespace"]

def test_run(pipeline):
    return {
        "apiVersion": "tekton.dev/v1",
        "kind": "PipelineRun",
        "metadata": {
            "generateName": "%s-issue-%s-" % (pipeline, BUILD["issue_iid"]),
            "namespace": NAMESPACE,
            "labels": {"orchestrated-by": "automation-orchestrator"},
        },
        "spec": {
            "pipelineRef": {"name": pipeline},
            "params": [
                {"name": "image", "value": BUILD["image"]},
                {"name": "git-url", "value": BUILD["git_url"]},
                {"name": "revision", "value": BUILD["commit"]},
                {"name": "issue-iid", "value": BUILD["issue_iid"]},
                {"name": "git-host", "value": COORDS["git_host"]},
                # Readiness path for the app's Deployment: deploy-app-image
                # health-gates the run on it, and lightwell serves no
                # /actuator/health.
                {"name": "health-path", "value": COORDS["health_path"]},
            ],
            "taskRunSpecs": [{"pipelineTaskName": t, "serviceAccountName": "pipeline"}
                             for t in TASKS],
            "workspaces": [
                {"name": "workspace",
                 "volumeClaimTemplate": {
                     "metadata": {},
                     "spec": {"accessModes": ["ReadWriteOnce"],
                              "resources": {"requests": {"storage": "2Gi"}}}}},
                {"name": "maven-settings", "secret": {"secretName": "maven-settings"}},
            ],
        },
    }

functional = create_run(test_run("test-image-functional"))
integration = create_run(test_run("test-image-integration"))
# Progress to stderr: the promote node parses this node's stdout as JSON.
print("Started %s and %s" % (functional, integration), file=sys.stderr)

# ---------------------------------------------------------------------------
# Both must succeed; the first failure fails this workflow (and therefore
# blocks promotion) -- evidence comments on the issue come from the pipelines
# themselves.
# ---------------------------------------------------------------------------
deadline = time.time() + TESTS_TIMEOUT_MIN * 60
pending = {functional: "functional", integration: "integration"}
while pending:
    for name in list(pending):
        s = state(get_run(name))
        if s == "True":
            print("  %s (%s) SUCCEEDED" % (name, pending[name]), file=sys.stderr)
            del pending[name]
        elif s == "False":
            sys.exit("Test pipeline %s (%s) FAILED -- promotion to prod is blocked. "
                     "See the PipelineRun log and the issue for evidence."
                     % (name, pending[name]))
    if pending and time.time() > deadline:
        sys.exit("Timed out after %d min waiting for test pipelines %s"
                 % (TESTS_TIMEOUT_MIN, ", ".join(pending)))
    if pending:
        time.sleep(POLL_SECONDS)

# The ONLY stdout line: the promote node json.loads this node's stdout.
print(json.dumps({"image": BUILD["image"], "functional_run": functional,
                  "integration_run": integration}))'''.replace(
    "${WAITBUILD_REF}", "${%s.stdout}" % WAITBUILD) \
    .replace("${URLBUILDER_REF}", "${%s.stdout}" % URLBUILDER)

promote_code = CLUSTER_API_HELPERS + '''
import base64

BUILD = json.loads("""${WAITBUILD_REF}""")
TESTS = json.loads("""${RUNTESTS_REF}""")
# Per-app GitLab/gitops coordinates resolved by the first node: which
# gitops repo to promote into, which prod values file, which gitops bot
# Secret, which app token Secret for the evidence note, and the issue
# notes URL itself.
COORDS = json.loads("""${URLBUILDER_REF}""")
PROD_TIMEOUT_MIN = 30
POLL_SECONDS = 30

# ---------------------------------------------------------------------------
# Both test pipelines succeeded: promote the image to prod. gitops-cd-prod
# defaults nothing app-specific safely anymore: we pass the app repo/commit
# for the MR context, auto-merge=true so the promotion MR merges itself,
# the per-app gitops routing (below), and the issue reference so the MR
# description links back to the remediation issue (GitLab shows the MR on
# the issue's activity feed as "mentioned in merge request"; both demo
# projects are public, so the cross-project reference resolves even though
# the MR is authored by the gitops project's own bot).
# ---------------------------------------------------------------------------
body = {
    "apiVersion": "tekton.dev/v1",
    "kind": "PipelineRun",
    "metadata": {
        "generateName": "gitops-cd-prod-orchestrated-",
        "namespace": NAMESPACE,
        "labels": {"orchestrated-by": "automation-orchestrator"},
    },
    "spec": {
        "pipelineRef": {"name": "gitops-cd-prod"},
        "params": [
            {"name": "image", "value": BUILD["image"]},
            {"name": "app-repo-url", "value": BUILD["git_url"]},
            {"name": "app-commit", "value": BUILD["commit"]},
            {"name": "auto-merge", "value": "true"},
            # Per-app gitops routing: gitops-url has NO default in the
            # pipeline (the cluster-defaults Job patches it only for the
            # PaC-started runs), and values-path / scm-secret-name default
            # to the spring-boot app -- without these a lightwell
            # promotion would bump spring-boot's values with lightwell's
            # image.
            {"name": "gitops-url", "value": COORDS["gitops_url"]},
            {"name": "values-path", "value": COORDS["values_path"]},
            {"name": "scm-secret-name", "value": COORDS["gitops_secret"]},
            {"name": "issue-ref",
             "value": "%s#%s" % (COORDS["issue_ref_prefix"], BUILD["issue_iid"])},
            # "Closes" (gitops-cd-prod's own default, restated here so the
            # workflow is self-documenting): the MR merging into the gitops
            # repo's default branch auto-closes the remediation issue -- a
            # CVE is only done once the fix ships to prod. Dev/qa promotions
            # reference the issue without closing it.
            {"name": "issue-action", "value": "Closes"},
            # Snow lifecycle recording: gitops-cd-prod's finally
            # record-lifecycle-event is when-gated on snow-issue-iid -- the
            # GitLab issue drives the Snow correlation (the task reads the
            # issue's cve-decision marker to derive the incident's guid).
            # Without these params the finally is skipped entirely and the
            # incident never learns the fix shipped to prod. snow-api-url is
            # the in-cluster service DNS -- cluster-agnostic, no domain to
            # rewrite (the same literal the test pipelines default to).
            {"name": "snow-issue-iid", "value": BUILD["issue_iid"]},
            {"name": "snow-git-url", "value": BUILD["git_url"]},
            {"name": "snow-git-host", "value": COORDS["git_host"]},
            # The lifecycle task reads the ISSUE with the app's own token
            # (issue body -> cve-decision marker -> Snow correlation), and
            # posts the GitLab note with it: per-app, like everywhere else.
            {"name": "snow-scm-secret-name", "value": COORDS["secret_name"]},
            {"name": "snow-api-url",
             "value": "http://snow-mock.snow.svc.cluster.local:8080"},
        ],
    },
}

name = create_run(body)
# Progress to stderr for consistency (nothing parses this node's stdout).
print("Started %s (image %s, auto-merge true)" % (name, BUILD["image"]), file=sys.stderr)

deadline = time.time() + PROD_TIMEOUT_MIN * 60
while True:
    run = get_run(name)
    s = state(run)
    if s == "True":
        mr_url = result(run, "MR_URL") or "(tag was already current; no MR needed)"
        merged = result(run, "MERGED")
        print("Promotion complete for image %s" % BUILD["image"], file=sys.stderr)
        print("  functional tests: %s SUCCEEDED" % TESTS["functional_run"], file=sys.stderr)
        print("  integration tests: %s SUCCEEDED" % TESTS["integration_run"], file=sys.stderr)
        print("  promotion MR: %s (merged: %s)" % (mr_url, "yes" if merged == "1" else "no"),
              file=sys.stderr)

        # ------------------------------------------------------------------
        # Close the loop on the issue: post the promotion MR URL as a note.
        # The MR lives in the gitops project, but a note carrying the MR URL
        # is itself a cross-project reference -- GitLab links the two both
        # ways (this complements the MR-description reference set up via
        # issue-ref above). The token is the app repo's own per-app Secret
        # (read through the Kubernetes API, same as the /remediate comment
        # node -- no platform credential copy). Best-effort by design: the
        # promotion already succeeded, so a failure here only warns.
        # ------------------------------------------------------------------
        try:
            secret = api("GET",
                         "/api/v1/namespaces/tssc-app-ci/secrets/%s"
                         % COORDS["secret_name"])
            gitlab_token = base64.b64decode(secret["data"]["token"]).decode()
            note = ("Promoted to prod: image `%s`\\n\\n"
                    "- Promotion MR: %s (merged: %s)\\n"
                    "- Functional tests: %s\\n"
                    "- Integration tests: %s"
                    % (BUILD["image"], mr_url,
                       "yes" if merged == "1" else "no",
                       TESTS["functional_run"], TESTS["integration_run"]))
            req = urllib.request.Request(COORDS["notes_url"],
                data=json.dumps({"body": note}).encode(), method="POST")
            req.add_header("PRIVATE-TOKEN", gitlab_token)
            req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
            print("Posted promotion evidence note on issue %s"
                  % BUILD["issue_iid"], file=sys.stderr)
        except Exception as exc:
            print("WARNING: promotion succeeded but the evidence note on "
                  "issue %s could not be posted: %s"
                  % (BUILD["issue_iid"], exc), file=sys.stderr)

        print(json.dumps({"image": BUILD["image"], "prod_run": name,
                          "mr_url": mr_url, "merged": merged}))
        break
    if s == "False":
        sys.exit("gitops-cd-prod run %s FAILED -- see the PipelineRun log." % name)
    if time.time() > deadline:
        sys.exit("Timed out after %d min waiting for %s" % (PROD_TIMEOUT_MIN, name))
    time.sleep(POLL_SECONDS)'''.replace("${WAITBUILD_REF}", "${%s.stdout}" % WAITBUILD) \
                            .replace("${RUNTESTS_REF}", "${%s.stdout}" % RUNTESTS) \
                            .replace("${URLBUILDER_REF}", "${%s.stdout}" % URLBUILDER)

comment_code = CLUSTER_API_HELPERS + '''
import base64

COORDS = json.loads("""${URLBUILDER_REF}""")

# ---------------------------------------------------------------------------
# Comment /remediate on the issue. The GitLab token is NOT a platform
# credential copy: it is read from the chosen app's OWN Secret in tssc-app-ci
# (scm-auth-secret for spring-boot, scm-auth-lightwell-secret for lightwell
# -- a GitLab project bot is a member of exactly one project) -- the same
# single source of truth the pipelines use -- through the Kubernetes API
# (the worker pods' service account is granted `get` on exactly those
# secrets by the orchestrator component's RBAC,
# automation/gitops/components/orchestrator).
# ---------------------------------------------------------------------------
secret = api("GET", "/api/v1/namespaces/tssc-app-ci/secrets/%s" % COORDS["secret_name"])
token = base64.b64decode(secret["data"]["token"]).decode()

req = urllib.request.Request(COORDS["notes_url"],
                             data=json.dumps({"body": "/remediate"}).encode(),
                             method="POST")
req.add_header("Content-Type", "application/json")
req.add_header("PRIVATE-TOKEN", token)
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        note = json.loads(resp.read().decode())
except urllib.error.HTTPError as exc:
    sys.exit("GitLab rejected the /remediate comment: HTTP %d: %s"
             % (exc.code, exc.read().decode()[:300]))
print("Commented /remediate on the issue (note id %s); the "
      "agentic-issue-commands EventListener will start the remediation "
      "pipeline." % note.get("id"))'''.replace(
    "${URLBUILDER_REF}", "${%s.stdout}" % URLBUILDER)

workflow = {
    "schema_version": "2.0.0",
    "name": "Remediate Test Promote Gitlab",
    "description": "Remediate a human-chosen GitLab issue in either demo "
                   "application (spring-boot or lightwell), wait for the merge "
                   "and CI image build, run both image-level test pipelines, "
                   "and on success promote the image to prod with auto-merge",
    "triggers": [
        {
            "id": TRIGGER,
            "type": "manual_trigger",
            "name": "Start remediation and promotion",
            # Manual-trigger inputs are declared as a JSON Schema under
            # parameters.input_schema (the only key parameters accepts) and
            # referenced downstream as ${trigger.<property>} -- both shapes
            # confirmed from the platform UI's own trigger factory code.
            "parameters": {
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {
                            "type": "string",
                            "description": "Which application to remediate: 'spring-boot' (development/spring-boot-example-application) or 'lightwell' (development/lightwell-java-demo-app)",
                        },
                        "issue_iid": {
                            "type": "string",
                            "description": "Issue number (iid) in the chosen application's project to remediate, test and promote, e.g. 12",
                        }
                    },
                    "required": ["project", "issue_iid"],
                }
            },
            "position": {"x": 0, "y": 250},
        }
    ],
    "nodes": [
        {
            "id": URLBUILDER,
            "type": "script",
            "name": "Resolve app project and issue",
            "parameters": {"language": "python", "code": build_url_code},
            "settings": {},
            "position": {"x": 480, "y": 250},
        },
        {
            "id": COMMENT,
            "type": "script",
            "name": "Comment /remediate on the issue",
            "parameters": {"language": "python", "code": comment_code},
            "settings": {},
            "position": {"x": 960, "y": 250},
        },
        {
            "id": WAITBUILD,
            "type": "script",
            "name": "Wait for remediation, merge and image build",
            "parameters": {"language": "python", "code": wait_code},
            # Platform script-node timeout: the engine kills scripts at
            # settings.timeout seconds (default 300) and Temporal cancels 10s
            # later, so it must exceed the script's own total wait:
            # 120 min remediation + 60 min build + 5 min slack.
            "settings": {"timeout": 11100},
            "position": {"x": 1440, "y": 250},
        },
        {
            "id": RUNTESTS,
            "type": "script",
            "name": "Run functional and integration test pipelines",
            "parameters": {"language": "python", "code": tests_code},
            # 90 min test wait + 5 min slack.
            "settings": {"timeout": 5700},
            "position": {"x": 1920, "y": 250},
        },
        {
            "id": PROMOTE,
            "type": "script",
            "name": "Promote to prod (gitops-cd-prod, auto-merge)",
            "parameters": {"language": "python", "code": promote_code},
            # 30 min promotion wait + 5 min slack.
            "settings": {"timeout": 2100},
            "position": {"x": 2400, "y": 250},
        },
    ],
    "edges": [
        {"from": TRIGGER, "to": URLBUILDER},
        {"from": URLBUILDER, "to": COMMENT},
        {"from": COMMENT, "to": WAITBUILD},
        {"from": WAITBUILD, "to": RUNTESTS},
        {"from": RUNTESTS, "to": PROMOTE},
    ],
}

out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
     "remediate_and_promote_gitlab.json")
with open(out, "w") as fh:
    json.dump(workflow, fh, indent=2)
    fh.write("\n")

# --- self-check: every embedded python script must compile ---
for node in workflow["nodes"]:
    if node["type"] == "script":
        compile(node["parameters"]["code"], node["name"], "exec")
print("wrote %s; all %d script nodes compile" % (out, len(workflow["nodes"])))
