import importlib.util
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "package_frontend.py"
spec = importlib.util.spec_from_file_location("package_frontend", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_frontend_package_allowlist_and_no_overwrite(tmp_path):
    frontend = tmp_path / "frontend"
    for name in module.FILES:
        path = frontend / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test", encoding="utf-8")
    (frontend / ".env").write_text("do not ship", encoding="utf-8")
    output = tmp_path / "frontend.zip"
    module.package_frontend(frontend, output)
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == set(module.FILES)
        assert all("\\" not in name for name in archive.namelist())
    with pytest.raises(FileExistsError):
        module.package_frontend(frontend, output)


def test_frontend_package_requires_map_configuration(tmp_path):
    with pytest.raises(ValueError):
        module.package_frontend(tmp_path, tmp_path / "package.zip")
