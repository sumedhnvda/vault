"""Comprehensive unit and Hypothesis property tests for doctor.py."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import doctor


# ---------------------------------------------------------------------------
# Realistic project fixtures for Demo Doctor & Revision Identity
# ---------------------------------------------------------------------------

YOLO_DETECTOR_CODE = """\
import cv2
import numpy as np
from ultralytics import YOLO

VEHICLE_CLASSES = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
CONFIDENCE_THRESHOLD = 0.35
IOU_THRESHOLD = 0.45


def load_detector(weights_path="yolov8n.pt"):
    detector = YOLO(weights_path)
    return detector


def compute_box_area(box_xyxy):
    x1, y1, x2, y2 = box_xyxy
    width = max(0.0, x2 - x1)
    height = max(0.0, y2 - y1)
    return width * height


def filter_vehicle_boxes(detections, min_area=400.0):
    kept = []
    for det in detections:
        cls_id = int(det["class_id"])
        conf = float(det["confidence"])
        if cls_id not in VEHICLE_CLASSES:
            continue
        if conf < CONFIDENCE_THRESHOLD:
            continue
        area = compute_box_area(det["bbox"])
        if area < min_area:
            continue
        kept.append(
            {
                "label": VEHICLE_CLASSES[cls_id],
                "confidence": round(conf, 3),
                "bbox": det["bbox"],
                "area": area,
            }
        )
    return kept


def draw_vehicle_overlays(frame_bgr, vehicles):
    canvas = frame_bgr.copy()
    for vehicle in vehicles:
        x1, y1, x2, y2 = [int(v) for v in vehicle["bbox"]]
        color = (34, 197, 94) if vehicle["label"] == "car" else (245, 158, 11)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)
        caption = f"{vehicle['label']} {vehicle['confidence']:.2f}"
        cv2.putText(
            canvas,
            caption,
            (x1, max(16, y1 - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            color,
            2,
        )
    return canvas


def count_lanes(vehicles, frame_width):
    left_lane = 0
    right_lane = 0
    midpoint = frame_width / 2.0
    for vehicle in vehicles:
        x1, _, x2, _ = vehicle["bbox"]
        center_x = 0.5 * (x1 + x2)
        if center_x < midpoint:
            left_lane += 1
        else:
            right_lane += 1
    return {"left_lane": left_lane, "right_lane": right_lane}


def run_vehicle_pipeline(frame_bgr, weights_path="yolov8n.pt"):
    detector = load_detector(weights_path)
    raw = detector.predict(frame_bgr, conf=CONFIDENCE_THRESHOLD, iou=IOU_THRESHOLD)
    parsed = []
    for box in raw[0].boxes:
        parsed.append(
            {
                "class_id": int(box.cls[0]),
                "confidence": float(box.conf[0]),
                "bbox": box.xyxy[0].tolist(),
            }
        )
    vehicles = filter_vehicle_boxes(parsed)
    annotated = draw_vehicle_overlays(frame_bgr, vehicles)
    lanes = count_lanes(vehicles, frame_bgr.shape[1])
    return annotated, lanes


def demo(image, confidence: float = 0.35):
    global CONFIDENCE_THRESHOLD
    CONFIDENCE_THRESHOLD = confidence
    annotated, lanes = run_vehicle_pipeline(image)
    print(f"Detected lanes: {lanes}")
    return annotated
"""

STOCK_LSTM_CODE = """\
import math
import pandas as pd
import torch
import torch.nn as nn

WINDOW_DAYS = 30
FORECAST_HORIZON = 5
LEARNING_RATE = 0.001


class StockPriceLSTM(nn.Module):
    def __init__(self, input_features=4, hidden_units=64, num_layers=2):
        super().__init__()
        self.lstm = nn.LSTM(
            input_size=input_features,
            hidden_size=hidden_units,
            num_layers=num_layers,
            batch_first=True,
            dropout=0.15,
        )
        self.projection = nn.Linear(hidden_units, FORECAST_HORIZON)

    def forward(self, sequence_batch):
        encoded, _ = self.lstm(sequence_batch)
        final_step = encoded[:, -1, :]
        return self.projection(final_step)


def build_ohlcv_windows(dataframe, window_days=WINDOW_DAYS):
    closes = dataframe["close"].astype(float).tolist()
    volumes = dataframe["volume"].astype(float).tolist()
    returns = [0.0]
    for idx in range(1, len(closes)):
        prev = closes[idx - 1] or 1.0
        returns.append((closes[idx] - prev) / prev)
    windows = []
    targets = []
    limit = len(closes) - window_days - FORECAST_HORIZON
    for start in range(max(0, limit)):
        seq = []
        for step in range(start, start + window_days):
            seq.append(
                [
                    closes[step],
                    volumes[step] / 1e6,
                    returns[step],
                    math.log1p(max(0.0, closes[step])),
                ]
            )
        horizon = closes[start + window_days : start + window_days + FORECAST_HORIZON]
        windows.append(seq)
        targets.append(horizon)
    return windows, targets


def compute_sharpe_ratio(daily_returns, risk_free_rate=0.02):
    if not daily_returns:
        return 0.0
    mean_ret = sum(daily_returns) / len(daily_returns)
    variance = sum((r - mean_ret) ** 2 for r in daily_returns) / len(daily_returns)
    std_dev = math.sqrt(variance) or 1e-8
    annualized = (mean_ret - risk_free_rate / 252.0) / std_dev * math.sqrt(252.0)
    return round(annualized, 4)


def simulate_moving_average_strategy(prices, short_span=5, long_span=20):
    signals = []
    for idx in range(len(prices)):
        if idx < long_span:
            signals.append(0)
            continue
        short_avg = sum(prices[idx - short_span : idx]) / short_span
        long_avg = sum(prices[idx - long_span : idx]) / long_span
        signals.append(1 if short_avg > long_avg else -1)
    return signals


def forecast_ticker_series(ticker_csv, lookback_days=30):
    frame = pd.read_csv(ticker_csv)
    windows, _ = build_ohlcv_windows(frame, window_days=lookback_days)
    forecaster = StockPriceLSTM()
    forecaster.eval()
    sample = torch.tensor(windows[-1:], dtype=torch.float32)
    with torch.no_grad():
        predicted = forecaster(sample).squeeze(0).tolist()
    return predicted


def demo(ticker: str = "AAPL", lookback_days: int = 30):
    synthetic_prices = [150.0 + math.sin(i * 0.2) * 8.0 for i in range(lookback_days + 25)]
    signals = simulate_moving_average_strategy(synthetic_prices)
    daily = [
        (synthetic_prices[i] - synthetic_prices[i - 1]) / synthetic_prices[i - 1]
        for i in range(1, len(synthetic_prices))
    ]
    sharpe = compute_sharpe_ratio(daily)
    return f"{ticker}: sharpe={sharpe}, last_signal={signals[-1]}"
"""

SENTIMENT_CLASSIFIER_CODE = """\
import re
from collections import Counter
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

STOPWORDS = {"the", "and", "for", "that", "this", "with", "from", "have", "were"}


def normalize_review_text(raw_review):
    lowered = raw_review.lower()
    cleaned = re.sub(r"[^a-z0-9\\s]", " ", lowered)
    tokens = [tok for tok in cleaned.split() if len(tok) > 2 and tok not in STOPWORDS]
    return " ".join(tokens)


def extract_lexicon_counts(corpus):
    counter = Counter()
    for doc in corpus:
        counter.update(normalize_review_text(doc).split())
    return counter.most_common(25)


def build_sentiment_pipeline(reviews, polarities):
    normalized = [normalize_review_text(r) for r in reviews]
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), max_features=4000)
    matrix = vectorizer.fit_transform(normalized)
    classifier = LogisticRegression(max_iter=300)
    classifier.fit(matrix, polarities)
    return vectorizer, classifier


