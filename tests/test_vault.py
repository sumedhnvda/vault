import io
import json
import os
import tempfile
import zipfile

import pytest
from PIL import Image

temp = tempfile.TemporaryDirectory()
os.environ.update(
    VAULT_DATA=temp.name,
    VAULT_SAMPLES="0",
    VAULT_ADMIN_KEY="test-only",
    VAULT_USE_FIRESTORE="0",
    FIREBASE_WEB_CONFIG="",
    GEMINI_API_KEY="",
)
from app import app, db
from importer import ImportProblem, analyze, fetch_notebook, remote_url

headers = {"X-Vault": "1"}


@pytest.fixture
def client():
    import app as server

    app.testing = True
    with app.app_context(), db():
        db().execute("delete from settings where key='guard'")
        db().execute("delete from projects")
        db().execute("delete from handles where uid != 'local-admin'")
        db().execute("delete from users where uid != 'local-admin'")
    server.clear_all_caches()
    c = app.test_client()
    assert (
        c.post("/api/login", headers=headers, json={"key": "test-only"}).status_code
        == 200
    )
    return c


def upload(client, name, content):
    return client.post(
        "/api/import", data={"files": (io.BytesIO(content), name)}, headers=headers
    )


def test_project_lifecycle(client):
    public = app.test_client()
    assert public.post("/api/import", headers=headers).status_code == 401
    assert client.post("/api/import").status_code == 403
    assert (
        public.post("/api/login", headers=headers, json={"key": "invalid"}).status_code
        == 401
    )
    archive = io.BytesIO()
    im = io.BytesIO()
    Image.new("RGB", (32, 32)).save(im, "PNG")
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("demo/main.py", 'import cv2\nraise Exception("Never executed")')
        z.writestr("demo/README.md", "# Demo\n\nAn image classifier sample.")
        z.writestr("demo/model.pt", b"ignore")
        z.writestr("demo/.env", "ignore")
        z.writestr("demo/credentials.json", "ignore")
        z.writestr("demo/cover.png", im.getvalue())
    response = upload(client, "demo.zip", archive.getvalue())
    assert response.status_code == 201
    path = "/api/projects/" + response.json["id"]
    project = client.get(path).json
    assert project["category"] == "Computer Vision" and project["title"] == "Demo"
    assert project["count"] == 3 and project["images"] == 1
    assert public.get("/api/projects").json["projects"] == []
    assert public.get(path).status_code == 404
    assert public.get(path + "/images/0").status_code == 404
    assert client.get(path + "/images/0").content_type == "image/webp"
    assert client.patch(path, headers=headers, json={"cover": "82"}).status_code == 400
    assert (
        client.patch(
            path, headers=headers, json={"published": True, "title": "Public demo"}
        ).status_code
        == 200
    )
    assert public.get(path).json["title"] == "Public demo"
    assert public.get(path + "/images/0").status_code == 200
    assert public.delete(path, headers=headers).status_code == 401
    client.patch(path, headers=headers, json={"published": False})
    assert public.get(path).status_code == 404
    assert client.delete(path, headers=headers).status_code == 200
    assert client.get(path).status_code == 404
    assert client.get(path + "/images/0").status_code == 404
    assert client.post("/api/logout", headers=headers).status_code == 200
    assert client.get("/api/projects").json["admin"] is False


@pytest.mark.parametrize(
    "name,content",
    [
        ("bad.zip", b"not a zip"),
        ("../etc.py", b"x"),
        ("empty.ipynb", b'{"cells":[]}'),
        ("bad.ipynb", b'{"cells":[null]}'),
        ("credentials.json", b"{}"),
        ("hello.txt", b"hi"),
        ("secret_leak.py", b"print(1)"),
        ("main.py", b'api_key="abcdefg"'),
    ],
)
def test_bad_imports(client, name, content):
    assert upload(client, name, content).status_code == 400


def test_notebook():
    contents = json.dumps(
        {
            "cells": [
                {
                    "cell_type": "markdown",
                    "source": ["# Notebook\n", "\nAn example using text similarity."],
                },
                {
                    "cell_type": "code",
                    "source": ["%matplotlib inline\n", "import torch\n"],
                    "outputs": [
                        {"text": ["hello\n", "world"]},
                        {"data": {"text/html": "<script>bad()</script>"}},
                    ],
                },
            ]
        }
    ).encode()
    meta, files, _ = analyze([("example.ipynb", contents)])
    assert meta["category"] == "Deep Learning"
    assert meta["tags"] == ["PyTorch"]
    assert files[0]["cells"][1]["outputs"] == [{"text": "hello\nworld"}]


def test_links():
    assert remote_url(
        "https://colab.research.google.com/drive/ab_c-123?usp=sharing#scrollTo=foo"
    )[0].endswith("id=ab_c-123")
    assert remote_url("https://drive.google.com/file/d/xyz/view?usp=sharing")[
        0
    ].endswith("id=xyz")
    expected = "https://raw.githubusercontent.com/example/repo/main/demo.ipynb"
    for link in [
        "https://github.com/example/repo/blob/main/demo.ipynb",
        "https://colab.research.google.com/github/example/repo/blob/main/demo.ipynb",
        expected,
    ]:
        assert remote_url(link) == (expected, "demo.ipynb")
    for link in [
        "http://localhost/example.ipynb",
        "https://github.com.evil.com/test",
        "file:///etc/passwd",
        "https://drive.google.com@localhost/drive/x",
    ]:
        with pytest.raises(ImportProblem):
            remote_url(link)


def test_remote_private_redirect(monkeypatch):
    import httpx

    Client = httpx.Client
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            302, headers={"location": "https://accounts.google.com/login"}
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: Client(transport=httpx.MockTransport(handle))
    )
    with pytest.raises(ImportProblem):
        fetch_notebook("https://colab.research.google.com/drive/12345")
    assert len(requests) == 1


def test_source_guide():
    source = b'import pandas as pd\nfrom sklearn.linear_model import LinearRegression\ndata=pd.read_csv("input.csv")\nmodel=LinearRegression()\nmodel.fit(x,y)\n'
    meta, files, _ = analyze([("main.py", source)])
    assert meta["summary"].startswith("Read tabular data")
    assert [step["line"] for step in files[0]["steps"]] == [3, 4, 5]


def test_gemini_dynamic_page_and_fallback(client, monkeypatch):
    import designer

    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": '<page intro="Try different costs"><panel><field name="cost" label="Unit price"/><preset name="cost" value="10" label="Ten"/><run label="Calculate"/><results/></panel></page>',
                            }
                        ],
                    }
                ]
            }

    def generate(*args, **kw):
        calls.append(kw)
        return Response()

    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    monkeypatch.setattr(designer.httpx, "post", generate)
    result = upload(client, "new_thing.py", b"def demo(cost=5):\n    return cost * 2")
    path = "/api/projects/" + result.json["id"]
    project = client.get(path).json
    assert project["design"]["layout"]["intro"] == "Try different costs"
    assert "test-only" not in str(project)
    assert len(calls) == 1 and "return cost * 2" in calls[0]["json"]["input"]
    client.patch(path, headers=headers, json={"published": True})
    public = app.test_client()
    assert public.get(path).json["design"] == project["design"]
    assert len(calls) == 1
    assert public.post(path + "/design", headers=headers, json={}).status_code == 401
    assert (
        client.post(
            path + "/design", headers=headers, json={"hint": "Use yellow."}
        ).status_code
        == 200
    )
    assert "Use yellow." in calls[-1]["json"]["input"]
    assert "designDraft" not in public.get(path).json
    assert "design" not in public.get("/api/projects").json["projects"][0]
    assert len(calls) == 2
    monkeypatch.setattr(Response, "json", lambda self: {"steps": []})
    fallback = upload(client, "b.py", b"print('test')")
    detail = client.get("/api/projects/" + fallback.json["id"]).json
    assert "designError" in detail and "design" not in detail
    assert (
        client.post(
            "/api/import",
            data={"design": "no", "files": (io.BytesIO(b"print(1)"), "local.py")},
            headers=headers,
        ).status_code
        == 201
    )
    assert len(calls) == 3


