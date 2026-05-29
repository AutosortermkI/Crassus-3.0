from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_runtime_dependency_manifests_are_tastytrade_only():
    manifests = [
        ROOT / "requirements.txt",
        ROOT / "requirements-dashboard.txt",
        ROOT / "function_app" / "requirements.txt",
    ]

    for manifest in manifests:
        text = manifest.read_text().lower()
        for package_name in ("al" + "paca", "ya" + "hoo", "yf" + "inance"):
            assert package_name not in text, f"{manifest} still requires {package_name}"


def test_runtime_source_has_only_tastytrade_broker_imports():
    runtime_dirs = [ROOT / "dashboard", ROOT / "function_app"]
    forbidden = (
        "from " + "al" + "paca",
        "import " + "al" + "paca",
        "from " + "ya" + "hoo_client",
        "import " + "ya" + "hoo_client",
    )

    for runtime_dir in runtime_dirs:
        for path in runtime_dir.rglob("*.py"):
            text = path.read_text().lower()
            for needle in forbidden:
                assert needle not in text, f"{path} still imports {needle}"
