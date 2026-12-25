"""Property-based regression tests for every bug fixed across Vault's history."""

import ipaddress
import math
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import demo
import designer
import importer
import models
from importer import ImportProblem


# 1. Gemini XML layout parser: arbitrary valid specs, presets, options, accents, and fuzzed bad tags
@settings(max_examples=80)
@given(
    lo=st.integers(min_value=0, max_value=40),
    span=st.integers(min_value=2, max_value=100),
    step=st.integers(min_value=1, max_value=10),
    preset_offset=st.integers(min_value=-50, max_value=150),
    r=st.integers(0, 255),
    g=st.integers(0, 255),
    b=st.integers(0, 255),
)
def test_prop_gemini_slider_preset_and_accent_contrast(
    lo, span, step, preset_offset, r, g, b
):
    hi = lo + max(span, step)
    default_val = lo + (hi - lo) // 2
    preset_val = lo + preset_offset
    accent = f"#{r:02x}{g:02x}{b:02x}"
    spec = {
        "fields": [
            {
                "name": "amount",
                "label": "Amount",
                "value": default_val,
                "type": "number",
                "min": -1000,
                "max": 1000,
            }
        ]
    }
    xml = (
        f'<page intro="Test" accent="{accent}">'
        f'<panel><field name="amount" label="Amount" min="{lo}" max="{hi}" step="{step}"/>'
        f'<preset name="amount" value="{preset_val}" label="Try"/>'
        f'<run label="Go"/><results/></panel></page>'
    )
    if lo <= preset_val <= hi:
        layout = designer.parse_page(xml, spec)
        # Accent must ALWAYS meet WCAG AA >= 4.5:1 for button, light highlight, and dark highlight
        out_hex = layout["accent"]
        rgb = (int(out_hex[1:3], 16), int(out_hex[3:5], 16), int(out_hex[5:7], 16))
        assert (
            designer._contrast((255, 255, 255), designer._mix(rgb, 0.76, (12, 14, 20)))
            >= 4.5
        )
        assert (
            designer._contrast(designer._mix(rgb, 0.76, (21, 24, 31)), (255, 255, 255))
            >= 4.5
        )
        assert (
            designer._contrast(designer._mix(rgb, 0.44, (255, 255, 255)), (27, 29, 35))
            >= 4.5
        )
    else:
        # Bug regression: presets outside narrowed slider [lo, hi] MUST be rejected
        with pytest.raises(ValueError):
            designer.parse_page(xml, spec)


# 2. Gemini dropdown options graceful fallback when default omitted or count out of [2, 12]
@settings(max_examples=80)
@given(
    opts=st.lists(
        st.text(
            alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
            min_size=1,
            max_size=12,
        ),
        min_size=0,
        max_size=15,
    ),
    default_val=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
        min_size=1,
        max_size=12,
    ),
)
def test_prop_gemini_select_options_graceful(opts, default_val):
    spec = {
        "fields": [
            {"name": "mode", "label": "Mode", "value": default_val, "type": "text"}
        ]
    }
    raw_opts = "|".join(opts)
    xml = (
        f'<page><panel><field name="mode" label="Mode" options={quoteattr(raw_opts)}/>'
        f"<run/><results/></panel></page>"
    )
    layout = designer.parse_page(xml, spec)
    field_node = layout["children"][0]["children"][0]
    cleaned = [o.strip()[:80] for o in raw_opts.split("|") if o.strip()]
    if 2 <= len(cleaned) <= 12 and default_val in cleaned:
        assert field_node["options"] == cleaned
    else:
        assert "options" not in field_node


# 3. Malicious/unknown XML tags, XXE, and missing required slots are always rejected
@settings(max_examples=60)
@given(
    bad_tag=st.sampled_from(
        ["script", "iframe", "img", "a", "div", "svg", "style", "object", "form"]
    ),
    payload=st.text(max_size=40),
)
def test_prop_gemini_rejects_disallowed_tags_and_xxe(bad_tag, payload):
    spec = {"fields": []}
    with pytest.raises((ValueError, ET.ParseError)):
        designer.parse_page(
            f"<page><{bad_tag}>{escape(payload)}</{bad_tag}><run/><results/></page>",
            spec,
        )
    with pytest.raises(ValueError):
        designer.parse_page(
            "<!DOCTYPE foo [<!ENTITY xxe 'bad'>]><page><run/><results/></page>",
            spec,
        )