def score_customer_feedback(vectorizer, classifier, feedback):
    cleaned = normalize_review_text(feedback)
    features = vectorizer.transform([cleaned])
    probs = classifier.predict_proba(features)[0]
    positive_prob = float(probs[1])
    verdict = "positive" if positive_prob >= 0.5 else "negative"
    return {"verdict": verdict, "positive_probability": round(positive_prob, 4)}


def demo(review: str = "Great battery life and crisp display"):
    sample_reviews = [
        "Amazing build quality and fast shipping",
        "Loved the screen and responsive keyboard",
        "Terrible durability broke after two days",
        "Awful customer support and slow refund",
    ]
    sample_labels = [1, 1, 0, 0]
    vec, clf = build_sentiment_pipeline(sample_reviews, sample_labels)
    return score_customer_feedback(vec, clf, review)
"""


# ---------------------------------------------------------------------------
# 1. Demo Doctor Detections
# ---------------------------------------------------------------------------


def test_colab_import_detection_and_no_duplicate_google_unsupported():
    code = """\
from google.colab import drive, files
from google.colab import userdata

drive.mount('/content/drive')
uploaded = files.upload()
token = userdata.get('MY_SECRET')
"""
    res = doctor.diagnose_project([{"path": "train.py", "content": code}])
    codes = [f["code"] for f in res["findings"]]
    assert "COLAB_IMPORT" in codes
    assert "UNSUPPORTED_IMPORT" not in codes
    assert res["status"] == "needs_attention"
    assert res["engine"]["eligible_browser"] is False
    assert res["engine"]["recommended"] == "server"
    colab_findings = [f for f in res["findings"] if f["code"] == "COLAB_IMPORT"]
    assert all(f["severity"] == "blocker" for f in colab_findings)
    assert colab_findings[0]["file"] == "train.py"
    assert colab_findings[0]["line"] == 1


def test_cuda_device_detection_and_cpu_fallback_exemption():
    bad_code = """\