@pytest.mark.parametrize(
    "xml",
    [
        "<page><script/><run/><results/></page>",
        "<page><run/><results/><field name='unknown'/></page>",
        "<page><results/></page>",
        "<page><run/><run/><results/></page>",
    ],
)
def test_unbound_layout_rejected(xml):
    import designer

    with pytest.raises(ValueError):
        designer.parse_page(xml, {"fields": []})


def test_gemini_select_options():
    import designer

    layout = designer.parse_page(
        '<page intro="Pick a filter"><panel><field name="mode" label="Filter" options="canny|sobel|laplacian"/><run label="Apply"/><results/></panel></page>',
        {
            "fields": [
                {"name": "mode", "label": "Mode", "value": "canny", "type": "text"}
            ]
        },
    )
    field = layout["children"][0]["children"][0]
    assert field["options"] == ["canny", "sobel", "laplacian"]
    fallback = designer.parse_page(
        '<page><field name="mode" options="sobel|laplacian"/><run/><results/></page>',
        {
            "fields": [
                {"name": "mode", "label": "Mode", "value": "canny", "type": "text"}
            ]
        },
    )
    assert "options" not in fallback["children"][0]


def test_gemini_auto_title_and_cover_generation(client, monkeypatch):
    import base64

    import designer

    buf = io.BytesIO()
    Image.new("RGB", (64, 36), "#2244aa").save(buf, "PNG")
    encoded = base64.b64encode(buf.getvalue()).decode()

    class Response:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    def fake_post(url, *args, **kw):
        if "generateContent" in url:
            return Response(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "image/png",
                                            "data": encoded,
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                }
            )
        return Response(
            {
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": '<page title="Smart Price Estimator" summary="Estimate total order pricing interactively." category="Machine Learning" intro="Adjust the quantity to estimate total price." accent="#3366cc" coverPrompt="Clean minimal geometric bars representing pricing estimates"><panel><field name="qty" label="Quantity"/><run label="Estimate"/><results/></panel></page>',
                            }
                        ],
                    }
                ]
            }
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    monkeypatch.setattr(designer.httpx, "post", fake_post)
    result = upload(client, "script_v2.py", b"def demo(qty=3):\n    return qty * 15")
    assert result.status_code == 201
    path = "/api/projects/" + result.json["id"]
    project = client.get(path).json
    assert project["title"] == "Smart Price Estimator"
    assert project["summary"] == "Estimate total order pricing interactively."
    assert project["category"] == "Machine Learning"
    assert project["cover"] == "0" and project["images"] == 1
    assert client.get(path + "/images/0").status_code == 200
    # Regenerate cover on demand in Admin
    regen = client.post(path + "/cover", headers=headers, json={})
    assert regen.status_code == 200
    assert regen.json == {"cover": "1", "images": 2}


def test_run_permissions_and_input_validation(client):
    import demo

    if not demo.available():
        pytest.skip("Requires local runtime")
    result = upload(client, "hello.py", b"def demo(x=2):\n    return x ** 2")
    path = "/api/projects/" + result.json["id"]
    public = app.test_client()
    run = path + "/run"
    assert public.post(run, headers=headers).status_code == 404
    assert client.post(run, headers=headers).json["items"] == [{"text": "4"}]
    client.patch(path, headers=headers, json={"published": True})
    assert public.post(
        run,
        headers=headers,
        data={"values": '{"x":3}', "entry": "other.py", "code": "print(1)"},
    ).json["items"] == [{"text": "9"}]
    assert (
        public.post(
            run, headers=headers, data={"values": '{"x":"invalid"}'}
        ).status_code
        == 400
    )
    client.patch(path, headers=headers, json={"live": False})
    assert public.post(run, headers=headers).status_code == 403


def test_model_url_normalization_and_ssrf():
    import models

    url, host = models.normalize_model_url(
        "https://drive.google.com/file/d/abc123_XYZ/view?usp=sharing"
    )
    assert host == "drive.google.com"
    assert "confirm=t" in url and "id=abc123_XYZ" in url

    hf_url, hf_host = models.normalize_model_url(
        "https://huggingface.co/org/repo/blob/main/weights.onnx"
    )
    assert hf_host == "huggingface.co"
    assert "/resolve/main/weights.onnx" in hf_url

    gh_url, gh_host = models.normalize_model_url(
        "https://github.com/org/repo/blob/main/model.pt"
    )
    assert gh_host == "github.com"
    assert gh_url == "https://raw.githubusercontent.com/org/repo/main/model.pt"

    for bad in [
        "http://example.com/model.onnx",
        "https://user:pass@example.com/model.onnx",
        "file:///etc/passwd",
    ]:
        with pytest.raises(ImportProblem):
            models.normalize_model_url(bad)

    for private in [
        "https://127.0.0.1/model.onnx",
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/model.onnx",
    ]:
        with pytest.raises(ImportProblem):
            models.assert_public_url(private)


def test_bundled_and_external_model_download_flow(client, monkeypatch):
    import httpx

    import demo
    import models

    if not demo.available():
        pytest.skip("Requires local runtime")

    # 1. Bundled small model (.pkl) inside ZIP runs inside sandbox via read-only mount
    import pickle

    payload = pickle.dumps([10, 20, 30])
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(
            "demo.py",
            'import pickle\ndef demo(scale=2):\n    with open("weights.pkl", "rb") as f:\n        w = pickle.load(f)\n    return int(sum(w) * scale)\n',
        )
        z.writestr("weights.pkl", payload)
    res = upload(client, "bundled.zip", archive.getvalue())
    assert res.status_code == 201
    bundled_path = "/api/projects/" + res.json["id"]
    detail = client.get(bundled_path).json
    assert detail["bundledModels"][0]["path"] == "weights.pkl"
    assert "missingModels" not in detail["demo"]
    assert client.post(bundled_path + "/run", headers=headers).json["items"] == [
        {"text": "120"}
    ]

    # 2. External linked model: missing detection -> 409 before download -> on-demand download -> sandbox run
    code = b'import pickle\ndef demo(mult=3):\n    with open("external.pkl", "rb") as f:\n        w = pickle.load(f)\n    return int(sum(w) * mult)\n'
    ext = upload(client, "ext_demo.py", code)
    assert ext.status_code == 201
    ext_path = "/api/projects/" + ext.json["id"]
    ext_detail = client.get(ext_path).json
    assert ext_detail["demo"]["missingModels"] == ["external.pkl"]

    assert (
        client.patch(
            ext_path,
            headers=headers,
            json={
                "published": True,
                "models": [
                    {
                        "path": "external.pkl",
                        "url": "https://huggingface.co/demo/repo/blob/main/external.pkl",
                    }
                ],
            },
        ).status_code
        == 200
    )
    public = app.test_client()
    pub_detail = public.get(ext_path).json
    assert pub_detail["modelStatus"][0]["cached"] is False
    assert "models" not in pub_detail
    # Running before downloading returns 409 Conflict
    assert public.post(ext_path + "/run", headers=headers).status_code == 409

    # Mock public download stream & DNS check
    monkeypatch.setattr(models, "assert_public_url", lambda url: None)
    RealClient = httpx.Client

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/octet-stream"},
            content=payload,
        )

    monkeypatch.setattr(
        models.httpx,
        "Client",
        lambda **kw: RealClient(transport=httpx.MockTransport(handler)),
    )
    dl = public.post(ext_path + "/models/download", headers=headers)
    assert dl.status_code == 200
    assert dl.json["models"][0]["cached"] is True
    assert public.post(ext_path + "/run", headers=headers).json["items"] == [
        {"text": "180"}
    ]
    # Deleting project cleans up cached model files
    assert client.delete(ext_path, headers=headers).status_code == 200
    assert not models.cached_file(
        models.Path(temp.name), ext.json["id"], "external.pkl"
    ).exists()


