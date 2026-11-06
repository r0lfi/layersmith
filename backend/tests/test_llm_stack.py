"""AI POC: request validation, memory plan, router configuration, generated files, kit and API.

No GPU and no container runtime are needed. Two optional checks use real tools when present:

  * LAYERSMITH_VLLM_SR=/path/to/vllm-sr  (pip install vllm-sr==0.4.0): every generated router configuration
    is validated by Semantic Router's own `vllm-sr config validate`;
  * /usr/libexec/podman/quadlet: the generated Quadlet units are parsed by Quadlet itself (-dryrun).

The stack running for real (router, Envoy, Open WebUI and mock model servers) is test_llm_stack_live.py.
"""

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import io
from pathlib import Path

import pytest
import yaml

from layersmith.aiml import recipes as aiml_recipes
from layersmith.aiml.catalog import AimlError
from layersmith.core import containerfile as cf
from layersmith.core.spec import InvalidSpec, validate_spec
from layersmith.llmstack import catalog, kit, recipes, render, routerconfig as rc
from layersmith.llmstack.catalog import LlmStackError
from tests import llmstack_mock_vllm
from tests.test_api import client, run_pending_build  # noqa: F401 - fixture
from tests.test_builds import FakeBackend

VLLM_SR = os.environ.get("LAYERSMITH_VLLM_SR")
QUADLET = "/usr/libexec/podman/quadlet"


def resolved(profile="h200", **changes):
    request = recipes.default_request(profile)
    request.update(changes)
    return recipes.resolve(request)


def stack_spec(profile="h200", **changes):
    request = recipes.default_request(profile)
    request.update(changes)
    return {"aiml": {"template": "vllm", "version": "v0.32.0", "mode": "custom", "stack": request}}


# ------------------------------------------------------------ the request

def test_both_profiles_resolve_with_a_plan_that_fits():
    for profile in catalog.PROFILES:
        recipe = resolved(profile)
        assert recipe["errors"] == []
        for gpu in recipe["plan"]["per_gpu"]:
            assert gpu["autostart_fraction"] <= catalog.MAX_GPU_FRACTION
        for model in recipe["models"]:
            assert model["estimate"]["status"] == "ok", model["alias"]
            assert model["estimate"]["full_sequences"] >= 1


def test_h200_runs_five_models_at_once_and_lightweight_starts_small():
    h200, light = resolved("h200"), resolved("lightweight")
    assert h200["plan"]["autostart"] == 5 and h200["plan"]["configured"] == 5
    assert light["plan"]["configured"] == 3 and light["plan"]["autostart"] == 2
    assert "Configured models cost no GPU memory until started" in light["plan"]["summary"]
    # The coding model is configured but not running: coding requests fall back to the general model.
    coding = next(r for r in light["routes"] if r["route"] == "coding")
    assert coding["models"] == ["general"]


def test_memory_overcommit_is_refused_with_the_numbers():
    request = recipes.default_request("lightweight")
    request["models"][2]["autostart"] = True
    with pytest.raises(LlmStackError, match=r"GPU 0: .*reserve 23.0 of 15.6 GiB"):
        recipes.resolve(request)
    plan = recipes.resolve(request, strict=False)
    assert plan["errors"] and plan["plan"]["per_gpu"][0]["autostart_gib"] == 23.0


def test_budget_too_small_for_weights_or_one_sequence_is_an_error():
    request = recipes.default_request("h200")
    request["models"][0]["gpu_memory_gib"] = 12
    with pytest.raises(LlmStackError, match="does not even hold its weights"):
        recipes.resolve(request)
    request = recipes.default_request("h200")
    request["models"][0]["gpu_memory_gib"] = 18.5   # weights 15.3 + overhead, KV < one 32768-token sequence
    with pytest.raises(LlmStackError, match="one 32768-token sequence needs"):
        recipes.resolve(request)


def test_context_longer_than_the_model_supports_is_refused():
    request = recipes.default_request("h200")
    request["models"][3]["max_model_len"] = 8192          # Qwen2.5-Math: 4096
    with pytest.raises(LlmStackError, match="more than the model supports .4096."):
        recipes.resolve(request)


@pytest.mark.parametrize("change, message", [
    ({"alias": "Coding Model"}, "alias"),
    ({"roles": ["poetry"]}, "roles"),
    ({"gpus": [3]}, "do not exist"),
    ({"gpus": [0], "tensor_parallel_size": 2}, "needs exactly 2 GPUs"),
    ({"tool_parser": "nonsense"}, "not a tool parser"),
    ({"reasoning_parser": "nonsense"}, "not a reasoning parser"),
    ({"source": "local", "local_path": "relative/path"}, "absolute path"),
    ({"source": "hf", "repo_id": "not a repo"}, "Hugging Face id"),
    ({"extra_args": ["--enforce-eager"]}, "unknown setting"),
])
def test_invalid_model_settings_are_refused(change, message):
    request = recipes.default_request("h200")
    request["models"][0].update(change)
    with pytest.raises(LlmStackError, match=message):
        recipes.resolve(request)


def test_tensor_parallel_model_across_two_gpus():
    request = recipes.default_request("h200")
    request["gpu_count"] = 2
    request["models"][0].update({"gpus": [0, 1], "tensor_parallel_size": 2})
    recipe = recipes.resolve(request)
    general = recipe["models"][0]
    assert general["tensor_parallel_size"] == 2
    assert general["estimate"]["weights_gib"] == pytest.approx(16.38e9 / 2 ** 30 / 2, abs=0.01)
    assert recipe["plan"]["per_gpu"][1]["autostart"] == ["general"]
    compose = render.compose(render.with_folders(recipe, {}), "img")
    assert compose["services"]["vllm-general"]["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"] \
        == ["0", "1"]
    assert compose["services"]["vllm-general"]["shm_size"] == "16gb"