import torch

model = torch.nn.Linear(4, 2).cuda()
x = torch.randn(2, 4).to("cuda:0")
y = torch.zeros(2, device="cuda")
w = torch.load("weights.pt", map_location="cuda")
"""
    res = doctor.diagnose_project([{"path": "infer.py", "content": bad_code}], missing_models=[])
    cuda_findings = [f for f in res["findings"] if f["code"] == "CUDA_DEVICE"]
    assert len(cuda_findings) == 4
    assert all(f["severity"] == "blocker" for f in cuda_findings)
    assert {f["line"] for f in cuda_findings} == {3, 4, 5, 6}
    assert res["status"] == "needs_attention"

    safe_code = """\
import torch

device = "cuda" if torch.cuda.is_available() else "cpu"
alt_device = "cpu" if not torch.cuda.is_available() else "cuda"
model = torch.nn.Linear(4, 2).to(device)

if torch.cuda.is_available():
    model = model.cuda()

try:
    model = model.to("cuda")
except Exception:
    model = model.to("cpu")

def demo(x: float = 1.0):
    return float(x)
"""
    safe_res = doctor.diagnose_project([{"path": "safe.py", "content": safe_code}])
    assert not any(f["code"] == "CUDA_DEVICE" for f in safe_res["findings"])


def test_top_level_fit_and_train_detection():
    bad_code = """\
from sklearn.linear_model import LogisticRegression

X = [[0, 1], [1, 0]]
y = [0, 1]
clf = LogisticRegression()
clf.fit(X, y)
trainer.train(epochs=10)
"""
    res = doctor.diagnose_project([{"path": "model.py", "content": bad_code}])
    fit_findings = [f for f in res["findings"] if f["code"] == "TOP_LEVEL_FIT"]
    assert len(fit_findings) == 2
    assert all(f["severity"] == "warning" for f in fit_findings)
    assert {f["line"] for f in fit_findings} == {6, 7}
    assert res["status"] == "warnings"

    guarded_code = """\
from sklearn.linear_model import LogisticRegression

def train_offline(X, y):
    clf = LogisticRegression()
    clf.fit(X, y)
    return clf

class Wrapper:
    def run(self):
        self.net.train()

if __name__ == "__main__":
    train_offline([[0], [1]], [0, 1])
    net.fit([[0]], [0])

model.train(False)
"""
    safe_res = doctor.diagnose_project([{"path": "clean.py", "content": guarded_code}])
    assert not any(f["code"] == "TOP_LEVEL_FIT" for f in safe_res["findings"])


def test_missing_weights_detection_and_bundled_exemption():
    code = """\
import torch

WEIGHTS = "checkpoints/best_model.pt"
ONNX_PATH = "detector.onnx"
EXT_CHECK = ".pt"
REMOTE = "https://example.com/model.safetensors"

def demo(x: int = 1):
    return x
"""
    # Auto-detect both unbundled weight paths, ignore extension check & URL
    res = doctor.diagnose_project([{"path": "app.py", "content": code}])
    mw = [f for f in res["findings"] if f["code"] == "MISSING_WEIGHTS"]
    assert len(mw) == 2
    titles = " ".join(f["title"] for f in mw)
    assert "checkpoints/best_model.pt" in titles
    assert "detector.onnx" in titles
    assert ".safetensors" not in titles
    assert res["engine"]["eligible_browser"] is False

    # Bundled in files -> cleared
    res_bundled = doctor.diagnose_project(
        [
            {"path": "app.py", "content": code},
            {"path": "checkpoints/best_model.pt", "content": b"fake"},
            {"path": "detector.onnx", "content": b"fake"},
        ]
    )
    assert not any(f["code"] == "MISSING_WEIGHTS" for f in res_bundled["findings"])

    # Explicit missing_models parameter overrides auto-detection
    res_override = doctor.diagnose_project(
        [{"path": "app.py", "content": code}],
        missing_models=["custom_encoder.safetensors"],
    )
    mw_override = [f for f in res_override["findings"] if f["code"] == "MISSING_WEIGHTS"]
    assert len(mw_override) == 1
    assert "custom_encoder.safetensors" in mw_override[0]["title"]


def test_unsupported_import_manifest_mapping_and_local_modules():
    code = """\