def test_container_sandbox_mode(monkeypatch):
    import demo

    monkeypatch.setenv("VAULT_SANDBOX", "container")
    if not demo.available():
        pytest.skip("Requires local runtime")
    monkeypatch.setenv("VAULT_TEST_SENTINEL", "private")
    files = [
        {
            "path": "test.py",
            "text": "import os, numpy, cv2, sklearn, torch\nassert 'VAULT_TEST_SENTINEL' not in os.environ\nprint(int(torch.arange(5).sum()))\n",
        }
    ]
    assert demo.run(files, demo.form_for(files), {}, {}) == [{"text": "10"}]


def test_isolated_notebook(client, monkeypatch):
    import demo

    if not demo.available():
        pytest.skip("Requires local runtime")
    monkeypatch.setenv("VAULT_TEST_SENTINEL", "private")
    content = json.dumps(
        {
            "cells": [
                {
                    "cell_type": "code",
                    "source": "amount=4\nimport os\nassert 'VAULT_TEST_SENTINEL' not in os.environ\nassert not os.path.exists('/home')",
                },
                {"cell_type": "code", "source": "amount+3"},
            ]
        }
    ).encode()
    path = "/api/projects/" + upload(client, "project.ipynb", content).json["id"]
    assert client.post(
        path + "/run", headers=headers, data={"values": '{"amount":8}'}
    ).json["items"] == [{"text": "11"}]


@pytest.fixture
def firebase(client, monkeypatch):
    import app as server
    import auth

    monkeypatch.setattr(
        server,
        "FIREBASE",
        {"projectId": "test-project", "authDomain": "test.example.org"},
    )
    monkeypatch.setenv("VAULT_OWNER_EMAILS", "owner@example.org")
    tokens = {}

    def verify(token, transport, audience):
        assert audience == "test-project"
        assert isinstance(transport, auth.Request)
        if token not in tokens:
            raise ValueError
        return tokens[token]

    monkeypatch.setattr(auth.id_token, "verify_firebase_token", verify)

    def sign_in(uid, email=None, provider="google.com", verified=True, expected=200):
        tokens[uid] = {
            "sub": uid,
            "email": email or f"{uid}@example.org",
            "email_verified": verified,
            "firebase": {"sign_in_provider": provider},
            "name": "Creator",
        }
        c = app.test_client()
        result = c.post("/api/auth/firebase", headers=headers, json={"idToken": uid})
        assert result.status_code == expected
        return c if expected == 200 else result

    return sign_in


def test_identity_config_and_owner(client, firebase, monkeypatch, tmp_path):
    import auth

    public = app.test_client()
    assert public.get("/api/me").status_code == 401
    assert public.get("/api/projects?mine=1").status_code == 401
    assert (
        public.post(
            "/api/auth/firebase", headers=headers, json={"idToken": "invalid"}
        ).status_code
        == 401
    )
    assert (
        public.post("/api/auth/firebase", json={"idToken": "invalid"}).status_code
        == 403
    )
    config = public.get("/api/config").json
    assert config["googleAuth"] and config["emailAuth"] and config["adminKeyLogin"]
    assert config["freeProjectLimit"] == 3 and not config.get("githubAuth")
    assert (
        config["freeHostingDays"],
        config["freeAiSetups"],
    ) == (90, 3)
    local = client.get("/api/me").json
    assert local["projectLimit"] is None and local["user"]["uid"] == "local-admin"
    assert local["user"]["handle"] == "admin-vault"
    unverified = firebase("unverified", "owner@example.org", "password", False)
    assert unverified.get("/api/me").json["user"]["plan"] == "free"
    owner = firebase("creator", "OWNER@example.org")
    with owner.session_transaction() as s:
        assert s["admin"] and s["is_owner"] and s["plan"] == "pro"
    for _ in range(2):
        assert upload(owner, "test.py", b"print(2)").status_code == 201
    assert owner.get("/api/me").json["projectCount"] == 2
    assert client.get("/api/projects?mine=1").json["projects"] == []
    assert client.get("/api/projects").json["projects"] == []
    monkeypatch.delenv("FIREBASE_WEB_CONFIG")
    public_config = {
        "apiKey": os.urandom(20).hex(),
        "projectId": "fixture",
        "authDomain": "fixture.example.com",
    }
    (tmp_path / "firebase-web.json").write_text(
        json.dumps(dict(public_config, private_key="private"))
    )
    assert auth.web_config(tmp_path) == public_config
    monkeypatch.setenv(
        "FIREBASE_WEB_CONFIG", json.dumps(dict(public_config, projectId="env"))
    )
    assert auth.web_config(tmp_path)["projectId"] == "env"


def test_unique_handles_and_subdomain(firebase, monkeypatch):
    a = firebase("creator1", "My.Name+vault@example.org", "password")
    b = firebase("creator2", "my_name@example.org")
    assert a.get("/api/me").json["user"]["handle"] == "my-name"
    assert b.get("/api/me").json["user"]["handle"] == "my-name2"
    for handle in [
        "admin",
        "admin-vault",
        "api",
        "me",
        "studio",
        "a_b",
        "Abc",
        "-abc",
        "a" * 31,
        42,
    ]:
        assert (
            a.patch("/api/me", headers=headers, json={"handle": handle}).status_code
            == 400
        )
    assert a.patch("/api/me", headers=headers, json={"plan": "pro"}).status_code == 400
    assert (
        a.patch("/api/me", headers=headers, json={"handle": "my-name2"}).status_code
        == 409
    )
    assert (
        a.patch(
            "/api/me", headers=headers, json={"handle": "my-vault", "name": "New Name"}
        ).status_code
        == 200
    )
    assert b.get("/api/vaults/my-name").status_code == 404
    assert (
        b.patch("/api/me", headers=headers, json={"handle": "my-name"}).status_code
        == 200
    )
    assert firebase("creator1").get("/api/me").json["user"]["handle"] == "my-vault"
    assert b.get("/api/vaults/my-vault").json["owner"] == {
        "name": "New Name",
        "handle": "my-vault",
        "photo": "",
    }
    monkeypatch.setenv("VAULT_SUBDOMAIN_BASE", "vault.test")
    assert a.get("/", base_url="https://my-vault.vault.test").location == "/@my-vault"
    assert a.get("/", headers={"X-Vault-Handle": "my-name"}).location == "/@my-name"
    assert a.get("/", headers={"X-Vault-Handle": "//other.example"}).status_code != 302