def test_remote_code_is_off_by_default_and_warned_about_when_on():
    assert not any(m["trust_remote_code"] for m in resolved()["models"])
    request = recipes.default_request("h200")
    request["models"][0]["trust_remote_code"] = True
    recipe = recipes.resolve(request)
    assert any("--trust-remote-code runs Python code" in w for w in recipe["warnings"])
    assert render.model_env(render.with_folders(recipe, {})["models"][0])["LLMSTACK_TRUST_REMOTE_CODE"] == "1"


def test_monitoring_components_need_prometheus():
    with pytest.raises(LlmStackError, match="add Prometheus"):
        resolved(components=["grafana"])


def test_local_and_hugging_face_models_take_facts_from_the_request():
    request = recipes.default_request("h200")
    request["models"].append({"alias": "local-llm", "roles": ["general"], "source": "local",
                              "local_path": "/data/models/my-model", "gpu_memory_gib": 8, "autostart": False,
                              "facts": {"weights_gb": 1.0, "layers": 24, "kv_heads": 2, "head_dim": 64,
                                        "context": 32768}})
    request["models"].append({"alias": "phi", "roles": ["general"], "source": "hf", "repo_id": "microsoft/phi-4",
                              "gpu_memory_gib": 9, "autostart": False, "facts": {"weights_gb": 29.3}})
    recipe = recipes.resolve(request, strict=False)
    local = next(m for m in recipe["models"] if m["alias"] == "local-llm")
    assert local["estimate"]["status"] == "ok" and local["folder"] is None
    phi = next(m for m in recipe["models"] if m["alias"] == "phi")
    assert phi["estimate"]["status"] == "no_room" and any("phi" in e for e in recipe["errors"])
    assert any("is expected on the GPU server" in w for w in recipe["warnings"])


# ------------------------------------------------- the AI/ML integration

def test_stack_builds_on_the_verified_vllm_image_without_installing_anything():
    spec = validate_spec(stack_spec())
    assert spec["base"]["source"].startswith("docker.io/vllm/vllm-openai:v0.32.0@sha256:befccf0e")
    text, packages, warnings = cf.generate({"name": "llmstack"}, spec, base_digest="sha256:" + "a" * 64,
                                           image_ref="localhost/llmstack-vllm:1.0.0")
    assert packages == []
    assert 'ENTRYPOINT ["/usr/local/bin/llmstack-serve"]' in text
    assert "COPY --chmod=0755 llmstack/image/ /opt/layersmith/llmstack/" in text
    assert "io.layersmith.llmstack.models=\"general coding reasoning math fast\"" in text
    assert "pip install" not in text.split("llmstack/image")[1]
    recipe = aiml_recipes.resolve(spec["aiml"])
    assert aiml_recipes.default_names(recipe) == {"name": "llmstack", "repository": "localhost/llmstack-vllm",
                                                  "tag": "1.0.0"}


@pytest.mark.parametrize("change, message", [
    ({"template": "nvidia-pytorch", "version": None}, "built on the vLLM template"),
    ({"mode": "import"}, "Build a custom image"),
    ({"pip": ["requests"]}, "keeps the verified vLLM image unchanged"),
])
def test_stack_refuses_other_bases_and_extra_packages(change, message):
    request = stack_spec()["aiml"]
    request.update({k: v for k, v in change.items() if v is not None})
    if change.get("version", 1) is None:
        request.pop("version")
    with pytest.raises(AimlError, match=message):
        aiml_recipes.resolve(request)
    with pytest.raises(InvalidSpec):
        validate_spec({"aiml": request})


def test_image_context_carries_the_programs_and_the_shared_router_module(tmp_path):
    written = render.write_image_context(tmp_path)
    assert {"llmstack/image/llmstack-serve", "llmstack/image/llmstack-sync", "llmstack/image/llmstack-selftest",
            "llmstack/image/llmstack_routerconfig.py"} <= set(written)
    assert (tmp_path / "llmstack/image/llmstack_routerconfig.py").read_text() == \
        Path(rc.__file__).read_text()
    for name in render.IMAGE_PROGRAMS:
        assert os.access(tmp_path / "llmstack/image" / name, os.X_OK)


# ------------------------------------------------- router configuration

STACK = {"models": [{"alias": "general", "roles": ["general"], "endpoint": "vllm-general:8000", "max_model_len": 32768},
                    {"alias": "coding", "roles": ["coding"], "endpoint": "vllm-coding:8000", "max_model_len": 32768},
                    {"alias": "math", "roles": ["math"], "endpoint": "vllm-math:8000", "max_model_len": 4096},
                    {"alias": "fast", "roles": ["fast"], "endpoint": "vllm-fast:8000", "max_model_len": 32768}]}


def decisions(config):
    return {d["name"]: [m["model"] for m in d.get("modelRefs", [])] for d in config["routing"]["decisions"]}


def test_only_ready_models_are_configured_and_routes_fall_back():
    config = rc.build(STACK, catalog.DEFAULT_POLICY, ["general", "fast"])
    assert [m["name"] for m in config["providers"]["models"]] == ["general", "fast"]
    routes = decisions(config)
    assert routes["coding"] == ["general"]            # coding stopped -> its fallback role
    assert routes["simple"] == ["fast", "general"]
    assert routes["default"][0] == "general"
    assert config["providers"]["defaults"]["model"] == "general"
    assert config["global"]["router"]["auto_model_names"] == ["vllm-sr/auto"]


def test_a_route_without_ready_models_is_left_out():
    policy = copy.deepcopy(catalog.DEFAULT_POLICY)
    for route in policy["routes"]:
        route["fallback_roles"] = []
    config = rc.build(STACK, policy, ["general"])
    assert set(decisions(config)) == {"default"}