import math
import numpy as np
import sklearn
from PIL import Image
import cv2
import yaml
import bs4
import helpers
from pkg.sub import compute
import xgboost
import mystery_uninstalled_lib

def demo(x: int = 1):
    return compute(x)
"""
    files = [
        {"path": "app.py", "content": code},
        {"path": "helpers.py", "content": "VALUE = 42\n"},
        {"path": "pkg/sub.py", "content": "def compute(x): return x + 1\n"},
    ]
    res = doctor.diagnose_project(files)
    unsupported = [f for f in res["findings"] if f["code"] == "UNSUPPORTED_IMPORT"]
    flagged_names = {f["snippet"] for f in unsupported}
    assert flagged_names == {"import xgboost", "import mystery_uninstalled_lib"}
    assert all(f["severity"] == "blocker" for f in unsupported)

    # Custom runtime_packages allows xgboost
    res_custom = doctor.diagnose_project(
        files,
        runtime_packages=["numpy", "scikit-learn", "pillow", "opencv-python-headless", "xgboost"],
    )
    unsupported_custom = [f for f in res_custom["findings"] if f["code"] == "UNSUPPORTED_IMPORT"]
    assert {f["snippet"] for f in unsupported_custom} == {"import mystery_uninstalled_lib"}


def test_external_api_key_detection_dedup_and_no_secret_leakage():
    secret_1 = "sk-proj-SUPER_SECRET_LIVE_VALUE_987654321"
    secret_2 = "hf_PRIVATE_TOKEN_DO_NOT_ECHO_123456"
    code = f"""\
import os
from os import getenv
import openai
from google import genai
import anthropic
import groq
import cohere
import mistralai
import huggingface_hub
import together
import replicate
import pinecone
import tavily

k1 = os.environ.get("OPENAI_API_KEY", "{secret_1}")
k2 = os.getenv("HF_TOKEN", "{secret_2}")
k3 = os.environ["CUSTOM_SERVICE_API_KEY"]
k4 = getenv("OPENAI_API_KEY")

def demo(prompt: str = "hi"):
    return prompt
"""
    res = doctor.diagnose_project([{"path": "llm.py", "content": code}])
    serialized = json.dumps(res)
    # CRITICAL: Never capture or echo any literal secret value!
    assert secret_1 not in serialized
    assert secret_2 not in serialized

    env_vars = [r["env_var"] for r in res["api_requirements"]]
    # Deduplicated by env_var
    assert len(env_vars) == len(set(env_vars))
    expected_vars = {
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GROQ_API_KEY",
        "COHERE_API_KEY",
        "MISTRAL_API_KEY",
        "HF_TOKEN",
        "TOGETHER_API_KEY",
        "REPLICATE_API_TOKEN",
        "PINECONE_API_KEY",
        "TAVILY_API_KEY",
        "CUSTOM_SERVICE_API_KEY",
    }
    assert expected_vars.issubset(set(env_vars))
    openai_req = next(r for r in res["api_requirements"] if r["env_var"] == "OPENAI_API_KEY")
    assert openai_req["provider"] == "OpenAI"
    assert openai_req["hint_url"].startswith("https://")
    assert openai_req["detected_in"] == "llm.py"

    api_findings = [f for f in res["findings"] if f["code"] == "EXTERNAL_API_KEY"]
    assert len(api_findings) == len(res["api_requirements"])
    assert all(f["severity"] == "warning" for f in api_findings)


def test_no_demo_entrypoint_tip():
    plain_script = """\