def test_tenant_boundaries_and_limit(client, firebase):
    owner = firebase("first-user")
    other = firebase("second-user")
    stale = other.post(
        "/api/import", headers={**headers, "X-Vault-Account": "first-user"}
    )
    assert stale.status_code == 409
    visitor = app.test_client()
    photo = io.BytesIO()
    Image.new("RGB", (32, 32)).save(photo, "PNG")
    photo.seek(0)
    result = owner.post(
        "/api/import",
        headers=headers,
        data={"files": [(io.BytesIO(b"print(1)"), "main.py"), (photo, "cover.png")]},
    )
    pid = result.json["id"]
    path = "/api/projects/" + pid
    assert owner.get(path).json["canEdit"]
    assert owner.get(path + "/images/0").status_code == 200
    assert client.get(path).json["canEdit"]
    assert owner.get("/api/projects?mine=1").json["projects"][0]["id"] == pid
    assert other.get("/api/projects?mine=1").json["projects"] == []
    assert owner.get("/api/vaults/first-user").json["projects"] == []
    for endpoint in ("", "/images/0"):
        assert other.get(path + endpoint).status_code == 404
    for endpoint in ("/run", "/models/download"):
        assert other.post(path + endpoint, headers=headers).status_code == 404
    for _ in range(2):
        assert upload(owner, "extra.py", b"print(2)").status_code == 201
    for published in (False, True):
        assert (
            owner.patch(
                path, headers=headers, json={"published": published}
            ).status_code
            == 200
        )
        assert (
            other.patch(path, headers=headers, json={"title": "changed"}).status_code
            == 403
        )
        assert other.delete(path, headers=headers).status_code == 403
        assert other.get(path + "/form").status_code == 403
        for endpoint in ("/design", "/cover"):
            assert (
                other.post(path + endpoint, headers=headers, json={}).status_code == 403
            )
        blocked = upload(owner, "another.py", b"print(1)")
        assert blocked.status_code == 402
        assert blocked.json == {
            "error": "Free includes 3 projects and 3 months of free hosting. Upgrade to Pro for unlimited projects.",
            "code": "PLAN_LIMIT",
        }
    assert upload(other, "different.py", b"print(3)").status_code == 201
    assert other.get(path).json["canEdit"] is False
    assert visitor.get(path + "/images/0").status_code == 200
    for route in ("/api/projects", "/api/vaults/first-user"):
        listing = visitor.get(route).json
        assert len(listing["projects"]) == 1
        card = listing["projects"][0]
        assert card["ownerHandle"] == "first-user" and card["ownerName"] == "Creator"
        assert not {"uid", "owner_uid", "email", "models"} & card.keys()
        assert "@example.org" not in str(listing)
    owner.patch(path, headers=headers, json={"published": False})
    assert visitor.get(path + "/images/0").status_code == 404
    assert owner.delete(path, headers=headers).status_code == 200
    assert upload(owner, "another.py", b"print(1)").status_code == 201


def test_concurrent_free_import(firebase, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    import app as server

    creator = firebase("racer")
    for _ in range(2):
        assert upload(creator, "demo.py", b"print(1)").status_code == 201
    gate = Barrier(2)
    original = server.analyze_bundle

    def together(data):
        gate.wait(timeout=5)
        return original(data)

    monkeypatch.setattr(server, "analyze_bundle", together)
    first, second = firebase("racer"), firebase("racer")
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(
                lambda c: upload(c, "demo.py", b"print(2)").status_code, [first, second]
            )
        )
    assert sorted(statuses) == [201, 402]


def test_byok_request_scope_and_no_leaks(client, firebase, monkeypatch, caplog):
    import httpx

    import designer

    server_key = os.urandom(20).hex()
    own_key = os.urandom(20).hex()
    monkeypatch.setenv("GEMINI_API_KEY", server_key)
    calls = []

    def deny(url, **kwargs):
        calls.append(kwargs["headers"]["x-goog-api-key"])
        assert own_key not in json.dumps(kwargs["json"])
        return httpx.Response(403, request=httpx.Request("POST", url), text=own_key)

    monkeypatch.setattr(designer.httpx, "post", deny)
    c = firebase("free")
    me_before = c.get("/api/me").json
    assert not me_before["hasServerGemini"]
    assert me_before["freeAiSetupAvailable"] is True
    assert client.get("/api/me").json["hasServerGemini"]
    assert client.get("/api/me").json["freeAiSetupAvailable"] is False
    for bad in ("x" * 19, "x" * 201, "x" * 25 + " x", "x" * 24 + "é"):
        assert (
            c.post("/api/import", headers={**headers, "X-Gemini-Key": bad}).status_code
            == 400
        )
    # Failed requests also consume one hosted attempt.
    path = "/api/projects/" + upload(c, "test.py", b"print(3)").json["id"]
    assert calls == [server_key]
    assert c.get("/api/me").json["freeAiSetupsRemaining"] == 2
    # Subsequent AI edits (/design, /cover) require BYOK key (never use server_key)
    custom = {**headers, "X-Gemini-Key": own_key}
    for endpoint in ("/design", "/cover"):
        assert c.post(path + endpoint, headers=headers, json={}).status_code == 400
        response = c.post(path + endpoint, headers=custom, json={})
        assert response.status_code == 400 and own_key not in response.get_data(
            as_text=True
        )
    assert calls == [server_key, own_key, own_key]
    for remaining in (2, 1, 0):
        assert c.delete(path, headers=headers).status_code == 200
        assert c.get("/api/me").json["freeAiSetupsRemaining"] == remaining
        path = "/api/projects/" + upload(c, "again.py", b"print(4)").json["id"]
    assert calls == [server_key, own_key, own_key, server_key, server_key]
    # Re-importing WITH BYOK uses own_key and never leaks it
    result = c.post(
        "/api/import",
        headers=custom,
        data={"files": (io.BytesIO(b"print(3)"), "demo.py")},
    )
    assert calls == [server_key, own_key, own_key, server_key, server_key, own_key]
    assert own_key not in c.get("/api/projects/" + result.json["id"]).get_data(
        as_text=True
    )
    with c.session_transaction() as s:
        assert own_key not in str(s)
    with app.app_context():
        assert own_key not in "\n".join(db().iterdump())
    assert own_key not in caplog.text
    # Re-login preserves exhausted credits
    relogged = firebase("free")
    assert relogged.get("/api/me").json["freeAiSetupAvailable"] is False
    # Pro/admin still uses server_key
    upload(client, "test.py", b"print(3)")
    assert calls[-1] == server_key


def test_legacy_owner_migration(tmp_path, monkeypatch):
    import app as server

    monkeypatch.setattr(server, "DATA", tmp_path)
    with app.app_context(), db():
        db().execute(
            "create table projects(id text primary key,created real,published integer,meta text,files text)"
        )
        db().execute("create table settings(key text primary key)")
        db().execute("insert into settings values ('initialized')")
        db().execute("insert into projects values('old',1,1,'{}','[]')")
        server.init()
        server.init()
        assert db().execute("select owner_uid from projects").fetchone() == (
            "local-admin",
        )
        assert db().execute("select views,runs from projects").fetchone() == (0, 0)
        assert "idx_projects_owner" in {
            r[1] for r in db().execute("pragma index_list(projects)")
        }


def test_container_privileges(monkeypatch, tmp_path):
    import subprocess
    from pathlib import Path

    import demo

    monkeypatch.setenv("VAULT_SANDBOX", "container")
    monkeypatch.setattr(demo, "available", lambda: True)
    monkeypatch.setattr(demo.os, "geteuid", lambda: 0)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "model.pt").write_bytes(b"model")

    def worker(cmd, **options):
        assert (
            options["user"] == "nobody"
            and options["group"] == 65534
            and options["extra_groups"] == []
        )
        assert Path(options["cwd"]).stat().st_mode & 0o777 == 0o777
        stage = Path(options["env"]["VAULT_ASSET_DIR"])
        assert stage != assets and (stage / "model.pt").read_bytes() == b"model"
        assert (stage / "model.pt").stat().st_mode & 0o777 == 0o444
        options["stdout"].write(b'{"items":[]}')
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", worker)
    files = [{"path": "main.py", "text": "print(7)"}]
    assert demo.run(files, demo.form_for(files), {}, {}, asset_dir=assets) == []


def test_rate_limiter_enforces_quota(client, monkeypatch):
    import app as server

    monkeypatch.setenv("VAULT_ENFORCE_RATE_LIMIT", "1")
    with server._RATE_LOCK:
        server._RATE_BUCKETS.clear()
    public = app.test_client()
    for _ in range(10):
        resp = public.post("/api/login", headers=headers, json={"key": "wrong"})
        assert resp.status_code == 401
    blocked = public.post("/api/login", headers=headers, json={"key": "wrong"})
    assert blocked.status_code == 429
    with server._RATE_LOCK:
        server._RATE_BUCKETS.clear()