def test_no_ready_model_answers_with_fast_response():
    config = rc.build(STACK, catalog.DEFAULT_POLICY, [])
    assert config["providers"]["models"] == []
    [only] = config["routing"]["decisions"]
    assert only["plugins"][0]["type"] == "fast_response"
    assert "No language model is ready" in only["plugins"][0]["configuration"]["message"]


def test_signals_are_classifier_and_embedding_based_not_only_keywords():
    config = rc.build(STACK, catalog.DEFAULT_POLICY, ["general", "coding", "math", "fast"])
    signals = config["routing"]["signals"]
    assert {d["name"] for d in signals["domains"]} == {"computer science", "math"}
    assert {e["name"] for e in signals["embeddings"]} >= {"coding_examples", "math_examples", "simple_examples"}
    assert signals["complexity"][0]["name"] == "reasoning_complexity"
    # Norwegian and English examples side by side.
    examples = " ".join(next(e for e in signals["embeddings"] if e["name"] == "coding_examples")["candidates"])
    assert "Ansible-playbook" in examples and "Python function" in examples
    catalog_cfg = config["global"]["model_catalog"]
    assert catalog_cfg["system"]["domain_classifier"] == "models/Vela-1.0-Encoder-307M-Domain"
    assert catalog_cfg["embeddings"]["semantic"]["mmbert_model_path"] == "models/Vela-1.0-Encoder-307M-Embedding"
    # Math is kept away from inputs its 4096-token model cannot take.
    math = next(d for d in config["routing"]["decisions"] if d["name"] == "math")
    assert math["rules"]["operator"] == "AND"
    cards = {c["name"]: c["context_window_size"] for c in config["routing"]["modelCards"]}
    assert cards["math"] == 4096


def test_yaml_output_round_trips(tmp_path):
    for ready in ([], ["general"], ["general", "coding", "math", "fast"]):
        config = rc.build(STACK, catalog.DEFAULT_POLICY, ready)
        assert yaml.safe_load(rc.dump_yaml(config)) == config
    tricky = {"a": "yes", "b": "1.5", "c": "x: y", "d": "æøå \"quoted\"", "e": [], "f": {}, "g": "-dash", "h": None}
    assert yaml.safe_load(rc.dump_yaml(tricky)) == tricky


@pytest.mark.parametrize("change, message", [
    ({"routes": [{"name": "x", "role": "coding"}]}, "matches nothing"),
    ({"routes": [{"name": "Bad Name", "role": "coding", "keywords": ["a"]}]}, "lower case"),
    ({"routes": [{"name": "x", "role": "chef", "keywords": ["a"]}]}, "role must be"),
    ({"routes": [{"name": "x", "role": "coding", "domains": ["cooking"]}]}, "domains must be"),
    ({"routes": [{"name": "x", "role": "coding", "examples": ["a"], "example_threshold": 2}]}, "between 0 and 1"),
    ({"default_role": "nobody"}, "default_role"),
    ({"surprise": True}, "Unknown routing policy setting"),
])
def test_invalid_policies_are_refused(change, message):
    policy = {**copy.deepcopy(catalog.DEFAULT_POLICY), **change}
    with pytest.raises(rc.PolicyError, match=message):
        rc.normalise_policy(policy)


@pytest.mark.skipif(not VLLM_SR, reason="set LAYERSMITH_VLLM_SR to a vllm-sr 0.4.0 CLI to validate against it")
def test_generated_configurations_pass_vllm_sr_config_validate(tmp_path):
    for profile in catalog.PROFILES:
        recipe = resolved(profile)
        aliases = [m["alias"] for m in recipe["models"]]
        for ready in ([], aliases[:1], aliases):
            path = tmp_path / f"{profile}-{len(ready)}.yaml"
            path.write_text(rc.render(recipe["stack"], recipe["policy"], ready))
            done = subprocess.run([VLLM_SR, "config", "validate", "--config", str(path)], capture_output=True,
                                  text=True, timeout=120)
            assert done.returncode == 0 and "Configuration is valid" in done.stdout, done.stdout + done.stderr


# ---------------------------------------------------------- generated files

def tree(profile="h200", **changes):
    recipe = render.with_folders(resolved(profile, **changes), {})
    return recipe, render.files(recipe, "localhost/llmstack-vllm:1.0.0", "sha256:" + "b" * 64, readme="# readme")


def test_compose_publishes_only_open_webui_and_keeps_apis_internal():
    recipe, files = tree()
    compose = yaml.safe_load(files["compose.yaml"][0])
    published = {name for name, svc in compose["services"].items() if svc.get("ports")}
    assert published == {"open-webui"}
    assert compose["networks"]["internal"]["internal"] is True
    # Named bridges, so the host firewall can tell the stack's traffic apart.
    assert compose["networks"]["internal"]["driver_opts"]["com.docker.network.bridge.name"].startswith("lsag")
    for name, svc in compose["services"].items():
        assert "privileged" not in svc and "network_mode" not in svc, name
        assert not any("docker.sock" in v or "podman.sock" in v for v in svc.get("volumes", [])), name
        assert svc["cap_drop"] == ["ALL"] and svc["pull_policy"] == "never", name
    webui = compose["services"]["open-webui"]["environment"]
    assert webui["OPENAI_API_BASE_URLS"] == "http://envoy:8899/v1"
    assert webui["DEFAULT_MODELS"] == "vllm-sr/auto" and webui["OFFLINE_MODE"] == "true"
    assert webui["ENABLE_OLLAMA_API"] == "false"
    for model in recipe["models"]:
        svc = compose["services"][model["service"]]
        assert svc["networks"] == ["internal"] and svc["healthcheck"]["test"][1] == "python3"
        assert svc["volumes"][0].endswith(":ro")


