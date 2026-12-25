import io
import json
import os
import tempfile
import zipfile

import pytest
from PIL import Image

temp = tempfile.TemporaryDirectory()
os.environ.update(VAULT_DATA=temp.name, VAULT_SAMPLES="0", VAULT_ADMIN_KEY="test-only")
from app import _invalidate_cache, app, db
from importer import ImportProblem, analyze, fetch_notebook, remote_url

headers = {"X-Vault": "1"}


@pytest.fixture
def client():
    app.testing = True
    with app.app_context(), db():
        db().execute("delete from projects")
    _invalidate_cache()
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