def test_form_endpoint_respects_known_models(client):
    code = b'import pickle\ndef demo():\n    return pickle.load(open("weights.pkl", "rb"))\n'
    res = upload(client, "m.py", code)
    pid = res.json["id"]
    path = "/api/projects/" + pid
    assert client.get(path + "/form").json.get("missingModels") == ["weights.pkl"]
    assert (
        client.patch(
            path,
            headers=headers,
            json={
                "models": [
                    {
                        "path": "weights.pkl",
                        "url": "https://huggingface.co/a/b/resolve/main/weights.pkl",
                    }
                ]
            },
        ).status_code
        == 200
    )
    assert "missingModels" not in client.get(path + "/form").json


def test_firestore_users_ttl_cache_invalidation(monkeypatch):
    from google.cloud import firestore

    import auth

    class FakeSnap:
        def __init__(self, doc_id, data):
            self.id = doc_id
            self._data = data
            self.exists = data is not None

        def to_dict(self):
            return dict(self._data) if self._data is not None else None

        def get(self, key):
            return self._data.get(key) if self._data else None

    store = object.__new__(auth.FirestoreUsers)
    store._lock = auth.threading.Lock()
    store._user_cache = auth.OrderedDict()
    store._handle_cache = auth.OrderedDict()

    reads = {"handles": 0, "users": 0}
    handles_db = {"alice": {"uid": "u1"}}
    users_db = {"u1": {"uid": "u1", "handle": "alice", "name": "Alice", "photo": ""}}

    class FakeCollection:
        def __init__(self, data, counter):
            self._data = data
            self._counter = counter

        def stream(self):
            reads["streams"] = reads.get("streams", 0) + 1
            return [FakeSnap(uid, user) for uid, user in self._data.items()]

        def document(self, key):
            class Doc:
                def __init__(self, k):
                    self.id = k

                def get(self_doc, transaction=None):
                    reads[counter] += 1
                    return FakeSnap(self_doc.id, data.get(self_doc.id))

            data = self._data
            counter = self._counter
            return Doc(key)

    platform_db = {}

    class FakeClient:
        def collection(self, key):
            assert key == "platform"
            reads[key] = 0
            return FakeCollection(platform_db, key)

        def transaction(self):
            return self

        def set(self, doc, value):
            target = platform_db if doc.id == "guard" else users_db
            target[doc.id] = dict(value)

        def get_all(self, docs):
            assert len(docs) <= 100
            reads["users"] += 1
            return [FakeSnap(d.id, users_db.get(d.id)) for d in docs]

    store.client = FakeClient()
    store.handles = FakeCollection(handles_db, "handles")
    store.users = FakeCollection(users_db, "users")

    # First call hits Firestore; second call hits cache
    assert store.by_handle("alice")["name"] == "Alice"
    assert store.by_handle("alice")["name"] == "Alice"
    assert reads == {"handles": 1, "users": 1}

    # Updating cache on handle rename invalidates old handle immediately
    updated = {"uid": "u1", "handle": "alice-ml", "name": "Alice", "photo": ""}
    users_db["u1"] = updated
    handles_db.pop("alice")
    handles_db["alice-ml"] = {"uid": "u1"}
    store._cache_user("u1", updated, old_handle="alice")
    with pytest.raises(auth.NotFound):
        store.by_handle("alice")
    assert store.by_handle("alice-ml")["uid"] == "u1"

    # Simulate committed transactions and verify both profile and directory invalidation.
    monkeypatch.setattr(firestore, "transactional", lambda fn: fn)
    store.guard = auth.PlatformGuard(client=store.client)
    assert store.guard.get()["globalFreeAiSetupsUsed"] == 0
    assert store.guard.get()["pauseFreeAi"] is False and reads["platform"] == 1
    updated.update(plan="free", freeSetupUsed=True, emailVerified=True)
    users_db.update(
        {f"p{i}": dict(updated, uid=f"p{i}", handle=f"user-{i}") for i in range(1001)}
    )
    before = reads["users"]
    assert len(store.many(users_db)) == 1002
    assert reads["users"] == before + 11
    records = store.list_all()
    records[0]["plan"] = "pro"
    assert store.list_all()[0]["plan"] == "free"
    assert reads["streams"] == 1
    assert store.claim_free_ai("u1", 3) is True
    assert store.guard.get()["globalFreeAiSetupsUsed"] == 1
    store.guard.update({"pauseFreeAi": True})
    assert store.guard.get()["pauseFreeAi"] is True
    assert store.claim_free_ai("u1", 3) is False
    store.guard.update({"resetGlobalAiCounters": True, "pauseFreeAi": False})
    assert platform_db["guard"]["globalFreeAiSetupsUsed"] == 0
    assert store.list_all()[0]["freeAiSetupsUsed"] == 2 and reads["streams"] == 2
    store.admin_update("u1", {"plan": "pro", "resetAiCredits": True})
    assert store.list_all()[0]["freeAiSetupsUsed"] == 0 and reads["streams"] == 3
    assert store.get("u1")["plan"] == "pro"
    assert store.claim_free_ai("u1", 3) is False
    now = auth.time.monotonic()
    monkeypatch.setattr(auth.time, "monotonic", lambda: now + 31)
    assert len(store.list_all()) == 1002 and reads["streams"] == 4


def test_owner_console_and_moderation(client, firebase, monkeypatch):
    import app as server

    visitor = app.test_client()
    creator = firebase("member")
    owner = firebase("platform", "owner@example.org")
    overview = "/api/owner/overview"
    member = "/api/owner/users/member"
    for browser, status in ((visitor, 401), (creator, 403)):
        assert browser.get(overview).status_code == status
        assert (
            browser.patch(member, headers=headers, json={"plan": "pro"}).status_code
            == status
        )
        assert browser.get(overview).headers["Cache-Control"] == "no-store"
    assert client.get(overview).status_code == 200
    assert owner.patch(member, json={"plan": "pro"}).status_code == 403
    for invalid in (
        [],
        {},
        {"plan": "owner"},
        {"plan": []},
        {"isOwner": True},
        {"extendHostingDays": 0},
        {"extendHostingDays": 366},
        {"extendHostingDays": True},
        {"extendHostingDays": 1.5},
        {"resetAiCredits": 1},
    ):
        assert owner.patch(member, headers=headers, json=invalid).status_code == 400
    assert (
        owner.patch(
            "/api/owner/users/local-admin", headers=headers, json={"plan": "free"}
        ).status_code
        == 400
    )
    assert (
        owner.patch(
            "/api/owner/users/unknown", headers=headers, json={"plan": "free"}
        ).status_code
        == 404
    )
    info = creator.get("/api/projects?mine=1").json
    assert not info["isOwner"] and info["projectLimit"] == 3
    assert info["freeHostingUntil"] == info["user"]["createdAt"] + 90 * 86400
    assert owner.get("/api/me").json["isOwner"] is True
    path = "/api/projects/" + upload(creator, "hello.py", b"print(123)").json["id"]
    other = "/api/projects/" + upload(client, "other.py", b"print(1)").json["id"]
    assert visitor.get(path).status_code == 404
    assert owner.get(path).json["canEdit"]
    assert (
        owner.patch(path, headers=headers, json={"published": True}).status_code == 200
    )
    assert creator.get(path).status_code == 200
    generation = server._db_sig()
    assert visitor.head(path).status_code == 200
    assert visitor.get(path).status_code == 200
    monkeypatch.setattr(server.demo, "run", lambda *args, **kwargs: [{"text": "123"}])
    assert (
        visitor.post(
            path + "/run", headers=headers, data={"values": "invalid"}
        ).status_code
        == 400
    )
    assert visitor.post(path + "/run", headers=headers).status_code == 200
    assert generation == server._db_sig()
    with app.app_context():
        assert server.users.claim_free_ai("member", 3) is True
    result = owner.get(overview)
    assert result.headers["Cache-Control"] == "no-store"
    data = result.json
    stats = data["stats"]
    assert stats["userGoal"] == 1000 and stats["projectGoal"] == 3000
    assert (
        stats["totalUsers"] == 3 and stats["freeUsers"] == 1 and stats["proUsers"] == 2
    )
    assert (
        stats["totalProjects"] == 2
        and stats["draftProjects"] == stats["publishedProjects"] == 1
    )
    assert stats["dbSizeBytes"] > 0 and stats["storageSizeBytes"] >= 0
    assert stats["totalViews"] == stats["totalRuns"] == 1
    assert stats["totalFreeAiSetupsUsed"] == 1
    assert data["users"][0]["uid"] == "platform"
    user = next(u for u in data["users"] if u["uid"] == "member")
    assert (
        user["totalRuns"]
        == user["totalViews"]
        == user["publishedCount"]
        == user["projectCount"]
        == 1
    )
    project = data["projects"][1]
    assert (
        project["ownerEmail"] == "member@example.org"
        and project["views"] == project["runs"] == 1
    )
    assert not {"files", "design", "models"} & project.keys()
    assert (
        owner.patch(
            member,
            headers=headers,
            json={"plan": "pro", "extendHostingDays": 90, "resetAiCredits": True},
        ).status_code
        == 200
    )
    for browser in (creator, firebase("member")):
        updated = browser.get("/api/me").json
        assert updated["projectLimit"] is None and updated["isOwner"] is False
        assert updated["freeHostingUntil"] == info["freeHostingUntil"] + 90 * 86400
        assert updated["freeAiSetupsRemaining"] == 3
        assert browser.get(overview).status_code == 403
        assert browser.get(other).status_code == 404
        assert browser.delete(other, headers=headers).status_code == 403
    assert (
        owner.patch(member, headers=headers, json={"plan": "free"}).status_code == 200
    )
    assert creator.get("/api/me").json["projectLimit"] == 3
    assert (
        owner.patch(path, headers=headers, json={"published": False}).status_code == 200
    )
    assert visitor.get(path).status_code == 404
    assert owner.delete(path, headers=headers).status_code == 200
    assert creator.get(path).status_code == 404


