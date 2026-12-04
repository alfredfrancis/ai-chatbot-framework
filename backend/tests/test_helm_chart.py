"""The Helm chart deploy/helm/acf, rendered with `helm template`: what every install gets whatever its values.
Skipped without helm. The chart installed on a cluster: deploy/helm/acf/ci/smoke.py."""

import shutil
import string
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.conftest import GUARDRAILS

pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="helm not installed")

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "acf"
NAMESPACE = "acf-test"
SECRET_KEY = "a-secret-key-for-tests-only-0123456789"
LLM_KEY = "sk-llm-key-for-tests"
DB_URL = "postgresql://acf:db-password-for-tests@db:5432/acf"
REDIS_URL = "redis://:redis-password-for-tests@redis:6379/0"
# Inline values: the chart writes them into its own Secret.
INLINE = {
    "secretKey": SECRET_KEY,
    "llm.apiKey": LLM_KEY,
    "database.url": DB_URL,
    "publicUrl": "https://acf.example.com",
}
PROD = CHART / "ci" / "prod-values.yaml"
SECRET_VARS = {
    "ACF_SECRET_KEY",
    "ACF_LLM_API_KEY",
    "ACF_DB_URL",
    "ACF_REDIS_URL",
    "ACF_ADMIN_PASSWORD",
    "ACF_SMTP_PASSWORD",
}


def render(
    values: dict[str, object] | None = None, files: tuple[Path, ...] = (), release: str = "acf"
) -> subprocess.CompletedProcess:
    args = ["helm", "template", release, str(CHART), "--namespace", NAMESPACE]
    for f in files:
        args += ["-f", str(f)]
    for k, v in (values or {}).items():
        text = str(v).lower() if isinstance(v, bool) else str(v)
        args += ["--set-string" if isinstance(v, str) else "--set", f"{k}={text}"]
    return subprocess.run(args, capture_output=True, text=True, timeout=60)


def docs(values: dict[str, object] | None = None, files: tuple[Path, ...] = (), release: str = "acf") -> list[dict]:
    res = render(values, files, release)
    assert res.returncode == 0, res.stderr
    return [d for d in yaml.safe_load_all(res.stdout) if d]


def refused(values: dict[str, object], files: tuple[Path, ...] = ()) -> str:
    res = render(values, files)
    assert res.returncode != 0, "rendered"
    return res.stderr


def one(rendered: list[dict], kind: str, name: str | None = None) -> dict:
    [doc] = [d for d in rendered if d["kind"] == kind and (name is None or d["metadata"]["name"] == name)]
    return doc


def hook(rendered: list[dict], event: str) -> list[dict]:
    """The objects Helm makes on a hook event (pre-install, pre-delete, ...)."""
    return [d for d in rendered if event in d["metadata"].get("annotations", {}).get("helm.sh/hook", "").split(",")]


def values_file(tmp_path: Path, values: dict) -> Path:
    """Values that `--set` can't carry, such as keys with a newline."""
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    return path


def pod_specs(rendered: list[dict]) -> dict[str, dict]:
    return {
        f"{d['kind']}/{d['metadata']['name']}": d["spec"]["template"]["spec"]
        for d in rendered
        if d["kind"] in ("Deployment", "Job")
    }


def env(spec: dict) -> dict[str, dict]:
    return {e["name"]: e for e in spec["containers"][0]["env"]}


CONFIGS = {"inline": ({**INLINE, "redis.url": REDIS_URL, "replicas": 2}, ()), "prod": ({}, (PROD,))}


@pytest.mark.parametrize("values,files", CONFIGS.values(), ids=CONFIGS.keys())
def test_every_pod_meets_pod_security_restricted(values, files):
    for where, spec in pod_specs(docs(values, files)).items():
        pod = spec["securityContext"]
        assert pod["runAsNonRoot"] is True and pod["runAsUser"] == 10001, where
        assert pod["seccompProfile"] == {"type": "RuntimeDefault"}, where
        assert not any(spec.get(k) for k in ("hostNetwork", "hostPID", "hostIPC")), where
        assert all(set(v) <= {"name", "persistentVolumeClaim", "emptyDir"} for v in spec["volumes"]), where
        for c in spec["containers"] + spec.get("initContainers", []):
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["capabilities"] == {"drop": ["ALL"]}, where
            assert sc["runAsNonRoot"] is True and sc.get("privileged") is not True, where
            assert sc["readOnlyRootFilesystem"] is True, where
            assert "ports" not in c or all("hostPort" not in p for p in c["ports"]), where


