"""The LLM Inference Stack running for real, on CPU, with mock model servers.

Opt-in, because it needs Podman, the stack's images and the router's Vela models (about 2.5 GB):

    LAYERSMITH_STACK_LIVE=1 \
    LAYERSMITH_STACK_ROUTER_MODELS=/path/with/Vela-1.0-Encoder-307M-Domain/and/-Embedding \
    .venv/bin/pytest tests/test_llm_stack_live.py -v -s

The images must already be loaded under the tags the stack uses (vllm-sr:v0.4.0, envoy:v1.35.3,
open-webui:v0.12.5). CONTAINERS_STORAGE_CONF may point Podman at another image store.

What runs is the generated configuration, unchanged: vLLM Semantic Router v0.4.0 with the router
configuration llmstack-sync writes, Envoy with the generated envoy.yaml, llmstack-sync itself and Open
WebUI with the generated settings. Only the vLLM servers are replaced by tests/llmstack_mock_vllm.py,
which answers "answer from <alias>". Everything is on an --internal network: nothing can reach the
internet, so the test also proves the stack starts and routes offline.

Open WebUI is tested in test_llm_stack_live_webui.py, against a router without classifiers: on a small
test host the router's CPU classifiers and Open WebUI do not fit in memory together.

Not tested here: real models on a GPU (that is `llmstack test` on the GPU server).
"""

import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from layersmith.llmstack import catalog, kit, recipes, render

pytestmark = pytest.mark.skipif(os.environ.get("LAYERSMITH_STACK_LIVE") != "1" or not shutil.which("podman"),
                                reason="set LAYERSMITH_STACK_LIVE=1 (needs podman, the images and the router models)")
ROUTER_MODELS = os.environ.get("LAYERSMITH_STACK_ROUTER_MODELS", "")
IMAGES = {key: render.image_ref_of(entry) for key, entry in catalog.IMAGES.items()}
MOCK = Path(__file__).with_name("llmstack_mock_vllm.py")
TOKEN = uuid.uuid4().hex
# In the stack's own image the programs are on PATH through /usr/local/bin; here they are mounted.
SYNC_PATH = "/opt/layersmith/llmstack:/opt/vllm-sr-venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def podman(*args, check=True, timeout=300) -> subprocess.CompletedProcess:
    done = subprocess.run(["podman", *args], capture_output=True, text=True, timeout=timeout)
    if check and done.returncode != 0:
        raise AssertionError(f"podman {' '.join(args[:3])}: {done.stderr or done.stdout}")
    return done