def test_concurrent_ai_claims_and_migration(firebase):
    from concurrent.futures import ThreadPoolExecutor

    import app as server
    import auth

    creator = firebase("concurrent")

    def claim(_):
        with app.app_context():
            return server.users.claim_free_ai("concurrent", 3)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(16)))
    assert results.count(True) == 3
    assert results.count(False) == 13
    for browser in (creator, firebase("concurrent")):
        info = browser.get("/api/me").json
        assert info["freeAiSetupsRemaining"] == 0
    with app.app_context():
        legacy = {
            "uid": "legacy",
            "handle": "old",
            "plan": "free",
            "name": "Old",
            "email": "",
            "photo": "",
            "freeSetupUsed": True,
            "emailVerified": True,
            "freeAiSetupsUsed": 2,
        }
        with db():
            db().execute(
                "insert into users values(?,?)", ("legacy", json.dumps(legacy))
            )
        store = auth.SQLiteUsers(db)
        record = store.get("legacy")
        assert record["freeAiSetupsUsed"] == 2
        assert store.claim_free_ai("legacy", 3) is True
        assert store.claim_free_ai("legacy", 3) is False
        store.admin_update("legacy", {"resetAiCredits": True})
        assert store.claim_free_ai("legacy", 3) is True


def test_hosted_import_caps_and_byok(firebase, monkeypatch):
    import app as server

    creator = firebase("designer")
    server_key = "hosted"
    personal = "personal" * 4
    monkeypatch.setenv("GEMINI_API_KEY", server_key)
    monkeypatch.setattr(server.demo, "available", lambda: False)
    setups, covers = [], []

    def design(token, files, meta, spec):
        setups.append(token)
        return {
            "entry": spec["entry"],
            "layout": {},
            "suggested": {"coverPrompt": "cover", "title": "Demo"},
        }

    def cover(token, prompt, photo):
        covers.append(token)
        result = io.BytesIO()
        Image.new("RGB", (32, 32)).save(result, "PNG")
        return result.getvalue()

    monkeypatch.setattr(server.designer, "generate", design)
    monkeypatch.setattr(server.designer, "generate_image", cover)
    for i in range(3):
        path = "/api/projects/" + upload(creator, "test.py", b"print(1)").json["id"]
        detail = creator.get(path).json
        assert detail["title"] == "Demo" and "design" in detail
        assert detail["cover"] == "0"
        assert creator.get("/api/me").json["freeAiSetupsRemaining"] == 2 - i
    assert setups == [server_key] * 3 and covers == [server_key] * 3
    assert creator.delete(path, headers=headers).status_code == 200
    creator = firebase("designer")
    result = creator.post(
        "/api/import",
        headers={**headers, "X-Gemini-Key": personal},
        data={"files": (io.BytesIO(b"print(2)"), "test.py")},
    )
    assert result.status_code == 201 and covers[-1] == setups[-1] == personal


def test_free_plan_overrides(firebase, monkeypatch):
    for name, value in (
        ("PROJECT_LIMIT", 1),
        ("AI_SETUPS", 0),
        ("HOSTING_DAYS", 14),
    ):
        monkeypatch.setenv("VAULT_FREE_" + name, str(value))
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    creator = firebase("overrides")
    me = creator.get("/api/me").json
    assert me["freeHostingUntil"] == me["user"]["createdAt"] + 14 * 86400
    assert not me["freeAiSetupAvailable"]
    assert upload(creator, "a.py", b"print(1)").status_code == 201
    blocked = upload(creator, "b.py", b"print(2)")
    assert blocked.status_code == 402 and "14 days" in blocked.json["error"]


def test_hosting_expiry_and_extension_with_warm_caches(client, firebase, monkeypatch):
    from types import SimpleNamespace

    import app as server

    creator = firebase("window")
    visitor = app.test_client()
    photo = io.BytesIO()
    Image.new("RGB", (8, 8)).save(photo, "PNG")
    photo.seek(0)
    result = creator.post(
        "/api/import",
        headers=headers,
        data={"files": [(io.BytesIO(b"print(1)"), "main.py"), (photo, "cover.png")]},
    )
    path = "/api/projects/" + result.json["id"]
    creator.patch(path, headers=headers, json={"published": True})
    until = creator.get("/api/me").json["freeHostingUntil"]

    def check(visible):
        for route in ("/api/projects", "/api/vaults/window"):
            assert bool(visitor.get(route).json["projects"]) == visible
        for route in (path, path + "/images/0"):
            assert visitor.get(route).status_code == (200 if visible else 404)

    check(True)
    monkeypatch.setattr(
        server,
        "time",
        SimpleNamespace(time=lambda: until, monotonic=server.time.monotonic),
    )
    check(False)
    for suffix in ("/run", "/models/download"):
        assert visitor.post(path + suffix, headers=headers).status_code == 404
    assert creator.get(path).json["canEdit"]
    assert len(creator.get("/api/projects?mine=1").json["projects"]) == 1
    assert (
        client.patch(
            "/api/owner/users/window", headers=headers, json={"extendHostingDays": 1}
        ).status_code
        == 200
    )
    check(True)