import numpy as np
arr = np.arange(10)
print(arr.sum())
"""
    res = doctor.diagnose_project([{"path": "script.py", "content": plain_script}], has_controls=False)
    tips = [f for f in res["findings"] if f["code"] == "NO_DEMO_ENTRYPOINT"]
    assert len(tips) == 1
    assert tips[0]["severity"] == "tip"
    assert "def demo(" in (tips[0]["snippet"] or "")
    assert res["status"] == "ready"

    # When has_controls=True, no tip emitted
    res_with_controls = doctor.diagnose_project(
        [{"path": "script.py", "content": plain_script}], has_controls=True
    )
    assert not any(f["code"] == "NO_DEMO_ENTRYPOINT" for f in res_with_controls["findings"])

    # When def demo(...) exists, no tip even if has_controls=False
    with_demo = "def demo(n: int = 5):\n    return n * 2\n"
    res_demo = doctor.diagnose_project([{"path": "script.py", "content": with_demo}], has_controls=False)
    assert not any(f["code"] == "NO_DEMO_ENTRYPOINT" for f in res_demo["findings"])


def test_ipynb_formats_and_magic_stripping():
    nb_raw = json.dumps(
        {
            "cells": [
                {"cell_type": "markdown", "source": ["# Title"]},
                {
                    "cell_type": "code",
                    "source": [
                        "%matplotlib inline\n",
                        "!pip install numpy\n",
                        "import numpy as np\n",
                        "import matplotlib.pyplot as plt\n",
                        "def demo(n: int = 10):\n",
                        "    return float(np.arange(n).mean())\n",
                    ],
                },
                {"cell_type": "code", "source": "%%bash\necho hello\n"},
            ]
        }
    )
    # Raw JSON string content
    res1 = doctor.diagnose_project({"analysis.ipynb": nb_raw})
    assert res1["status"] == "ready"
    assert res1["engine"]["eligible_browser"] is True
    assert res1["engine"]["pyodide_packages"] == ["matplotlib", "numpy"]

    # Vault parsed cells format
    res2 = doctor.diagnose_project(
        [
            {
                "path": "analysis.ipynb",
                "cells": [
                    {"kind": "code", "source": "%time\nimport numpy as np\ndef demo(n: int = 5): return int(np.sum(np.arange(n)))"}
                ],
            }
        ]
    )
    assert res2["status"] == "ready"
    assert res2["engine"]["eligible_browser"] is True
    assert res2["engine"]["pyodide_packages"] == ["numpy"]


# ---------------------------------------------------------------------------
# 2. Browser WASM (Pyodide) Eligibility Classifier
# ---------------------------------------------------------------------------


def test_browser_eligibility_pure_pyodide_stack():
    code = """\
import math
import numpy as np
from sklearn.datasets import make_blobs
from sklearn.cluster import KMeans
import matplotlib.pyplot as plt
from PIL import Image
import helper_math

def demo(n_clusters: int = 3):
    X, _ = make_blobs(n_samples=60, centers=n_clusters, random_state=42)
    km = KMeans(n_clusters=n_clusters, n_init=5, random_state=42)
    labels = km.fit_predict(X)
    return int(labels.sum())
"""
    files = [
        {"path": "cluster.py", "content": code},
        {"path": "helper_math.py", "content": "def scale(v): return v * 2\n"},
    ]
    res = doctor.diagnose_project(files)
    eng = res["engine"]
    assert eng["eligible_browser"] is True
    assert eng["recommended"] == "browser"
    assert eng["server_reasons"] == []
    assert eng["pyodide_packages"] == ["matplotlib", "numpy", "pillow", "scikit-learn"]


@pytest.mark.parametrize(
    "snippet",
    [
        "import torch\ndef demo(): return torch.zeros(2)\n",
        "import cv2\ndef demo(image): return image\n",
        "from ultralytics import YOLO\ndef demo(): return 1\n",
        "import subprocess\ndef demo(): return subprocess.check_output(['ls'])\n",
        "import requests\ndef demo(): return requests.get('https://example.com').status_code\n",
        "import socket\ndef demo(): return socket.gethostname()\n",
        "import ctypes\ndef demo(): return ctypes.c_int(1).value\n",
        "import sqlite3\nconn = sqlite3.connect('local.db')\ndef demo(): return 1\n",
        "import os\nkey = os.getenv('OPENAI_API_KEY')\ndef demo(): return bool(key)\n",
    ],
)
def test_browser_eligibility_rejects_server_only_cases(snippet):
    res = doctor.diagnose_project([{"path": "app.py", "content": snippet}])
    assert res["engine"]["eligible_browser"] is False
    assert res["engine"]["recommended"] == "server"
    assert len(res["engine"]["server_reasons"]) >= 1


def test_browser_eligibility_sqlite_memory_allowed_and_large_binary_rejected():
    mem_sql = """\
import sqlite3
def demo():
    conn = sqlite3.connect(":memory:")
    return conn.execute("SELECT 1 + 1").fetchone()[0]
"""
    res_mem = doctor.diagnose_project([{"path": "mem.py", "content": mem_sql}])
    assert res_mem["engine"]["eligible_browser"] is True
    assert res_mem["engine"]["recommended"] == "browser"

    large_model_files = [
        {"path": "app.py", "content": "import numpy as np\ndef demo(): return 1\n"},
        {"path": "weights.npy", "sizeBytes": 12 * 1024 * 1024},
    ]
    res_large = doctor.diagnose_project(large_model_files)
    assert res_large["engine"]["eligible_browser"] is False
    assert res_large["engine"]["recommended"] == "server"
    assert any("10 MB" in r for r in res_large["engine"]["server_reasons"])


def test_diagnose_determinism_and_performance():
    files = [{"path": "detector.py", "content": YOLO_DETECTOR_CODE}]
    r1 = doctor.diagnose_project(files)
    r2 = doctor.diagnose_project(files)
    assert r1 == r2

    # Warm call speed check (< 15 ms per project)
    start = time.perf_counter()
    for _ in range(10):
        doctor.diagnose_project(files)
    avg_ms = (time.perf_counter() - start) * 1000.0 / 10.0
    assert avg_ms < 15.0, f"diagnose_project took {avg_ms:.2f} ms (limit 15 ms)"


# ---------------------------------------------------------------------------
# 3. Revision Identity Guard
# ---------------------------------------------------------------------------


def test_revision_allows_bug_fix_and_doctor_refactor():
    original = """\