class Stack:
    def __init__(self, root: Path):
        self.id = uuid.uuid4().hex[:6]
        self.root = root
        self.net = f"llmstack-test-{self.id}"
        self.containers: list[str] = []

    def name(self, service: str) -> str:
        return f"lst-{self.id}-{service}"

    def run(self, service: str, image: str, *args, alias: str | None = None, mounts=(), env=None, entrypoint=None,
            extra=()):
        argv = ["run", "-d", "--name", self.name(service), "--network", self.net, "--network-alias", alias or service,
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--security-opt", "label=disable",
                "--pull", "never", *extra]
        for source, target, mode in mounts:
            argv += ["-v", f"{source}:{target}:{mode}"]
        for key, value in (env or {}).items():
            argv += ["-e", f"{key}={value}"]
        if entrypoint:
            argv += ["--entrypoint", entrypoint]
        podman(*argv, image, *args)
        self.containers.append(self.name(service))

    def exec(self, service: str, *argv, timeout=120) -> subprocess.CompletedProcess:
        return podman("exec", self.name(service), *argv, check=False, timeout=timeout)

    def py(self, service: str, code: str, timeout=120) -> subprocess.CompletedProcess:
        return self.exec(service, "python3", "-c", code, timeout=timeout)

    def http(self, service: str, url: str, payload=None, timeout=120) -> tuple[int, dict | str]:
        code = ("import json,sys,urllib.request,urllib.error\n"
                f"data = {json.dumps(json.dumps(payload)) if payload is not None else 'None'}\n"
                f"req = urllib.request.Request({url!r}, data=data.encode() if data else None,"
                " headers={'Content-Type': 'application/json', 'Authorization': 'Bearer " + TOKEN + "'})\n"
                "try:\n    r = urllib.request.urlopen(req, timeout=100); print(r.status); print(r.read().decode())\n"
                "except urllib.error.HTTPError as e:\n    print(e.code); print(e.read().decode())\n")
        done = self.py(service, code, timeout=timeout)
        lines = done.stdout.split("\n", 1)
        if not lines[0].strip().isdigit():
            return 0, done.stdout + done.stderr
        body = lines[1] if len(lines) > 1 else ""
        try:
            return int(lines[0]), json.loads(body)
        except ValueError:
            return int(lines[0]), body

    def wait(self, what: str, predicate, timeout=300, interval=3):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = predicate()
                if last:
                    return last
            except Exception as exc:  # keep waiting; report the last state on timeout
                last = exc
            time.sleep(interval)
        logs = "\n".join(f"--- {c}\n" + podman("logs", "--tail", "40", c, check=False).stdout[-3000:]
                         + podman("logs", "--tail", "40", c, check=False).stderr[-3000:] for c in self.containers)
        raise AssertionError(f"timed out waiting for {what} (last: {last})\n{logs}")

    def listed(self) -> set:
        code, body = self.http("sync", "http://envoy:8899/v1/models")
        return {m["id"] for m in body["data"]} if code == 200 and isinstance(body, dict) else set()

    def status(self) -> dict:
        return json.loads((self.root / "stack/config/router/status.json").read_text())

    def preview(self, prompt: str) -> dict:
        done = self.exec("sync", "python3", "/opt/layersmith/llmstack/llmstack-route", "preview", prompt, "--json")
        return json.loads(done.stdout)

    def teardown(self):
        for container in reversed(self.containers):
            podman("rm", "-f", "-t", "2", container, check=False)
        podman("network", "rm", "-f", self.net, check=False)