def test_custom_cover_upload_and_import_skips_ai_cover(firebase, monkeypatch):
    import app as server

    creator = firebase("photos")
    other = firebase("stranger")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(server.demo, "available", lambda: False)
    monkeypatch.setattr(
        server.designer,
        "generate",
        lambda *a: {
            "suggested": {"coverPrompt": "cover", "title": "With Custom Cover"},
            "entry": "demo.py",
        },
    )
    ai_covers = []
    monkeypatch.setattr(
        server.designer,
        "generate_image",
        lambda *a, **kw: ai_covers.append(a),
    )
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), "#0f766e").save(buf, "PNG")
    # 1. Uploading a custom cover during /api/import sets cover & skips AI image generation
    res = creator.post(
        "/api/import",
        headers=headers,
        data={
            "files": (io.BytesIO(b"print(0)"), "demo.py"),
            "cover": (io.BytesIO(buf.getvalue()), "my_cover.png"),
        },
    )
    assert res.status_code == 201
    path = "/api/projects/" + res.json["id"]
    detail = creator.get(path).json
    assert detail["title"] == "With Custom Cover" and detail["cover"] == "0"
    assert not ai_covers
    assert creator.get(path + "/images/0").status_code == 200
    # 2. Replacing cover via POST /api/projects/<pid>/cover/upload
    buf2 = io.BytesIO()
    Image.new("RGB", (48, 48), "#b45309").save(buf2, "PNG")
    up = creator.post(
        path + "/cover/upload",
        headers=headers,
        data={"cover": (io.BytesIO(buf2.getvalue()), "new_cover.png")},
    )
    assert up.status_code == 200 and up.json == {"cover": "1", "images": 2}
    # Invalid / unauthorized cover uploads rejected
    assert (
        creator.post(
            path + "/cover/upload",
            headers=headers,
            data={"cover": (io.BytesIO(b"not an image"), "bad.png")},
        ).status_code
        == 400
    )
    assert (
        other.post(
            path + "/cover/upload",
            headers=headers,
            data={"cover": (io.BytesIO(buf2.getvalue()), "stolen.png")},
        ).status_code
        == 403
    )


def set_guard(owner, **changes):
    result = owner.patch("/api/owner/guard", headers=headers, json=changes)
    assert result.status_code == 200
    return result.json["guard"]


def test_guard_owner_validation_and_signup_pause(client, firebase):
    visitor = app.test_client()
    member = firebase("member")
    route = "/api/owner/guard"
    changes = {"pauseSignups": True}
    for browser, status in ((visitor, 401), (member, 403)):
        assert browser.patch(route, headers=headers, json=changes).status_code == status
    assert client.patch(route, json=changes).status_code == 403
    for invalid in (
        [],
        {},
        {"pauseSignups": 1},
        {"pauseFreeAi": "false"},
        {"pauseLiveRuns": None},
        {"notice": 1},
        {"notice": "x" * 241},
        {"notice": "line\nbreak"},
        {"resetGlobalAiCounters": 0},
        {"globalFreeAiSetupsUsed": 0},
        {"pauseSignups": True, "other": True},
    ):
        assert client.patch(route, headers=headers, json=invalid).status_code == 400
    assert not visitor.get("/api/config").json["pauseSignups"]
    notice = "Please check back shortly."
    set_guard(client, notice=notice)
    assert not visitor.get("/api/config").json["notice"]
    guard = set_guard(client, **changes)
    assert guard == client.get("/api/owner/overview").json["guard"]
    assert guard["globalFreeAiSetupsCap"] == 500
    config = visitor.get("/api/config").json
    assert config["pauseSignups"] and config["notice"] == notice
    assert "globalFreeAiSetupsUsed" not in config
    blocked = firebase("new", expected=503)
    assert blocked.json == {
        "error": "Vault is experiencing high demand right now. New signups are temporarily paused while we scale capacity — please check back shortly.",
        "code": "HIGH_LOAD",
    }
    firebase("fake", "owner@example.org", verified=False, expected=503)
    assert firebase("real", "owner@example.org").get("/api/me").json["isOwner"]
    assert firebase("member").get("/api/me").status_code == 200
    assert visitor.get("/@member").status_code == 200
    assert visitor.get("/api/vaults/member").json["owner"]["handle"] == "member"
    assert client.get("/api/owner/overview").json["stats"]["totalUsers"] == 3
    set_guard(client, pauseSignups=False, notice="")
    assert firebase("new").get("/api/me").status_code == 200


def test_live_pause_keeps_saved_outputs_and_owner_runs(client, firebase, monkeypatch):
    import app as server

    member = firebase("creator")
    visitor = app.test_client()
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "source": "print(7)",
                "outputs": [{"output_type": "stream", "text": "7"}],
            }
        ]
    }
    path = (
        "/api/projects/"
        + upload(member, "demo.ipynb", json.dumps(notebook).encode()).json["id"]
    )
    member.patch(path, headers=headers, json={"published": True})
    assert not visitor.get(path).json["pauseLiveRuns"]
    assert visitor.get("/api/vaults/creator").json["projects"]
    monkeypatch.setattr(server.demo, "run", lambda *a, **kw: [{"text": "7"}])
    set_guard(client, pauseLiveRuns=True, notice="More capacity soon.")
    for browser in (visitor, member):
        for suffix in ("/run", "/models/download"):
            result = browser.post(path + suffix, headers=headers)
            assert result.status_code == 503 and result.json == {
                "code": "HIGH_LOAD",
                "error": "Our demo runner is under high load right now. You can still browse projects, view saved outputs, and read the code — please try running again in a few minutes.",
            }
    project = visitor.get(path).json
    assert project["notice"] == "More capacity soon." and project["pauseLiveRuns"]
    cell = project["files"][0]["cells"][0]
    assert cell["source"] == "print(7)" and cell["outputs"][0]["text"] == "7"
    assert visitor.get("/api/vaults/creator").json["projects"]
    assert not client.get(path).json["pauseLiveRuns"]
    for suffix in ("/run", "/models/download"):
        assert client.post(path + suffix, headers=headers).status_code == 200
    set_guard(client, pauseLiveRuns=False)
    assert visitor.post(path + "/run", headers=headers).status_code == 200


def test_verified_email_and_global_ai_budget(client, firebase, monkeypatch):
    import app as server

    monkeypatch.setenv("GEMINI_API_KEY", "hosted")
    monkeypatch.setenv("VAULT_GLOBAL_FREE_AI_SETUPS", "2")
    monkeypatch.setattr(server.demo, "available", lambda: False)
    calls = []

    def design(key, files, meta, spec):
        calls.append(("design", key))
        return {"entry": spec["entry"], "suggested": {"coverPrompt": "cover"}}

    def cover(key, prompt, photo):
        calls.append(("cover", key))
        raise ImportProblem("Attempt counted")

    monkeypatch.setattr(server.designer, "generate", design)
    monkeypatch.setattr(server.designer, "generate_image", cover)
    personal = "personal" * 4

    def own_key(browser):
        assert (
            browser.post(
                "/api/import",
                headers={**headers, "X-Gemini-Key": personal},
                data={"files": (io.BytesIO(b"print(1)"), "demo.py")},
            ).status_code
            == 201
        )
        assert calls[-2:] == [("design", personal), ("cover", personal)]

    member = firebase("member", provider="password", verified=False)
    assert (
        member.patch(
            "/api/me", headers=headers, json={"emailVerified": True}
        ).status_code
        == 400
    )
    info = member.get("/api/me").json
    assert (
        not info["freeAiSetupAvailable"]
        and info["freeAiPausedReason"] == "unverified_email"
    )
    assert not info["user"]["emailVerified"]
    assert upload(member, "test.py", b"print(1)").status_code == 201
    with app.app_context():
        assert server.users.claim_free_ai("member", 3) is False
    assert not calls
    own_key(member)
    assert member.get("/api/me").json["freeAiSetupsRemaining"] == 3
    verified = firebase("member", provider="password", verified=True)
    assert verified.get("/api/me").json["freeAiSetupAvailable"]
    assert upload(verified, "test.py", b"print(1)").status_code == 201
    assert calls[-2:] == [("design", "hosted"), ("cover", "hosted")]
    assert (
        not firebase("member", provider="password", verified=False)
        .get("/api/me")
        .json["freeAiSetupAvailable"]
    )
    other = firebase("other")
    assert upload(other, "test.py", b"print(1)").status_code == 201
    assert calls[-2:] == [("design", "hosted"), ("cover", "hosted")]
    for key in ("cap", "pauseFreeAi"):
        if key == "pauseFreeAi":
            state = set_guard(client, resetGlobalAiCounters=False)
            assert state["globalFreeAiSetupsUsed"] == 2
            state = set_guard(client, pauseFreeAi=True, resetGlobalAiCounters=True)
            assert state["globalFreeAiSetupsUsed"] == 0
        browser = firebase(key)
        info = browser.get("/api/projects?mine=1").json
        assert (
            not info["freeAiSetupAvailable"]
            and info["freeAiPausedReason"] == "high_load"
        )
        before = len(calls)
        response = upload(browser, "demo.py", b"print(2)")
        assert response.status_code == 201 and len(calls) == before
        assert "design" not in browser.get("/api/projects/" + response.json["id"]).json
        own_key(browser)
        assert browser.get("/api/me").json["freeAiSetupsRemaining"] == 3
    set_guard(client, pauseFreeAi=False)
    assert browser.get("/api/me").json["freeAiSetupAvailable"]
    monkeypatch.setenv("VAULT_GLOBAL_FREE_AI_SETUPS", "0")
    assert not browser.get("/api/me").json["freeAiSetupAvailable"]
    assert upload(browser, "demo.py", b"print(3)").status_code == 201
    assert calls[-1] == ("cover", personal)