from google.colab import drive
import torch
import numpy as np

drive.mount('/content/drive')

def build_features(values):
    arr = np.asarray(values, dtype=np.float32)
    centered = arr - arr.mean()
    norm = np.linalg.norm(centered) or 1.0
    return centered / norm

def run_scoring(values):
    feats = build_features(values)
    tensor = torch.tensor(feats).cuda()
    weights = torch.linspace(0.1, 1.0, len(feats)).cuda()
    return float((tensor * weights).sum().item())

score_out = run_scoring([1, 2, 3, 4, 5])
print("Score:", score_out)
"""
    fixed = """\
import torch
import numpy as np

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

def build_features(values):
    arr = np.asarray(values, dtype=np.float32)
    centered = arr - arr.mean()
    norm = np.linalg.norm(centered) or 1.0
    return centered / norm

def run_scoring(values):
    feats = build_features(values)
    tensor = torch.tensor(feats).to(DEVICE)
    weights = torch.linspace(0.1, 1.0, len(feats)).to(DEVICE)
    return float((tensor * weights).sum().item())

def demo(scale: float = 1.0):
    score_out = run_scoring([1 * scale, 2 * scale, 3 * scale, 4 * scale, 5 * scale])
    return round(score_out, 4)
"""
    res = doctor.check_revision_identity(
        [{"path": "app.py", "content": original}],
        [{"path": "app.py", "content": fixed}],
    )
    assert res["verdict"] == "allow"
    assert res["score"] >= 0.32


def test_revision_allows_adding_helper_file():
    old_files = [{"path": "sentiment.py", "content": SENTIMENT_CLASSIFIER_CODE}]
    new_files = [
        {"path": "sentiment.py", "content": SENTIMENT_CLASSIFIER_CODE},
        {
            "path": "plotting_helpers.py",
            "content": "\n".join(
                f"def helper_fn_{i}(alpha, beta):\n    return alpha * {i} + beta\n"
                for i in range(40)
            ),
        },
    ]
    res = doctor.check_revision_identity(old_files, new_files)
    assert res["verdict"] == "allow"


def test_revision_allows_single_file_rename_preserving_algorithm():
    res = doctor.check_revision_identity(
        [{"path": "yolo_v1.py", "content": YOLO_DETECTOR_CODE}],
        [{"path": "vehicle_tracker_demo.py", "content": YOLO_DETECTOR_CODE.replace("0.35", "0.40")}],
    )
    assert res["verdict"] == "allow"
    assert res["shingle_similarity"] >= 0.85


def test_revision_blocks_unrelated_ml_project_swap_different_and_same_filename():
    # Different filenames
    res_diff = doctor.check_revision_identity(
        [{"path": "yolo_detector.py", "content": YOLO_DETECTOR_CODE}],
        [{"path": "stock_lstm.py", "content": STOCK_LSTM_CODE}],
    )
    assert res_diff["verdict"] == "block"
    assert res_diff["score"] < 0.14
    assert "different project" in res_diff["message"].lower()

    # Same generic filename `app.py` (must STILL block!)
    res_same_name = doctor.check_revision_identity(
        [{"path": "app.py", "content": YOLO_DETECTOR_CODE}],
        [{"path": "app.py", "content": STOCK_LSTM_CODE}],
    )
    assert res_same_name["verdict"] == "block"

    # YOLO detector -> Sentiment classifier
    res_nlp = doctor.check_revision_identity(
        [{"path": "app.py", "content": YOLO_DETECTOR_CODE}],
        [{"path": "app.py", "content": SENTIMENT_CLASSIFIER_CODE}],
    )
    assert res_nlp["verdict"] == "block"


def test_revision_warns_not_blocks_tiny_stub_upgrade():
    stub = 'print("hello world")\n'
    res = doctor.check_revision_identity(
        [{"path": "app.py", "content": stub}],
        [{"path": "stock_lstm.py", "content": STOCK_LSTM_CODE}],
    )
    assert res["verdict"] == "warn"
    assert res["is_stub_upgrade"] is True

    # Also with same filename
    res_same = doctor.check_revision_identity(
        [{"path": "app.py", "content": stub}],
        [{"path": "app.py", "content": STOCK_LSTM_CODE}],
    )
    assert res_same["verdict"] == "warn"
    assert res_same["is_stub_upgrade"] is True


def test_fingerprint_ignores_whitespace_comments_and_hidden_files():
    src_a = """\