def prepare_router_models(target: Path) -> None:
    """Hard links of the downloaded Vela models plus the metadata setup.sh writes (its own shell code)."""
    script = kit.setup_script(stack_name="x", runtime="podman", vllm=None, images=[], models=[], router_models=[],
                              metadata=[], webui_port=3000)
    block = script.split("# The router (v0.4)")[1].split("# -----")[0]
    lines = []
    for entry in catalog.ROUTER_MODELS.values():
        source = Path(ROUTER_MODELS) / entry["folder"]
        assert (source / "config.json").is_file(), f"{source} is not a downloaded router model"
        dest = target / "router" / entry["folder"]
        dest.mkdir(parents=True)
        for file in source.iterdir():
            if file.is_file():
                os.link(file, dest / file.name)
                digest = hashlib.sha256(file.read_bytes()).hexdigest()
                lines.append(f"{entry['folder']}|{entry['revision']}|{file.name}|{digest}")
    array = "\n".join(f"  '{line}'" for line in lines)
    done = subprocess.run(["bash", "-c", f"set -u\nmodels_dir=$1\nMETADATA=(\n{array}\n)\n{block}", "_", str(target)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def start_stack(tmp_path_factory, policy=None, models=None):
    assert ROUTER_MODELS, "set LAYERSMITH_STACK_ROUTER_MODELS"
    for ref in (IMAGES["router"], IMAGES["envoy"], IMAGES["open-webui"]):
        assert podman("image", "exists", ref, check=False).returncode == 0, f"{ref} is not loaded"
    root = tmp_path_factory.mktemp("llmstack")
    request = recipes.default_request("h200")
    if policy is not None:
        request["policy"] = policy
    if models is not None:
        request["models"] = [m for m in request["models"] if m["alias"] in models]
    recipe = render.with_folders(recipes.resolve(request), {})
    files = render.files(recipe, "localhost/llmstack-vllm:test", None, readme="")
    render.write_tree(root / "stack", files)
    render.write_image_context(root / "image")
    prepare_router_models(root / "models")
    s = Stack(root)
    podman("network", "create", "--internal", s.net)
    try:
        stack_dir = root / "stack"
        for model in recipe["models"]:
            s.run(model["service"], IMAGES["router"], "/mock.py", "--name", model["alias"], "--port", "8000",
                  mounts=[(MOCK, "/mock.py", "ro")], entrypoint="python3")
        s.run("sync", IMAGES["router"], "/opt/layersmith/llmstack/llmstack-sync",
              mounts=[(root / "image/llmstack/image", "/opt/layersmith/llmstack", "ro"),
                      (stack_dir / "stack.yaml", "/stack/stack.yaml", "ro"),
                      (stack_dir / "routing-policy.yaml", "/stack/routing-policy.yaml", "ro"),
                      (stack_dir / "tests", "/stack/tests", "ro"), (stack_dir / "config/router", "/out", "rw")],
              env={"LLMSTACK_STACK": "/stack/stack.yaml", "LLMSTACK_POLICY": "/stack/routing-policy.yaml",
                   "LLMSTACK_OUT": "/out/config.yaml", "LLMSTACK_INTERVAL": "2", "LLMSTACK_SETTLE": "4",
                   "VSR_MGMT_TOKEN": TOKEN, "PATH": SYNC_PATH}, entrypoint="python3")
        s.recipe = recipe
        aliases = sorted(m["alias"] for m in recipe["models"])
        s.wait("every model ready in llmstack-sync", lambda: s.status()["ready"] == aliases, timeout=120)
        # The router starts on the full configuration: on a small test host every reload (the router
        # re-initialises its classifiers on CPU) costs minutes and memory. A GPU server has room for both.
        s.run("router", IMAGES["router"], "/app/config/config.yaml",
              mounts=[(stack_dir / "config/router", "/app/config", "ro"), (root / "models/router", "/app/models", "ro")],
              env={"HF_HUB_OFFLINE": "1", "VSR_MGMT_TOKEN": TOKEN}, extra=["--ulimit", "nofile=65536:65536"])
        # Exactly as compose.yaml and the Quadlet unit run it.
        s.run("envoy", IMAGES["envoy"], "-c", "/etc/envoy/envoy.yaml", "--log-level", "info",
              mounts=[(stack_dir / "config/envoy/envoy.yaml", "/etc/envoy/envoy.yaml", "ro")],
              entrypoint="/usr/local/bin/envoy", extra=["--user", "101:101"])
        s.wait("router ready", lambda: s.http("sync", "http://router:8080/ready")[0] == 200, timeout=600, interval=5)
        s.wait("router serving every model", lambda: set(aliases) <= s.listed(), timeout=600, interval=5)
        yield s
    finally:
        s.teardown()


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    yield from start_stack(tmp_path_factory)


def chat(stack: Stack, model: str, prompt: str, stream=False):
    return stack.http("sync", "http://envoy:8899/v1/chat/completions",
                      {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 16,
                       "stream": stream})


def test_router_lists_the_auto_model_and_every_ready_model(stack):
    code, body = stack.wait("/v1/models through Envoy", lambda: (lambda r: r if r[0] == 200 else None)(
        stack.http("sync", "http://envoy:8899/v1/models")), timeout=120)
    ids = {m["id"] for m in body["data"]}
    assert "vllm-sr/auto" in ids and {"general", "coding", "reasoning", "math", "fast"} <= ids, ids


def test_auto_routes_each_kind_of_question_to_its_model(stack):
    results = []
    for case in catalog.ROUTING_SUITE:
        preview = stack.preview(case["prompt"])
        results.append((case, preview))
        print(f"[{case['lang']}] expect {case['expect']:<9} got {preview['decision']!s:<10} -> "
              f"{preview['model']!s:<10} signals={preview['signals']} {case['prompt'][:50]}")
    wrong = [(c["prompt"], c["expect"], p["decision"], p["signals"], p["errors"]) for c, p in results
             if p["decision"] != c["expect"]]
    assert not wrong, json.dumps(wrong, ensure_ascii=False, indent=1)


def test_a_real_request_through_envoy_reaches_the_chosen_model(stack):
    code, body = chat(stack, "vllm-sr/auto", "Write a Python function that reverses a list.")
    assert code == 200, body
    assert body["choices"][0]["message"]["content"] == "answer from coding"
    code, body = chat(stack, "vllm-sr/auto", "Løs likningen 3x + 4 = 19.")
    assert code == 200 and body["choices"][0]["message"]["content"] == "answer from math", body
    code, body = chat(stack, "math", "anything")          # a model chosen directly
    assert code == 200 and body["choices"][0]["message"]["content"] == "answer from math"


def test_streaming_answers_pass_through(stack):
    code, body = chat(stack, "vllm-sr/auto", "Hei, hvordan går det?", stream=True)
    assert code == 200 and isinstance(body, str), body
    assert "data:" in body and "fast" in body and "[DONE]" in body


def test_model_test_program_passes_through_the_router(stack):
    done = stack.exec("sync", "python3", "/opt/layersmith/llmstack/llmstack-modeltest", "--base", "http://envoy:8899",
                      "--model", "vllm-sr/auto", "--json")
    result = json.loads(done.stdout)
    assert result["status"] == "PASS", result
    chat_check = result["checks"][1]
    assert chat_check["served_by"] in {"general", "fast"}, result     # a real model answered, not fast_response


def test_the_llmstack_command_drives_the_running_stack(stack):
    """bin/llmstack against these containers: status, route, test-routing, health."""
    stack_dir = stack.root / "stack"
    (stack_dir / ".env").write_text((stack_dir / ".env.example").read_text().replace(
        "LLMSTACK_NAME=llmstack", f"LLMSTACK_NAME=lst-{stack.id}"))
    run = lambda *args: subprocess.run(["bash", str(stack_dir / "bin/llmstack"), *args], capture_output=True,
                                       text=True, timeout=300, env={**os.environ})
    status = run("status")
    assert status.returncode == 0, status.stderr
    assert "Router routes to: coding, fast, general, math, reasoning" in status.stdout, status.stdout
    assert "coding     -> coding > general > reasoning" in status.stdout
    route = run("route", "Lag en Ansible-playbook som installerer nginx")
    assert route.returncode == 0 and "model    : coding" in route.stdout, route.stdout + route.stderr
    suite = run("test-routing")
    assert suite.returncode == 0 and f"{len(catalog.ROUTING_SUITE)}/{len(catalog.ROUTING_SUITE)} routed" in suite.stdout, suite.stdout
    health = run("health")
    assert "OK    router ready" in health.stdout and "OK    Envoy lists models" in health.stdout, health.stdout
    for alias in ("general", "coding", "reasoning", "math", "fast"):
        assert f"OK    {alias} (vllm-{alias}:8000/health)" in health.stdout, health.stdout


# The tests below change which models are ready, so the router reloads (slow on a small CPU host).

def test_a_model_is_drained_then_stopped_and_never_routed_to(stack):
    """What `llmstack model stop` does: drain list first, then stop the container."""
    prompt = "Write a Python function that sorts a dict by value."
    drain = stack.root / "stack/config/router/drain"
    drain.write_text("coding\n")
    try:
        stack.wait("router dropped coding", lambda: "coding" not in stack.listed(), timeout=600, interval=5)
        assert stack.preview(prompt)["model"] == "general"
        podman("stop", "-t", "2", stack.name("vllm-coding"))
        code, body = chat(stack, "vllm-sr/auto", prompt)
        assert code == 200 and body["choices"][0]["message"]["content"] == "answer from general", body
        code, body = chat(stack, "coding", "anything")       # chosen directly while stopped
        assert "answer from coding" not in json.dumps(body), body
        drain.unlink()
        time.sleep(8)
        assert "coding" not in stack.status()["ready"]       # stopped: not back by itself
    finally:
        drain.unlink(missing_ok=True)
        podman("start", stack.name("vllm-coding"))
        stack.wait("coding back", lambda: "coding" in stack.listed(), timeout=600, interval=5)
    assert stack.preview(prompt)["model"] == "coding"


def test_with_no_model_ready_the_answer_says_so(stack):
    services = [m["service"] for m in stack.recipe["models"]]
    for service in services:
        podman("stop", "-t", "1", stack.name(service))
    try:
        stack.wait("nothing ready", lambda: stack.status()["ready"] == [], timeout=60)
        stack.wait("fast_response answer", lambda: "No language model is ready" in json.dumps(
            chat(stack, "vllm-sr/auto", "Hello?")[1]), timeout=600, interval=5)
    finally:
        for service in services:
            podman("start", stack.name(service))