def test_global_claims_concurrent_across_users(client, firebase, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import app as server
    import auth

    monkeypatch.setenv("VAULT_GLOBAL_FREE_AI_SETUPS", "5")
    uids = [f"creator-{i}" for i in range(20)]
    for uid in uids:
        firebase(uid)
    with app.app_context():
        second = auth.SQLiteUsers(db)
        assert second.guard.get()["globalFreeAiSetupsUsed"] == 0

    def claim(uid):
        with app.app_context():
            return server.users.claim_free_ai(uid, 3)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, uids))
    assert results.count(True) == 5
    assert results.count(False) == 15
    with app.app_context():
        assert second.claim_free_ai(uids[-1], 3) is False
        assert second.guard.get()["globalFreeAiSetupsUsed"] == 0
        now = auth.time.monotonic()
        monkeypatch.setattr(auth.time, "monotonic", lambda: now + 15)
        assert second.guard.get()["globalFreeAiSetupsUsed"] == 5
    info = client.get("/api/owner/overview").json
    assert (
        info["stats"]["totalFreeAiSetupsUsed"]
        == info["guard"]["globalFreeAiSetupsUsed"]
        == 5
    )


def test_gzip_and_immutable_assets(client, tmp_path, monkeypatch):
    import gzip

    import app as server

    assets = tmp_path / "dist" / "assets"
    assets.mkdir(parents=True)
    monkeypatch.setattr(server, "ROOT", tmp_path)
    compressed = {"Accept-Encoding": "br, gzip"}
    for name in (
        "main-aB12cD34.js",
        "style-12345678.css",
        "font-12345678.woff2",
        "test-12345678.webp",
        "test-12345678.png",
        "small-12345678.js",
    ):
        raw = b"x" * (1024 if name.startswith("small") else 2048)
        (assets / name).write_bytes(raw)
        path = "/assets/" + name
        response = client.get(path, headers=compressed)
        assert (
            response.headers["Cache-Control"] == "public, max-age=31536000, immutable"
        )
        if name.startswith(("main", "style")):
            assert response.headers["Content-Encoding"] == "gzip"
            assert gzip.decompress(response.data) == raw
            assert response.content_length == len(response.data)
            assert "Accept-Encoding" in response.vary
            assert (
                client.get(path, headers={"Accept-Encoding": "gzip;q=0, br"}).data
                == raw
            )
            assert (
                client.get(path, headers={**compressed, "Range": "bytes=0-19"}).data
                == raw[:20]
            )
        else:
            assert "Content-Encoding" not in response.headers and response.data == raw
    assert "immutable" not in client.get("/assets/missing-12345678.js").headers.get(
        "Cache-Control", ""
    )
    project = upload(client, "demo.py", b"print(1)\n#" + b"x" * 2000)
    path = "/api/projects/" + project.json["id"]
    response = client.get(path, headers=compressed)
    assert response.headers["Cache-Control"] == "no-store"
    assert "Accept-Encoding" in response.vary
    assert gzip.decompress(response.data) == client.get(path).data


def test_guard_contention_preserves_draft_and_skips_ai(firebase, monkeypatch):
    from google.api_core.exceptions import Aborted, ServiceUnavailable

    import app as server

    creator = firebase("contended")
    monkeypatch.setenv("GEMINI_API_KEY", "hosted")
    monkeypatch.setattr(
        server.designer, "generate", lambda *args: pytest.fail("Paid call")
    )

    def contention(*args):
        raise ValueError("Failed to commit transaction") from Aborted("Busy")

    def unavailable():
        raise ServiceUnavailable("Busy")

    monkeypatch.setattr(server.users, "_update", contention)
    monkeypatch.setattr(server.users.guard, "get", unavailable)
    draft = upload(creator, "demo.py", b"print(5)")
    assert draft.status_code == 201
    path = "/api/projects/" + draft.json["id"]
    assert creator.get(path).json["files"][0]["text"] == "print(5)"
    assert creator.get("/api/me").json["freeAiPausedReason"] == "high_load"
    assert (
        creator.patch(path, headers=headers, json={"published": True}).status_code
        == 200
    )
    visitor = app.test_client()
    assert visitor.get(path).json["pauseLiveRuns"]
    assert (
        visitor.get("/api/vaults/contended").json["projects"][0]["id"]
        == draft.json["id"]
    )
    assert visitor.post(path + "/run", headers=headers).status_code == 503


def test_failed_user_debit_rolls_back_global_claim(firebase):
    import sqlite3

    import app as server

    firebase("rollback")
    with app.app_context():
        db().execute("""
            create temp trigger reject_debit before update on users
            begin select raise(abort, 'simulated write failure'); end
        """)
        with pytest.raises(sqlite3.IntegrityError, match="simulated write failure"):
            server.users.claim_free_ai("rollback", 3)
        server.clear_all_caches()
        state = server.users.guard.get()
        assert state["globalFreeAiSetupsUsed"] == 0
        assert server.users.get("rollback")["freeAiSetupsUsed"] == 0


def test_global_compute_budget_auto_pauses_and_resets(client, firebase, monkeypatch):
    import app as server

    monkeypatch.setenv("VAULT_GLOBAL_COMPUTE_SECONDS", "10")
    creator = firebase("runner")
    visitor = app.test_client()
    path = "/api/projects/" + upload(creator, "demo.py", b"print(1)").json["id"]
    creator.patch(path, headers=headers, json={"published": True})
    monkeypatch.setattr(server.demo, "run", lambda *a, **kw: [{"text": "1"}])
    assert visitor.post(path + "/run", headers=headers).status_code == 200
    with app.app_context():
        server.users.guard.record_compute(10.5)
    ov = client.get("/api/owner/overview").json["guard"]
    assert (
        ov["globalComputeSecondsUsed"] >= 10.5 and ov["globalComputeSecondsCap"] == 10
    )
    assert visitor.post(path + "/run", headers=headers).status_code == 503
    assert client.post(path + "/run", headers=headers).status_code == 200
    rst = set_guard(client, resetComputeCounter=True)
    assert rst["globalComputeSecondsUsed"] == 0.0
    assert visitor.post(path + "/run", headers=headers).status_code == 200