# 4. Path traversal & confinement property for model paths and uploaded files
@settings(max_examples=120)
@given(raw=st.text(min_size=0, max_size=80))
def test_prop_clean_relpath_strict_confinement(raw):
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        try:
            cleaned = models.clean_relpath(raw)
        except ImportProblem:
            return
        # If accepted, MUST be relative, no hidden parts, no '..', no control chars, strictly inside base
        assert not cleaned.startswith("/")
        assert ".." not in Path(cleaned).parts
        assert all(not part.startswith(".") for part in Path(cleaned).parts)
        assert all(ord(c) >= 32 for c in cleaned)
        resolved = models.cached_file(base, "proj1", cleaned)
        proj_root = models.project_model_dir(base, "proj1").resolve()
        assert proj_root in resolved.parents


# 5. SSRF IP classification property across arbitrary IPv4, IPv6, and IPv4-mapped IPv6
@settings(max_examples=200)
@given(
    addr=st.one_of(
        st.ip_addresses(v=4),
        st.ip_addresses(v=6),
        st.ip_addresses(v=4).map(lambda v4: ipaddress.IPv6Address("::ffff:" + str(v4))),
    )
)
def test_prop_ssrf_ip_classification_soundness(addr):
    effective = (
        addr.ipv4_mapped
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None
        else addr
    )
    expected_public = effective.is_global and not (
        effective.is_private
        or effective.is_loopback
        or effective.is_link_local
        or effective.is_multicast
        or effective.is_reserved
        or effective.is_unspecified
    )
    assert models._is_public_ip(str(addr)) == expected_public


# 6. Model & notebook URL parser rejects non-HTTPS, credentials, and control characters
@settings(max_examples=100)
@given(
    scheme=st.sampled_from(["http", "ftp", "file", "javascript", "data", "gopher"]),
    host=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Nd")),
        min_size=1,
        max_size=20,
    ),
)
def test_prop_urls_reject_non_https(scheme, host):
    url = f"{scheme}://{host}.example/file.onnx"
    with pytest.raises(ImportProblem):
        models.normalize_model_url(url)
    with pytest.raises(ImportProblem):
        importer.remote_url(url)


# 7. Credential leak detector always rejects embedded API keys / private keys
@settings(max_examples=40)
@given(
    kind=st.sampled_from(["aiza", "sk", "pem", "assign"]),
    suffix=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
        min_size=32,
        max_size=40,
    ),
)
def test_prop_credential_leak_always_blocked(kind, suffix):
    if kind == "aiza":
        snippet = f'token = "AIza{suffix}"\n'
    elif kind == "sk":
        snippet = f'token = "sk-{suffix}"\n'
    elif kind == "pem":
        snippet = f"-----BEGIN RSA PRIVATE KEY-----\n{suffix}\n"
    else:
        snippet = f'api_key = "{suffix[:12]}"\n'
    with pytest.raises(ImportProblem):
        importer.analyze_bundle([("main.py", snippet.encode())])


# 8. Integer slider rejects non-integer floats, NaN, Inf, booleans, and out-of-range numbers
@settings(max_examples=100)
@given(
    val=st.one_of(
        st.floats(allow_nan=True, allow_infinity=True),
        st.integers(min_value=-100, max_value=100),
        st.booleans(),
        st.text(max_size=10),
    )
)
def test_prop_integer_slider_strict_validation(val):
    files = [{"path": "a.py", "text": "n_clusters = 3\nprint(n_clusters)\n"}]
    spec = demo.form_for(files)
    is_valid_int = (type(val) is int and 2 <= val <= 10) or (
        type(val) is float
        and math.isfinite(val)
        and val.is_integer()
        and 2 <= val <= 10
    )
    if not is_valid_int:
        with pytest.raises(ImportProblem):
            demo.run(files, spec, {"n_clusters": val}, {})


# 9. Determinism classifier never marks stochastic or time-dependent code as cacheable
@settings(max_examples=40)
@given(
    imp=st.sampled_from(
        [
            "import time\nprint(time.time())",
            "import datetime\nprint(datetime.datetime.now())",
            "import secrets\nprint(secrets.token_hex(4))",
            "import uuid\nprint(uuid.uuid4())",
            "import random\nprint(random.random())",
            "import os\nprint(os.urandom(4))",
        ]
    )
)
def test_prop_nondeterministic_code_never_cached(imp):
    assert demo.is_deterministic([imp]) is False


def test_prop_seeded_random_and_pure_code_cacheable():
    assert (
        demo.is_deterministic(
            ["import random\nrandom.seed(42)\nprint(random.random())"]
        )
        is True
    )
    assert demo.is_deterministic(["def demo(x=2):\n    return x * 3"]) is True