@pytest.mark.parametrize("values,files", CONFIGS.values(), ids=CONFIGS.keys())
def test_pods_get_secrets_only_as_secret_references(values, files):
    """The app's ServiceAccount can read every pod spec in its namespace."""
    rendered = docs(values, files)
    for where, spec in pod_specs(rendered).items():
        for name, var in env(spec).items():
            if name in SECRET_VARS:
                assert set(var) == {"name", "valueFrom"} and "secretKeyRef" in var["valueFrom"], (where, var)
        assert "envFrom" not in spec["containers"][0], where
    workloads = yaml.safe_dump([d for d in rendered if d["kind"] != "Secret"])
    for secret in (SECRET_KEY, LLM_KEY, DB_URL, REDIS_URL, "db-password-for-tests", "redis-password-for-tests"):
        assert secret not in workloads


def test_inline_secrets_go_into_a_hook_secret_made_before_the_migrate_job():
    rendered = docs({**INLINE, "redis.url": REDIS_URL})
    secret, job = one(rendered, "Secret"), one(rendered, "Job", "acf-migrate")
    assert secret["stringData"] == {
        "ACF_SECRET_KEY": SECRET_KEY,
        "ACF_LLM_API_KEY": LLM_KEY,
        "ACF_DB_URL": DB_URL,
        "ACF_REDIS_URL": REDIS_URL,
    }
    # A rollback re-applies its revision's Secret: a failed upgrade has already replaced it.
    assert secret["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade,pre-rollback"
    assert job["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade"
    weight = lambda d: int(d["metadata"]["annotations"]["helm.sh/hook-weight"])  # noqa: E731
    assert weight(secret) < weight(job)
    refs = {
        n: v["valueFrom"]["secretKeyRef"]["name"]
        for n, v in env(one(rendered, "Deployment")["spec"]["template"]["spec"]).items()
        if "valueFrom" in v
    }
    assert refs == dict.fromkeys(
        ("ACF_SECRET_KEY", "ACF_DB_URL", "ACF_REDIS_URL", "ACF_LLM_API_KEY"), secret["metadata"]["name"]
    )


def test_with_secrets_managed_elsewhere_the_chart_makes_none():
    rendered = docs(files=(PROD,))
    assert not [d for d in rendered if d["kind"] == "Secret"]
    app = env(one(rendered, "Deployment")["spec"]["template"]["spec"])
    assert app["ACF_DB_URL"]["valueFrom"]["secretKeyRef"] == {"name": "acf-db-app", "key": "uri"}
    assert app["ACF_SECRET_KEY"]["valueFrom"]["secretKeyRef"] == {"name": "acf-secrets", "key": "ACF_SECRET_KEY"}
    assert app["ACF_LLM_API_KEY"]["valueFrom"]["secretKeyRef"]["optional"] is True


def test_the_migrate_job_runs_before_installs_and_upgrades_with_the_apps_key():
    job = one(docs(INLINE), "Job", "acf-migrate")
    assert job["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade"
    spec = job["spec"]["template"]["spec"]
    assert spec["containers"][0]["command"] == ["acf-migrate"]
    assert spec["restartPolicy"] == "Never" and spec["automountServiceAccountToken"] is False
    assert {"ACF_SECRET_KEY", "ACF_DB_URL"} <= set(env(spec))


def test_the_app_runs_sandboxes_on_kubernetes_and_never_migrates():
    rendered = docs(INLINE)
    app = env(one(rendered, "Deployment")["spec"]["template"]["spec"])
    values = {n: v.get("value") for n, v in app.items()}
    assert values["ACF_MIGRATE_ON_START"] == "false"
    assert values["ACF_SANDBOX"] == "kubernetes"
    assert values["ACF_K8S_NAMESPACE"] == NAMESPACE
    assert values["ACF_K8S_DATA_CLAIM"] == one(rendered, "PersistentVolumeClaim")["metadata"]["name"]
    assert values["ACF_DATA_DIR"] == "/data" and values["ACF_COOKIE_SECURE"] == "true"
    claim = one(rendered, "PersistentVolumeClaim")
    assert claim["spec"]["accessModes"] == ["ReadWriteMany"]


@pytest.mark.parametrize("pre_stop,grace,margin", [(10, 20, 10), (3, 120, 5)])
def test_the_grace_period_covers_the_prestop_sleep_and_the_shutdown_grace(pre_stop, grace, margin):
    values = {
        **INLINE,
        "shutdown.preStopSleepSeconds": pre_stop,
        "shutdown.graceSeconds": grace,
        "shutdown.marginSeconds": margin,
    }
    spec = one(docs(values), "Deployment")["spec"]["template"]["spec"]
    container = spec["containers"][0]
    assert container["lifecycle"]["preStop"]["exec"]["command"] == ["sleep", str(pre_stop)]
    assert env(spec)["ACF_SHUTDOWN_GRACE"]["value"] == str(grace)
    assert spec["terminationGracePeriodSeconds"] == pre_stop + grace + margin


def test_the_default_grace_period_covers_the_apps_slowest_shutdown():
    """After the preStop sleep comes SIGTERM: running agents get ACF_SHUTDOWN_GRACE, stopped ones up to
    STOPPED_RUNS_TIMEOUT more, then the bus closes (up to BUS_CLOSE_TIMEOUT) and telemetry flushes (up to
    TELEMETRY_TIMEOUT)."""
    from acf import bus, main
    from acf.agent import loop

    spec = one(docs(INLINE), "Deployment")["spec"]["template"]["spec"]
    pre_stop = int(spec["containers"][0]["lifecycle"]["preStop"]["exec"]["command"][1])
    grace = float(env(spec)["ACF_SHUTDOWN_GRACE"]["value"])
    slowest = pre_stop + grace + loop.STOPPED_RUNS_TIMEOUT + bus.BUS_CLOSE_TIMEOUT + main.TELEMETRY_TIMEOUT
    assert spec["terminationGracePeriodSeconds"] >= slowest


def test_probes_and_the_service():
    rendered = docs(INLINE)
    container = one(rendered, "Deployment")["spec"]["template"]["spec"]["containers"][0]
    assert container["livenessProbe"]["httpGet"]["path"] == "/api/health"
    assert container["readinessProbe"]["httpGet"]["path"] == "/api/health/ready"
    assert one(rendered, "Service")["spec"]["ports"][0]["targetPort"] == "http"


@pytest.mark.parametrize(
    "values",
    [{"replicas": 2}, {"autoscaling.enabled": True, "autoscaling.maxReplicas": 3}],
    ids=["replicas", "autoscaling"],
)
def test_more_than_one_replica_needs_redis(values):
    assert "More than one app replica needs Redis" in refused({**INLINE, **values})
    assert docs({**INLINE, **values, "redis.url": REDIS_URL})
    assert docs({**INLINE, **values, "redis.existingSecret.name": "acf-redis"})


@pytest.mark.parametrize(
    "values,message",
    [
        ({"secretKey": ""}, "Set secretKey"),
        ({"secretKey": "too-short"}, "Set secretKey"),
        ({"database.url": ""}, "Set database.url"),
        ({"publicUrl": ""}, "Set publicUrl"),
        ({"existingSecret": "acf-secrets"}, "leave secretKey and llm.apiKey empty"),
        ({"env.ACF_SANDBOX": "local"}, "the chart sets ACF_SANDBOX itself"),
        ({"env.ACF_DB_URL": DB_URL}, "the chart sets ACF_DB_URL itself"),
        ({"otel.ACF_X": "1"}, "must start with OTEL_"),
        ({"sandbox.image": 'x" || true || "'}, "sandbox.image must be an image reference"),
        ({"fullnameOverride": 'acf" || true || "'}, "fullnameOverride"),
        ({"fullnameOverride": "Acf"}, "fullnameOverride"),
        ({"persistence.existingClaim": 'acf-data" || true || "'}, "persistence.existingClaim"),
        ({"persistence.existingClaim": "-data"}, "persistence.existingClaim"),
    ],
)
def test_values_that_dont_work_are_refused(values, message):
    assert message in refused({**INLINE, **values})


def test_names_pasted_into_the_admission_policy_are_names():
    rendered = docs({**INLINE, "fullnameOverride": "chat", "persistence.existingClaim": "nfs.acf-data"})
    policy = one(rendered, "ValidatingAdmissionPolicy", f"acf-sandbox-pods-{NAMESPACE}")
    assert policy["spec"]["matchConditions"][0]["expression"].endswith(f':{NAMESPACE}:chat"')
    assert {"name": "claim", "expression": '"nfs.acf-data"'} in policy["spec"]["variables"]


# A name that renders as two more env entries, the first one setting ACF_SANDBOX.
INJECTED = "X\n            - name: ACF_SANDBOX\n              value: local\n            - name: Y"


@pytest.mark.parametrize(
    "values,message",
    [
        ({"otel": {f"OTEL_{INJECTED}": "1"}}, "otel: "),
        ({"env": {f"ACF_{INJECTED}": "1"}}, "env: "),
        ({"env": {"ACF X": "1"}}, "env: "),
        ({"extraEnv": [{"name": "ACF_SANDBOX", "value": "local"}]}, "the chart sets ACF_SANDBOX itself"),
        (
            {"extraEnv": [{"name": "ACF_DB_URL", "valueFrom": {"secretKeyRef": {"name": "db", "key": "url"}}}]},
            "the chart sets ACF_DB_URL itself",
        ),
        ({"extraEnv": [{"name": "ACF_ADMIN_PASSWORD", "value": "hunter22"}]}, "ACF_ADMIN_PASSWORD is a secret"),
        ({"env": {"ACF_ADMIN_PASSWORD": "hunter22"}}, "ACF_ADMIN_PASSWORD is a secret"),
        ({"env": {"ACF_SMTP_PASSWORD": "hunter22"}}, "ACF_SMTP_PASSWORD is a secret"),
        ({"env": {"FORWARDED_ALLOW_IPS": "1.2.3.4"}}, "env: set trustedProxies instead of FORWARDED_ALLOW_IPS"),
        (
            {"extraEnv": [{"name": "FORWARDED_ALLOW_IPS", "value": "1.2.3.4"}]},
            "extraEnv: set trustedProxies instead of FORWARDED_ALLOW_IPS",
        ),
    ],
    ids=[
        "otel-newline",
        "env-newline",
        "env-space",
        "extra-managed",
        "extra-managed-ref",
        "extra-plain-secret",
        "env-secret",
        "env-smtp-secret",
        "env-managed-proxy",
        "extra-managed-proxy",
    ],
)
def test_env_names_cant_inject_or_override_settings(tmp_path, values, message):
    err = refused(INLINE, (values_file(tmp_path, values),))
    assert message in err, err


def test_env_otel_and_extra_env_reach_the_app_by_name(tmp_path):
    values = {
        "env": {"ACF_ALLOW_SIGNUP": "false", "_ACF_x1": "x y"},
        "otel": {"OTEL_SERVICE_NAME": "acf"},
        "extraEnv": [{"name": "ACF_ADMIN_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "admin", "key": "pw"}}}],
    }
    app = env(one(docs(INLINE, (values_file(tmp_path, values),)), "Deployment")["spec"]["template"]["spec"])
    assert app["ACF_ALLOW_SIGNUP"]["value"] == "false" and app["_ACF_x1"]["value"] == "x y"
    assert app["OTEL_SERVICE_NAME"]["value"] == "acf"
    assert app["ACF_ADMIN_PASSWORD"]["valueFrom"]["secretKeyRef"] == {"name": "admin", "key": "pw"}
    assert app["ACF_SANDBOX"]["value"] == "kubernetes"
    assert app["FORWARDED_ALLOW_IPS"]["value"] == "*"  # the ingress's X-Forwarded-For names each client


def checksum(rendered: list[dict]) -> str:
    return one(rendered, "Deployment")["spec"]["template"]["metadata"]["annotations"]["checksum/secret"]


@pytest.mark.parametrize("url", [{"database.url": DB_URL}, {"redis.url": REDIS_URL}], ids=["database", "redis"])
def test_the_restart_checksum_doesnt_reveal_secrets(url):
    """Anyone who can read pods sees the annotation. A plain hash of a Secret holding only a database URL, all of
    it predictable but the password, would let them guess that password offline: the hashed values always
    include secretKey, so a Secret managed elsewhere (existingSecret) comes with URLs managed elsewhere too."""
    managed = {"existingSecret": "acf-secrets", "secretKey": "", "llm.apiKey": "", "database.url": ""}
    database = {"database.existingSecret.name": "acf-db"}
    assert "give the database and Redis URLs as Secrets too" in refused({**INLINE, **managed, **database, **url})
    rendered = docs({**INLINE, "redis.url": REDIS_URL})
    assert checksum(rendered) != checksum(docs({**INLINE, "redis.url": REDIS_URL, "secretKey": SECRET_KEY + "x"}))


def test_a_new_secret_value_restarts_the_pods():
    assert checksum(docs(INLINE)) == checksum(docs(INLINE))
    assert checksum(docs(INLINE)) != checksum(docs({**INLINE, "database.url": DB_URL + "?sslmode=require"}))
    assert checksum(docs(INLINE)) != checksum(docs({**INLINE, "llm.apiKey": LLM_KEY + "2"}))


def test_uninstall_stops_the_app_then_deletes_the_sandbox_pods():
    """Sandbox pods are the app's, not the release's. A pre-delete hook scales the app to 0, takes away its
    ServiceAccount's right to make pods (anyone holding its token could go on) and waits for the app pods to stop,
    then deletes the sandbox pods (Helm deletes release objects after pre-delete hooks). Should it fail, the pods
    are left, and so are their NetworkPolicies."""
    rendered = docs(INLINE)
    [job] = [d for d in hook(rendered, "pre-delete") if d["kind"] == "Job"]
    spec = job["spec"]["template"]["spec"]
    app = one(rendered, "Deployment")
    assert spec["containers"][0]["image"] == app["spec"]["template"]["spec"]["containers"][0]["image"]
    assert spec["restartPolicy"] == "Never"
    script = spec["containers"][0]["command"][-1]
    app_pods = ",".join(f"{k}={v}" for k, v in app["spec"]["selector"]["matchLabels"].items())
    [grant] = [
        d["metadata"]["name"]
        for d in rendered
        if d["kind"] == "RoleBinding" and "helm.sh/hook" not in d["metadata"].get("annotations", {})
    ]
    account = app["spec"]["template"]["spec"]["serviceAccountName"]
    assert one(rendered, "RoleBinding", grant)["subjects"][0]["name"] == account
    steps = [
        f"kubectl scale deployment/{app['metadata']['name']} --namespace={NAMESPACE} --replicas=0",
        f"kubectl delete rolebinding {grant} --namespace={NAMESPACE} --ignore-not-found",
        f"kubectl wait pod --for=delete --selector={app_pods} --namespace={NAMESPACE}",
        f"kubectl delete pod --selector=acf.sandbox=1 --namespace={NAMESPACE} --wait --ignore-not-found",
    ]
    assert all(step in script for step in steps), script
    assert sorted(steps, key=script.index) == steps
    # It waits out the app pods' grace period, and still has a minute to delete the sandbox pods.
    wait = app["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] + 30
    assert f"--timeout={wait}s" in script and job["spec"]["activeDeadlineSeconds"] >= wait + 60
    policies = [d for d in rendered if d["kind"] == "NetworkPolicy"]
    assert policies and all(p["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep" for p in policies)


def test_the_uninstall_hook_brings_its_own_identity():
    """A first install whose migrate Job failed made no release objects, the app's ServiceAccount included: the
    hook makes its own ServiceAccount, Role and RoleBinding, as hooks before its Job, allowed only to scale the
    app, delete the app's RoleBinding, and delete pods. The access admission policy holds that ServiceAccount
    to sandbox pods, as it holds the app's."""
    rendered = docs(INLINE)
    made = {d["kind"]: d for d in hook(rendered, "pre-delete")}
    assert set(made) == {"ServiceAccount", "Role", "RoleBinding", "Job"}
    weight = lambda d: int(d["metadata"]["annotations"]["helm.sh/hook-weight"])  # noqa: E731
    for kind in ("ServiceAccount", "Role", "RoleBinding"):
        assert weight(made[kind]) < weight(made["Job"]), kind
        policy = made[kind]["metadata"]["annotations"]["helm.sh/hook-delete-policy"]
        assert policy == "before-hook-creation,hook-succeeded", kind
    account = made["ServiceAccount"]["metadata"]["name"]
    app = one(rendered, "Deployment")
    job = made["Job"]["spec"]["template"]["spec"]
    assert job["serviceAccountName"] == account != app["spec"]["template"]["spec"]["serviceAccountName"]
    assert job["automountServiceAccountToken"] is True
    assert made["RoleBinding"]["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": made["Role"]["metadata"]["name"],
    }
    assert made["RoleBinding"]["subjects"] == [{"kind": "ServiceAccount", "name": account, "namespace": NAMESPACE}]
    name = [app["metadata"]["name"]]
    assert made["Role"]["rules"] == [
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list", "watch", "delete"]},
        {"apiGroups": ["apps"], "resources": ["deployments"], "resourceNames": name, "verbs": ["get"]},
        {"apiGroups": ["apps"], "resources": ["deployments/scale"], "resourceNames": name, "verbs": ["patch"]},
        {
            "apiGroups": ["rbac.authorization.k8s.io"],
            "resources": ["rolebindings"],
            "resourceNames": ["acf-sandboxes"],
            "verbs": ["delete"],
        },
    ]
    access = one(rendered, "ValidatingAdmissionPolicy", f"acf-sandbox-access-{NAMESPACE}")
    assert f'"system:serviceaccount:{NAMESPACE}:{account}"' in access["spec"]["matchConditions"][0]["expression"]


def test_long_release_names_make_valid_names():
    release = "a-release-name-of-fifty-three-characters-0123456789ab"
    assert len(release) == 53  # Helm's limit
    rendered = docs(INLINE, release=release)
    names = [d["metadata"]["name"] for d in rendered]
    assert [n for n in names if len(n) > 63 or n.endswith("-")] == []
    jobs = [d["metadata"]["name"] for d in rendered if d["kind"] == "Job"]
    assert len(set(jobs)) == len(jobs) == 2
    claim = one(rendered, "PersistentVolumeClaim")["metadata"]["name"]
    volumes = one(rendered, "Deployment")["spec"]["template"]["spec"]["volumes"]
    assert volumes[0]["persistentVolumeClaim"] == {"claimName": claim}


def test_otel_settings_reach_the_app():
    app = env(one(docs(files=(PROD,)), "Deployment")["spec"]["template"]["spec"])
    assert app["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"] == "http://otel-collector.observability:4318"


def test_the_guardrails_are_deploy_kubernetes_filled_in():
    """No copy to drift: the chart renders deploy/kubernetes/*.yaml themselves (guardrails/ links to them), the
    same as `envsubst` would."""
    rendered = docs({**INLINE, "sandbox.image": "registry.example/acf-sandbox:1", "sandbox.runtimeClass": "gvisor"})
    deployment = one(rendered, "Deployment")["spec"]["template"]["spec"]
    fill = {
        "NAMESPACE": NAMESPACE,
        "SERVICE_ACCOUNT": deployment["serviceAccountName"],
        "IMAGE": "registry.example/acf-sandbox:1",
        "DATA_CLAIM": deployment["volumes"][0]["persistentVolumeClaim"]["claimName"],
        "RUNTIME_CLASS": "gvisor",
    }
    for f in ("rbac", "admission-policy", "network-policy"):
        assert (CHART / "guardrails" / f"{f}.yaml").resolve() == (GUARDRAILS / f"{f}.yaml").resolve()
        expected = [
            d for d in yaml.safe_load_all(string.Template((GUARDRAILS / f"{f}.yaml").read_text()).substitute(fill)) if d
        ]
        for doc in expected:
            name = doc["metadata"]["name"]
            assert one(rendered, doc["kind"], name) == doc, f"{f}.yaml: {doc['kind']} {name}"
    assert env(deployment)["ACF_SANDBOX_IMAGE"]["value"] == fill["IMAGE"]
    assert env(deployment)["ACF_SANDBOX_RUNTIME"]["value"] == "gvisor"