# Initial comment
import numpy as np

def calculate_entropy(probs):
    # Compute Shannon entropy
    probs = np.asarray(probs)
    return float(-np.sum(probs * np.log2(probs + 1e-12)))
"""
    src_b = """\
import numpy as np
def calculate_entropy(probs):
    probs=np.asarray(probs)
    return float(-np.sum(probs*np.log2(probs+1e-12)))
"""
    fp_a = doctor.project_fingerprint(
        [
            {"path": "entropy.py", "content": src_a},
            {"path": ".git/config", "content": "[core]"},
            {"path": "__pycache__/entropy.cpython-313.pyc", "content": "bin"},
        ]
    )
    fp_b = doctor.project_fingerprint([{"path": "entropy.py", "content": src_b}])
    assert fp_a["filenames"] == ["entropy.py"]
    assert fp_a["shingles"] == fp_b["shingles"]
    assert fp_a["symbols"] == fp_b["symbols"]
    assert fp_a["imports"] == fp_b["imports"]


def test_revision_moderate_refactor_returns_warn():
    old_code = """\
import numpy as np
import pandas as pd

def load_sales_frame(csv_path):
    frame = pd.read_csv(csv_path)
    return frame.dropna()

def aggregate_monthly_totals(frame):
    grouped = frame.groupby("month")["revenue"].sum()
    return grouped.to_dict()

def compute_growth_deltas(totals):
    ordered = sorted(totals.items())
    deltas = []
    for idx in range(1, len(ordered)):
        prev = ordered[idx - 1][1] or 1.0
        deltas.append((ordered[idx][0], (ordered[idx][1] - prev) / prev))
    return deltas

def demo(region: str = "west"):
    return region
"""
    new_code = """\
import numpy as np
import pandas as pd

def ingest_quarterly_ledger(records):
    table = pd.DataFrame(records)
    return table.fillna(0.0)

def compute_growth_deltas(series_map):
    keys = list(series_map.keys())
    return {k: float(np.mean(series_map[k])) for k in keys}

def forecast_baseline(values, horizon=4):
    slope = float(np.polyfit(np.arange(len(values)), values, 1)[0])
    last = float(values[-1])
    return [round(last + slope * step, 2) for step in range(1, horizon + 1)]

def export_summary_json(metrics):
    return str(metrics)

def demo(region: str = "west", horizon: int = 4):
    return forecast_baseline([10.0, 12.0, 15.0], horizon=horizon)