def test_admin_ports_bind_to_localhost_only():
    _, files = tree(admin_ports=True)
    compose = yaml.safe_load(files["compose.yaml"][0])
    for name in ("router", "prometheus", "grafana"):
        assert compose["services"][name]["ports"][0].startswith("${ADMIN_BIND}:"), name
    assert "ADMIN_BIND=127.0.0.1" in files[".env.example"][0] and "ADMIN_PORTS=yes" in files[".env.example"][0]
    assert "AIRGAP_ADMIN_CIDRS=\n" in files[".env.example"][0]            # nobody, until someone is listed


def test_admin_ports_are_off_by_default_and_set_in_env():
    _, files = tree()
    assert "ADMIN_PORTS=no" in files[".env.example"][0]
    grafana = files["quadlet/llmstack-grafana.container"][0]
    assert "@ADMIN@PublishPort=@ADMIN_BIND@:3001:3000" in grafana and "@ADMIN@Network=llmstack-public.network" in grafana
    assert "\nPublishPort=" not in grafana                                # only llmstack install can turn it on
    # Open WebUI is published whatever the admin ports do.
    webui = files["quadlet/llmstack-open-webui.container"][0]
    assert "\nNetwork=llmstack-public.network" in webui and "@ADMIN@" not in webui


def test_lightweight_models_that_do_not_autostart_are_on_demand():
    _, files = tree("lightweight")
    compose = yaml.safe_load(files["compose.yaml"][0])
    assert compose["services"]["vllm-coding"]["profiles"] == ["on-demand"]
    assert "profiles" not in compose["services"]["vllm-general"]
    # Models start one after another.
    assert compose["services"]["vllm-general"]["depends_on"]["vllm-fast"]["condition"] == "service_healthy"
    assert "[Install]" not in files["quadlet/llmstack-vllm-coding.container"][0]
    assert "WantedBy=default.target" in files["quadlet/llmstack-vllm-general.container"][0]


def test_model_env_is_what_vllm_serve_gets(tmp_path):
    recipe, files = tree()
    env = dict(line.split("=", 1) for line in files["config/models/reasoning.env"][0].splitlines()
               if line and not line.startswith("#"))
    assert env["LLMSTACK_MODEL"] == "/models/DeepSeek-R1-Distill-Qwen-7B"
    assert env["LLMSTACK_SERVED_MODEL_NAME"] == "reasoning"
    assert env["LLMSTACK_GPU_MEMORY_UTILIZATION"] == "0.228"
    assert env["LLMSTACK_REASONING_PARSER"] == "deepseek_r1"
    render.write_image_context(tmp_path)
    done = subprocess.run([sys.executable, str(tmp_path / "llmstack/image/llmstack-serve"), "--print"],
                          env={**os.environ, **env}, capture_output=True, text=True, timeout=30)
    argv = json.loads(done.stdout)
    assert argv[:3] == ["/models/DeepSeek-R1-Distill-Qwen-7B", "--served-model-name", "reasoning"]
    for flag, value in (("--max-model-len", "32768"), ("--gpu-memory-utilization", "0.228"),
                        ("--tensor-parallel-size", "1"), ("--max-num-seqs", "48"), ("--reasoning-parser", "deepseek_r1")):
        assert argv[argv.index(flag) + 1] == value
    assert "--trust-remote-code" not in argv and "--enable-prefix-caching" in argv
    bad = subprocess.run([sys.executable, str(tmp_path / "llmstack/image/llmstack-serve"), "--print"],
                         env={**os.environ, **env, "LLMSTACK_MAX_NUM_SEQS": "lots"}, capture_output=True, text=True)
    assert bad.returncode == 2 and "not a number" in bad.stderr


