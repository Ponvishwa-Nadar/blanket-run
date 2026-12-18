"""Build the Python 3.12 x86_64 Lambda ZIP from the locked production dependencies."""

import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as temp:
        temp_path = Path(temp)
        requirements = temp_path / "requirements.txt"
        with requirements.open("w", encoding="utf-8") as output:
            subprocess.run(["uv", "export", "--locked", "--no-dev", "--no-emit-project", "--format", "requirements-txt"], cwd=ROOT, stdout=output, check=True)
        target = temp_path / "package"
        subprocess.run(["uv", "pip", "install", "--no-deps", "--requirement", str(requirements), "--target", str(target), "--python-platform", "x86_64-manylinux2014", "--python-version", "3.12"], cwd=ROOT, check=True)
        output_dir = ROOT / "build"
        output_dir.mkdir(exist_ok=True)
        output_zip = output_dir / "backend.zip"
        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(target.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts and not path.name.endswith(".pyc"):
                    archive.write(path, path.relative_to(target).as_posix())
            for path in sorted((ROOT / "backend").glob("*.py")):
                if path.name != "seed.py":
                    archive.write(path, path.name)
        verification = temp_path / "verification"
        with zipfile.ZipFile(output_zip) as archive:
            archive.extractall(verification)
        check = (
            "import sys; sys.path.insert(0, sys.argv[1]); import api, boto3, botocore.session; "
            "s=botocore.session.get_session(); "
            "assert s.get_service_model('geo-places'); assert s.get_service_model('geo-routes'); "
            "print('Verified handler and V2 models with boto3', boto3.__version__)"
        )
        subprocess.run([sys.executable, "-I", "-c", check, str(verification)], cwd=temp_path, check=True)
        print(f"Built {output_zip} ({os.path.getsize(output_zip)} bytes)")


if __name__ == "__main__":
    main()
