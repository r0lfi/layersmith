"""Open WebUI v0.12.5 in the LLM Inference Stack, with its generated settings (opt-in, like test_llm_stack_live).

The router here has a keyword-only policy, so it loads no classifiers: on a small test host the router's
CPU classifiers and Open WebUI do not fit in memory together (a GPU server has far more). Classifier
routing itself is tested in test_llm_stack_live.py.
"""

import json

import pytest

from layersmith.llmstack import render
from tests.test_llm_stack_live import IMAGES, podman, pytestmark, start_stack  # noqa: F401 - skip marker

ADMIN = ("admin@llmstack.local", "Test-adm1n-passw0rd")
POLICY = {"routes": [{"name": "coding", "role": "coding", "priority": 400, "keywords": ["python", "bash"],
                      "fallback_roles": ["general"]}]}


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    yield from start_stack(tmp_path_factory, policy=POLICY, models=["general", "coding"])


def test_open_webui_offers_auto_and_every_model_and_chats_through_the_router(stack):
    volume = f"lst-{stack.id}-webui-data"   # a named volume, as compose.yaml and the Quadlet unit use
    stack.run("open-webui", IMAGES["open-webui"], mounts=[(volume, "/app/backend/data", "rw")],
              env={**render.webui_env(stack.recipe), "WEBUI_SECRET_KEY": "test-secret",
                   # What setup.sh writes into secrets/webui.env: the admin exists before anyone can sign up.
                   "WEBUI_ADMIN_EMAIL": ADMIN[0], "WEBUI_ADMIN_PASSWORD": ADMIN[1]})
    try:
        stack.wait("Open WebUI healthy", lambda: stack.exec("open-webui", "curl", "-fsS",
                                                            "http://127.0.0.1:8080/health").returncode == 0,
                   timeout=900, interval=5)
        done = stack.exec("open-webui", "curl", "-fsS", "http://envoy:8899/v1/models")
        assert done.returncode == 0 and "vllm-sr/auto" in done.stdout, done.stderr

        # Sign-ups are off: nobody reaching the port first can make themselves admin.
        signup = stack.http("open-webui", "http://127.0.0.1:8080/api/v1/auths/signup",
                            {"name": "Intruder", "email": "x@example.com", "password": "Test-passw0rd!"})
        assert signup[0] != 200, signup
        signin = stack.http("open-webui", "http://127.0.0.1:8080/api/v1/auths/signin",
                            {"email": ADMIN[0], "password": ADMIN[1]})
        assert signin[0] == 200 and signin[1]["role"] == "admin", signin
        token = signin[1]["token"]

        def api(path, payload=None):
            code = ("import json,urllib.request\n"
                    f"data = {json.dumps(json.dumps(payload)) if payload else 'None'}\n"
                    f"r = urllib.request.Request('http://127.0.0.1:8080{path}', data=data.encode() if data else None,"
                    f" headers={{'Authorization': 'Bearer {token}', 'Content-Type': 'application/json'}})\n"
                    "print(urllib.request.urlopen(r, timeout=120).read().decode())")
            done = stack.py("open-webui", code, timeout=180)
            assert done.returncode == 0, done.stderr
            return json.loads(done.stdout)

        models = [m["id"] for m in api("/api/models")["data"]]
        assert {"vllm-sr/auto", "general", "coding"} <= set(models), models
        config = api("/api/v1/configs/models")
        assert "vllm-sr/auto" in json.dumps(config), config               # DEFAULT_MODELS took effect

        answer = api("/api/chat/completions", {"model": "vllm-sr/auto", "stream": False,
                                               "messages": [{"role": "user", "content": "Write a python loop"}]})
        assert answer["choices"][0]["message"]["content"] == "answer from coding", answer
        answer = api("/api/chat/completions", {"model": "general", "stream": False,
                                               "messages": [{"role": "user", "content": "Hello"}]})
        assert answer["choices"][0]["message"]["content"] == "answer from general", answer
    finally:
        podman("rm", "-f", "-t", "2", stack.name("open-webui"), check=False)
        podman("volume", "rm", "-f", volume, check=False)