def test_envoy_routes_each_model_through_its_own_health_checked_upstream():
    recipe, files = tree()
    envoy = yaml.safe_load(files["config/envoy/envoy.yaml"][0])
    clusters = {c["name"]: c for c in envoy["static_resources"]["clusters"]}
    extproc = clusters["extproc_service"]
    assert extproc["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]["socket_address"] \
        == {"address": "router", "port_value": 50051}
    for model in recipe["models"]:
        cluster = clusters[f"model_{model['alias']}"]
        assert cluster["health_checks"][0]["http_health_check"]["path"] == "/health"
    routes = envoy["static_resources"]["listeners"][0]["filter_chains"][0]["filters"][0]["typed_config"][
        "route_config"]["virtual_hosts"][0]["routes"]
    assert routes[1]["match"]["headers"][0] == {"name": "x-selected-model", "string_match": {"exact": "coding"}}
    assert envoy["admin"]["address"]["socket_address"]["address"] == "127.0.0.1"


def test_monitoring_files_follow_the_components():
    _, files = tree(components=["prometheus", "grafana", "dcgm-exporter"])
    prometheus = yaml.safe_load(files["config/prometheus/prometheus.yml"][0])
    jobs = {j["job_name"]: j for j in prometheus["scrape_configs"]}
    assert set(jobs) == {"semantic-router", "vllm", "dcgm"}
    assert len(jobs["vllm"]["static_configs"]) == 5
    dashboard = json.loads(files["config/grafana/dashboards/llmstack.json"][0])
    exprs = " ".join(t["expr"] for p in dashboard["panels"] for t in p["targets"])
    for metric in ("llm_model_requests_total", "llm_decision_match_total", "vllm:generation_tokens_total",
                   "vllm:prompt_tokens_total", "vllm:time_to_first_token_seconds_bucket",
                   "vllm:e2e_request_latency_seconds_bucket", "llm_request_errors_total", "DCGM_FI_DEV_FB_USED"):
        assert metric in exprs
    _, none = tree(components=[])
    assert not any(path.startswith(("config/prometheus", "config/grafana")) for path in none)
    assert "prometheus" not in yaml.safe_load(none["compose.yaml"][0])["services"]


def test_scripts_are_valid_bash(tmp_path):
    _, files = tree()
    script = tmp_path / "llmstack"
    script.write_text(files["bin/llmstack"][0])
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    setup = tmp_path / "setup.sh"
    setup.write_text(kit.setup_script(stack_name="llmstack", runtime="podman", vllm=None, images=[], models=[],
                                      router_models=[], metadata=["Vela|rev|config.json|abc"], webui_port=3000))
    assert subprocess.run(["bash", "-n", str(setup)]).returncode == 0
    if shutil.which("shellcheck"):
        for path in (script, setup):
            done = subprocess.run(["shellcheck", "-S", "error", str(path)], capture_output=True, text=True)
            assert done.returncode == 0, done.stdout


@pytest.mark.skipif(not os.access(QUADLET, os.X_OK), reason="Podman's quadlet generator is not installed")
def test_quadlet_accepts_the_generated_units(tmp_path):
    for profile in catalog.PROFILES:
        _, files = tree(profile, components=["prometheus", "grafana", "dcgm-exporter"], admin_ports=True)
        units = tmp_path / profile / "units"
        units.mkdir(parents=True)
        for path, (text, _) in files.items():
            if path.startswith("quadlet/"):
                text = (text.replace("@LLMSTACK_DIR@", "/opt/llmstack").replace("@LLMSTACK_MODELS_DIR@", "/opt/m")
                        .replace("@LLMSTACK_CACHE_DIR@", "/opt/c").replace("@WEBUI_BIND@", "0.0.0.0")
                        .replace("@WEBUI_PORT@", "3000").replace("@LLMSTACK_MODEL_START_SECONDS@", "900")
                        .replace("@ADMIN@", "").replace("@ADMIN_BIND@", "10.10.0.15"))
                (units / Path(path).name).write_text(text)
        out = tmp_path / profile / "out"
        out.mkdir()
        done = subprocess.run([QUADLET, "-user", "-no-kmsg-log", str(out)], capture_output=True, text=True,
                              env={**os.environ, "QUADLET_UNIT_DIRS": str(units)}, timeout=60)
        assert done.returncode == 0, done.stderr
        generated = {p.name for p in out.glob("*.service")}
        assert "llmstack-router.service" in generated and "llmstack-vllm-fast.service" in generated
        service = (out / "llmstack-vllm-fast.service").read_text()
        assert "--device nvidia.com/gpu=0" in service and "--sdnotify=healthy" in service
        assert "--privileged" not in service and "--network host" not in service


# ------------------------------------------------------- the sync sidecar

@pytest.fixture
def mock_models():
    servers = {}
    for alias in ("general", "coding"):
        server = llmstack_mock_vllm.serve(alias, 0, host="127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers[alias] = server
    yield servers
    for server in servers.values():
        server.shutdown()


def run_sync(tmp_path, stack, policy):
    image = tmp_path / "image"
    render.write_image_context(image)
    (tmp_path / "stack.yaml").write_text(rc.dump_yaml(stack))
    (tmp_path / "policy.yaml").write_text(rc.dump_yaml(policy))
    (tmp_path / "out").mkdir(exist_ok=True)
    env = {**os.environ, "LLMSTACK_STACK": str(tmp_path / "stack.yaml"), "LLMSTACK_POLICY": str(tmp_path / "policy.yaml"),
           "LLMSTACK_OUT": str(tmp_path / "out/config.yaml")}
    done = subprocess.run([sys.executable, str(image / "llmstack/image/llmstack-sync"), "--once"], env=env,
                          capture_output=True, text=True, timeout=60)
    status = json.loads((tmp_path / "out/status.json").read_text())
    return done, status


def test_sync_writes_only_healthy_models_and_honours_drain(tmp_path, mock_models):
    stack = {"models": [{"alias": alias, "roles": [alias], "endpoint": f"127.0.0.1:{server.server_port}",
                         "max_model_len": 8192} for alias, server in mock_models.items()]
             + [{"alias": "math", "roles": ["math"], "endpoint": "127.0.0.1:59", "max_model_len": 4096}]}
    done, status = run_sync(tmp_path, stack, catalog.DEFAULT_POLICY)
    assert done.returncode == 0, done.stdout + done.stderr
    assert status["ready"] == ["coding", "general"] and status["problem"] is None
    config = yaml.safe_load((tmp_path / "out/config.yaml").read_text())
    assert [m["name"] for m in config["providers"]["models"]] == ["general", "coding"]
    assert decisions(config)["math"] == ["general"]   # math is down: reasoning has no model, general takes it

    (tmp_path / "out/drain").write_text("coding\n")
    done, status = run_sync(tmp_path, stack, catalog.DEFAULT_POLICY)
    assert status["ready"] == ["general"] and status["draining"] == ["coding"]
    config = yaml.safe_load((tmp_path / "out/config.yaml").read_text())
    assert [m["name"] for m in config["providers"]["models"]] == ["general"]


def test_sync_keeps_the_last_good_configuration_when_the_policy_is_broken(tmp_path, mock_models):
    stack = {"models": [{"alias": "general", "roles": ["general"],
                         "endpoint": f"127.0.0.1:{mock_models['general'].server_port}", "max_model_len": 8192}]}
    run_sync(tmp_path, stack, catalog.DEFAULT_POLICY)
    good = (tmp_path / "out/config.yaml").read_text()
    done, status = run_sync(tmp_path, stack, {"routes": [{"name": "x", "role": "nobody"}]})
    assert done.returncode == 1 and "role must be one of" in status["problem"]
    assert (tmp_path / "out/config.yaml").read_text() == good


# ------------------------------------------------------------- the kit

def test_companion_images_are_pulled_by_digest_tagged_exported_and_split(tmp_path):
    class TaggingBackend(FakeBackend):
        def tag(self, source, target):
            self.calls.append(("tag", source, target))

    from layersmith import config
    settings = config.reset_for_tests(data_dir=tmp_path, image_dir=tmp_path / "images", build_dir=tmp_path / "b",
                                      upload_dir=tmp_path / "u", log_dir=tmp_path / "l", tmp_dir=tmp_path / "t",
                                      database_url=f"sqlite:///{tmp_path}/x.db")
    backend = TaggingBackend()
    images = kit.StackImages(backend, settings=settings)
    images.prepare(["router", "envoy"])
    images.wait(30)
    rows = {r["id"]: r for r in images.status(["router", "envoy", "open-webui"])}
    assert rows["router"]["state"] == "ready" and rows["open-webui"]["state"] == "none"
    pinned = f"{catalog.IMAGES['router']['image']}@{catalog.IMAGES['router']['digest']}"
    assert ("resolve_base", pinned, "amd64") in backend.calls
    assert ("tag", pinned, "ghcr.io/vllm-project/semantic-router/vllm-sr:v0.4.0") in backend.calls
    record = images.record("router")
    files = kit.image_files(record, "/api/builds/x/stack")
    names = [f["name"] for f in files]
    assert names[0] == "vllm-sr-v0.4.0.tar.part-000" and "assemble-vllm-sr-v0.4.0.sh" in names
    assemble = next(f for f in files if f["name"] == "assemble-vllm-sr-v0.4.0.sh")["_text"]
    assert "ghcr.io/vllm-project/semantic-router/vllm-sr:v0.4.0" in assemble
    # A second prepare reuses the export.
    backend.calls.clear()
    images.prepare(["router"])
    assert backend.calls == []


def test_files_tar_is_deterministic_and_rooted(tmp_path):
    _, files = tree()
    first, second = kit.files_tar(files, "llmstack"), kit.files_tar(files, "llmstack")
    assert first == second
    with tarfile.open(fileobj=io.BytesIO(first)) as archive:
        names = archive.getnames()
        assert "llmstack/bin/llmstack" in names and "llmstack/compose.yaml" in names
        assert archive.getmember("llmstack/bin/llmstack").mode == 0o755
        assert all(n.startswith("llmstack") for n in names)


def test_setup_writes_router_model_metadata_the_router_accepts(tmp_path):
    """setup.sh's Hugging Face metadata lines: commit, sha256 etag, timestamp, as router v0.4 reads them."""
    script = kit.setup_script(stack_name="llmstack", runtime="podman", vllm=None, images=[], models=[],
                              router_models=[], metadata=[f"Vela-1.0-Encoder-307M-Domain|{'f' * 40}|config.json|"
                                                          + "a" * 64], webui_port=3000)
    block = script.split("# The router (v0.4)")[1].split("# -----")[0]
    models = tmp_path / "models"
    done = subprocess.run(["bash", "-c", "set -u\nmodels_dir=$1\nMETADATA=('Vela-1.0-Encoder-307M-Domain|"
                           + "f" * 40 + "|config.json|" + "a" * 64 + "')\n" + block, "_", str(models)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    meta = (models / "router/Vela-1.0-Encoder-307M-Domain/.cache/huggingface/download/config.json.metadata")
    commit, etag, stamp = meta.read_text().split()
    assert commit == "f" * 40 and etag == "a" * 64 and float(stamp) > 0


# --------------------------------------------------------------- the API

def test_api_catalog_resolve_and_build_kit(client, monkeypatch):
    monkeypatch.setenv("LAYERSMITH_GPU_MIN_FREE_GB", "0")  # the real vLLM image needs ~50 GB free
    catalog_view = client.get("/api/llm-stack/catalog").json()
    assert set(catalog_view["profiles"]) == {"lightweight", "h200"}
    assert catalog_view["images"]["router"]["version"] == "v0.4.0"
    request = catalog_view["defaults"]["lightweight"]

    answer = client.post("/api/llm-stack/resolve", json={"stack": request}).json()
    assert answer["ok"] and "vllm-sr/auto" in answer["router_config"]
    over = copy.deepcopy(request)
    over["models"][2]["autostart"] = True
    answer = client.post("/api/llm-stack/resolve", json={"stack": over}).json()
    assert answer["ok"] is False and "run out of GPU memory" in answer["errors"][0]
    assert client.post("/api/llm-stack/resolve", json={"stack": {"profile": "nope"}}).json()["ok"] is False

    created = client.post("/api/projects", json={
        "name": "llmstack", "template": "Custom",
        "spec": {"aiml": {"template": "vllm", "version": "v0.32.0", "mode": "custom", "stack": request}}}).json()
    started = client.post(f"/api/projects/{created['id']}/builds", json={}).json()
    client.state["stack_images"].prepare = lambda ids: None      # no pulls in this test
    client.state["model_service"].request = lambda repo, revision="main", catalog_key=None: "queued"
    run_pending_build(client, started["id"])
    build = client.get(f"/api/builds/{started['id']}").json()
    assert build["status"] == "ready", build.get("error") or build.get("log", "")[-2000:]
    assert build["manifest"]["aiml"]["llm_stack"]["models"][0]["alias"] == "fast"

    view = client.get(f"/api/builds/{started['id']}/stack").json()
    assert view["ready"] is False                                 # images and models still missing
    assert {m["kind"] for m in view["models"]} == {"llm", "router"}
    assert {i["id"] for i in view["images"]} == {"router", "envoy", "open-webui", "prometheus", "grafana"}
    names = [f["name"] for f in view["files"]]
    assert "setup.sh" in names and "llmstack-files.tar" in names
    assert "join-all.sh" in names and "load-images.sh" in names
    assert view["largest_bytes"] < 1_000_000_000                 # every file fits a 1 GB upload limit
    join = client.get(f"/api/builds/{started['id']}/stack/join-all.sh")
    assert join.status_code == 200 and "setup.sh\" --join-only" in join.text
    tar = client.get(f"/api/builds/{started['id']}/stack/llmstack-files.tar")
    assert tar.status_code == 200 and tarfile.open(fileobj=io.BytesIO(tar.content)).getmember("llmstack/compose.yaml")
    setup = client.get(f"/api/builds/{started['id']}/stack/setup.sh")
    assert setup.status_code == 200 and setup.text.startswith("#!/usr/bin/env bash")
    members = tarfile.open(fileobj=io.BytesIO(tar.content)).getnames()
    assert "llmstack/network-security/airgap-policy.yml" in members
    policy = client.get(f"/api/builds/{started['id']}/network-policy").json()
    assert policy["profile"] == "AIRGAP-STRICT" and any("admin_networks" in e for e in policy["errors"])
    assert "# TODO admin_networks" in policy["policy_yaml"] and policy["ingress"][0]["id"] == "I-WEBUI"
    bundle = client.get(f"/api/builds/{started['id']}/network-policy/network-security.tar")
    assert bundle.status_code == 200
    assert "network-security/airgap-apply.yml" in tarfile.open(fileobj=io.BytesIO(bundle.content)).getnames()
    assert client.get("/api/builds/nope/network-policy").status_code == 404
    assert client.get(f"/api/builds/{started['id']}/stack/download-all.sh").status_code == 409
    assert client.get(f"/api/builds/{started['id']}/stack/../../etc/passwd").status_code == 404

    bundle = client.post(f"/api/builds/{started['id']}/airgap", json={}).json()
    with tarfile.open(Path(client.state["settings"].image_dir) / bundle["filename"]) as archive:
        names = archive.getnames()
    assert any(n.endswith("/llm-stack/compose.yaml") for n in names)
    assert any(n.endswith("/llm-stack/quadlet/llmstack-router.container") for n in names)


# ------------------------------------------------- one compose file per container

def test_one_compose_file_per_container_that_works_on_its_own():
    recipe = recipes.resolve(recipes.default_request("h200"), strict=False)
    tree = render.files(recipe, "localhost/x-vllm:1.0.0", None)
    whole = yaml.safe_load(tree["compose.yaml"][0])
    per = {path.split("/")[1][:-5]: yaml.safe_load(text) for path, (text, _) in tree.items()
           if path.startswith("compose/")}
    assert set(per) == set(whole["services"])                    # one file for every container
    for svc, doc in per.items():
        assert list(doc["services"]) == [svc]
        # A project of its own (compose tools stop the rest of a project), sharing networks and volumes by name.
        assert doc["name"] == f"{recipe['name']}-{svc}"
        assert all(net["name"] == f"{recipe['name']}_{key}" for key, net in doc["networks"].items())
        assert all(vol["name"] == f"{recipe['name']}_{key}" for key, vol in doc.get("volumes", {}).items())
        spec = doc["services"][svc]
        assert spec["restart"] == "always" and "depends_on" not in spec and "profiles" not in spec
        assert not any(v.startswith("./") for v in spec.get("volumes", []) + spec.get("env_file", []))
    gpu = per["vllm-general"]["services"]["vllm-general"]
    assert gpu["devices"] == ["nvidia.com/gpu=0"] and "deploy" not in gpu and "label=disable" in gpu["security_opt"]
    prom = per["prometheus"]["services"]["prometheus"]["volumes"]
    assert "../config/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro,z" in prom
    assert "prometheus-data:/prometheus" in prom                 # a named volume is not relabelled
    assert "Restart=always" in tree[f"quadlet/{recipe['name']}-prometheus.container"][0]


def test_docker_stack_keeps_docker_gpu_reservations_in_its_compose_files():
    request = recipes.default_request("h200")
    request["runtime"] = "docker"
    recipe = recipes.resolve(request, strict=False)
    spec = render.service_compose(recipe, "localhost/x-vllm:1.0.0")["vllm-general"]["services"]["vllm-general"]
    assert spec["deploy"]["resources"]["reservations"]["devices"][0]["driver"] == "nvidia"
    assert not any(v.endswith(",z") for v in spec["volumes"])


def test_join_and_load_scripts_run_one_step_of_setup():
    scripts = kit.helper_scripts()
    assert set(scripts) == {"join-all.sh", "load-images.sh"}
    for name, flag in (("join-all.sh", "--join-only"), ("load-images.sh", "--load-only")):
        assert subprocess.run(["bash", "-n"], input=scripts[name], text=True).returncode == 0
        assert f'setup.sh" {flag} "$@"' in scripts[name]
    setup = kit.setup_script(stack_name="s", runtime="podman", vllm=None, images=[], models=[],
                             router_models=[], metadata=[], webui_port=3000)
    assert subprocess.run(["bash", "-n"], input=setup, text=True).returncode == 0
    assert "--join-only) mode=\"join\"" in setup and "--load-only) mode=\"load\"" in setup


def test_install_guide_says_it_is_everything_and_where_each_setting_is():
    guide = kit.install_guide(stack_name="s", runtime="podman", webui_port=3000, models=["general"],
                              total_gb=78.2, components=["prometheus"], largest_gb=0.9)
    assert "everything the air-gapped environment needs" in guide and "under 1 GB" in guide
    assert "bash join-all.sh" in guide and "load-images.sh" in guide
    assert "| `prometheus` |" in guide and "config/prometheus/prometheus.yml" in guide
    assert "| `vllm-general` |" in guide and "llmstack restart" in guide
    assert "| `grafana` |" not in guide                          # only the components this stack has


def test_llmstack_has_restart_for_any_service():
    text = (render.STACK_ASSETS / "llmstack").read_text()
    assert subprocess.run(["bash", "-n"], input=text, text=True).returncode == 0
    assert "  restart) cmd_restart" in text and "ln -sfn ../.env compose/.env" in text


# ------------------------------------------------------------------ the MaaS test (docs/ai-poc-maas.md)

MAAS_POC = Path(render.__file__).with_name("assets") / "maas-poc"


def _maas_documents():
    for path in sorted((MAAS_POC / "manifests").rglob("*.yaml")):
        yield from (doc for doc in yaml.safe_load_all(path.read_text()) if doc)


def test_maas_poc_is_in_the_kit_and_runnable():
    recipe = render.with_folders(recipes.resolve(recipes.default_request("lightweight")), {})
    files = render.files(recipe, "localhost/llmstack-vllm:1.0.0", "sha256:" + "b" * 64, readme="# r")
    assert files["maas-poc/test.sh"][1] == 0o755 and files["maas-poc/manifests/poc/40-maas-subscriptions.yaml"][1] == 0o644
    for name in ("install-deps.sh", "install-maas.sh", "keys.sh", "test.sh", "cleanup.sh"):
        subprocess.run(["bash", "-n", str(MAAS_POC / name)], check=True)


def test_maas_poc_subscriptions_give_what_the_guide_says():
    documents = list(_maas_documents())
    subscriptions = {d["metadata"]["name"]: d for d in documents if d["kind"] == "MaaSSubscription"}
    models = {name: [m["name"] for m in sub["spec"]["modelRefs"]] for name, sub in subscriptions.items()}
    assert models == {"basis": ["model-a"], "utvidet": ["model-a", "model-b"]}
    # One user holds both: the subscription chosen when a key is issued is what limits it.
    owners = {tuple(g["name"] for g in sub["spec"]["owner"]["groups"]) for sub in subscriptions.values()}
    assert len(owners) == 1
    for sub in subscriptions.values():
        assert all(m["tokenRateLimits"] for m in sub["spec"]["modelRefs"])
    refs = {d["metadata"]["name"] for d in documents if d["kind"] == "MaaSModelRef"}
    policy = next(d for d in documents if d["kind"] == "MaaSAuthPolicy")
    assert refs == {"model-a", "model-b"} == {m["name"] for m in policy["spec"]["modelRefs"]}


def test_maas_poc_pins_every_version_and_holds_no_secret():
    versions = (MAAS_POC / "versions.env").read_text()
    maas = re.search(r"(?m)^MAAS_VERSION=(.+)$", versions).group(1)
    assert maas.startswith("v") and "latest" not in versions
    assert re.search(r"(?m)^SIM_IMAGE=(.+)$", versions).group(1) in (MAAS_POC / "manifests/poc/10-models.yaml").read_text()
    params = next(d for d in _maas_documents() if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "maas-parameters")
    assert params["data"]["maas-api-image"].endswith(f":{maas}")
    assert params["data"]["monitoring-namespace"] == ""       # without the key the controller exits and logs nothing
    assert f"newTag: {maas}" in (MAAS_POC / "manifests/controller/kustomization.yaml").read_text()
    for path in MAAS_POC.rglob("*"):
        if path.is_file():
            assert not re.search(r"sk-oai-[A-Za-z0-9]{8}|BEGIN [A-Z ]*PRIVATE KEY|192\.168\.\d", path.read_text()), path


def test_maas_poc_only_lets_the_gateway_reach_the_models():
    policy = next(d for d in _maas_documents() if d["kind"] == "NetworkPolicy"
                  and d["metadata"]["name"] == "only-the-gateway-reaches-the-models")
    assert policy["spec"]["podSelector"]["matchLabels"] == {"kserve.io/component": "workload"}
    sources = policy["spec"]["ingress"][0]["from"]
    assert len(sources) == 2
    assert sources[0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "maas-gateway"
    assert sources[0]["podSelector"]["matchLabels"] == {"gateway.networking.k8s.io/gateway-name": "maas-default-gateway"}
    assert sources[1] == {"podSelector": {"matchLabels": {"app.kubernetes.io/component": "llminferenceservice-router-scheduler"}}}


def test_maas_poc_gateway_takes_routes_only_from_the_models_and_maas_api():
    gateway = next(d for d in _maas_documents() if d["kind"] == "Gateway")
    allowed = gateway["spec"]["listeners"][0]["allowedRoutes"]["namespaces"]
    assert allowed["from"] == "Selector"
    assert allowed["selector"]["matchExpressions"][0]["values"] == ["llm", "odh-ai-gateway-infra"]


def test_maas_poc_scripts_keep_private_files_out_of_tmp():
    for name in ("keys.sh", "test.sh", "install-maas.sh", "cleanup.sh"):
        assert "/tmp/" not in (MAAS_POC / name).read_text(), name
    # Routes go before the rules that protect them, and the test always restores the NetworkPolicy.
    cleanup = (MAAS_POC / "cleanup.sh").read_text()
    assert cleanup.index("10-models.yaml") < cleanup.index("30-maas-auth-policy.yaml")
    trap = next(line for line in (MAAS_POC / "test.sh").read_text().splitlines() if line.startswith("trap "))
    assert "50-only-the-gateway-reaches-the-models.yaml" in trap