"""
    res = doctor.check_revision_identity(
        [{"path": "sales_v1.py", "content": old_code}],
        [{"path": "sales_v2.py", "content": new_code}],
    )
    assert res["verdict"] == "warn"
    assert 0.14 <= res["score"] < 0.32


def test_integration_with_importer_and_demo_form_for():
    import demo as vault_demo
    import importer

    src = (
        "import numpy as np\n"
        "from sklearn.linear_model import Ridge\n"
        "def demo(alpha: float = 1.0):\n"
        "    X = np.array([[0.0], [1.0], [2.0]])\n"
        "    y = np.array([0.0, 1.0, 2.0])\n"
        "    m = Ridge(alpha=alpha).fit(X, y)\n"
        "    return float(m.predict([[3.0]])[0])\n"
    )
    _meta, files, _images, _assets = importer.analyze_bundle([("ridge_demo.py", src.encode())])
    spec = vault_demo.form_for(files)
    diag = doctor.diagnose_project(
        files,
        missing_models=spec.get("missingModels", []),
        has_controls=bool(spec["fields"] or spec.get("media")),
    )
    assert diag["status"] == "ready"
    assert diag["findings"] == []
    assert diag["engine"]["eligible_browser"] is True
    assert diag["engine"]["recommended"] == "browser"
    assert diag["engine"]["pyodide_packages"] == ["numpy", "scikit-learn"]


def test_explicit_blocks_empty_and_syntax_error_handling():
    # Explicit blocks parameter
    res = doctor.diagnose_project(
        [{"path": "main.py", "content": ""}],
        blocks=["import numpy as np\ndef demo(n: int = 4): return int(np.arange(n).sum())\n"],
    )
    assert res["status"] == "ready"
    assert res["engine"]["eligible_browser"] is True

    # Empty project -> server, never browser
    res_empty = doctor.diagnose_project([])
    assert res_empty["engine"]["eligible_browser"] is False
    assert res_empty["engine"]["recommended"] == "server"

    # Syntax error -> blocker & server
    res_bad = doctor.diagnose_project([{"path": "broken.py", "content": "def demo(:\n    pass\n"}])
    assert res_bad["status"] == "needs_attention"
    assert any(f["code"] == "SYNTAX_ERROR" for f in res_bad["findings"])
    assert res_bad["engine"]["eligible_browser"] is False


# ---------------------------------------------------------------------------
# 4. Hypothesis Property-Based Tests
# ---------------------------------------------------------------------------

_IDENT = st.from_regex(r"[a-z][a-z0-9_]{2,14}", fullmatch=True).filter(
    lambda s: s not in {"def", "for", "and", "not", "try", "del", "class", "from", "with", "pass", "else", "elif", "none", "true", "false", "import", "return", "global", "lambda", "assert", "raise", "yield", "break", "async", "await", "while", "match"}
)

_PY_FILE_STRATEGY = st.builds(
    lambda stem, fn1, fn2, arg1, const1, imp: {
        "path": f"{stem}.py",
        "content": (
            f"import {imp}\n"
            f"def {fn1}({arg1}):\n"
            f"    val = {arg1} + {const1}\n"
            f"    return val * 2\n"
            f"def {fn2}(items):\n"
            f"    return [{fn1}(it) for it in items]\n"
        ),
    },
    stem=_IDENT,
    fn1=_IDENT,
    fn2=_IDENT,
    arg1=_IDENT,
    const1=st.integers(min_value=1, max_value=500),
    imp=st.sampled_from(["math", "json", "numpy", "pandas", "scipy", "torch"]),
)

_PROJECT_STRATEGY = st.lists(_PY_FILE_STRATEGY, min_size=1, max_size=4, unique_by=lambda f: f["path"])


@settings(max_examples=60)
@given(proj=_PROJECT_STRATEGY)
def test_prop_revision_identity_reflexivity(proj):
    res = doctor.check_revision_identity(proj, proj)
    assert res["verdict"] == "allow"
    assert res["score"] == 1.0
    for key in ("file_overlap", "symbol_overlap", "import_overlap", "shingle_similarity", "entrypoint_overlap"):
        assert res[key] == 1.0


@settings(max_examples=60)
@given(proj_a=_PROJECT_STRATEGY, proj_b=_PROJECT_STRATEGY)
def test_prop_revision_identity_symmetry_and_bounds(proj_a, proj_b):
    ab = doctor.check_revision_identity(proj_a, proj_b)
    ba = doctor.check_revision_identity(proj_b, proj_a)

    assert ab["verdict"] in ("allow", "warn", "block")
    assert ba["verdict"] in ("allow", "warn", "block")
    assert 0.0 <= ab["score"] <= 1.0
    assert 0.0 <= ba["score"] <= 1.0
    assert ab["score"] == ba["score"]
    for key in ("file_overlap", "symbol_overlap", "import_overlap", "shingle_similarity", "entrypoint_overlap"):
        assert 0.0 <= ab[key] <= 1.0
        assert ab[key] == ba[key]
        assert ab["components"][key] == ab[key]


@settings(max_examples=50)
@given(
    secret=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
        min_size=12,
        max_size=36,
    ),
    env_var=st.sampled_from(["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN", "GEMINI_API_KEY", "CUSTOM_APP_KEY"]),
)
def test_prop_api_key_never_leaks_secret_literals(secret, env_var):
    code = f'import os\nval = os.getenv("{env_var}", "sk-{secret}")\ndef demo(): return bool(val)\n'
    res = doctor.diagnose_project([{"path": "api.py", "content": code}])
    payload = json.dumps(res)
    assert f"sk-{secret}" not in payload
    assert any(r["env_var"] == env_var for r in res["api_requirements"])


@settings(max_examples=50)
@given(
    src=st.text(min_size=0, max_size=300),
    filename=st.sampled_from(["app.py", "notebook.ipynb", "README.md"]),
)
def test_prop_diagnose_never_crashes_and_is_deterministic_json(src, filename):
    files = [{"path": filename, "content": src}]
    r1 = doctor.diagnose_project(files)
    r2 = doctor.diagnose_project(files)
    assert r1 == r2
    assert r1["status"] in ("ready", "warnings", "needs_attention")
    assert r1["engine"]["recommended"] in ("browser", "server")
    assert isinstance(r1["engine"]["eligible_browser"], bool)
    assert (r1["engine"]["recommended"] == "browser") == r1["engine"]["eligible_browser"]
    # Must always be JSON-serializable
    json.dumps(r1)
