"""Build an Amplify ZIP containing only the explicitly listed frontend files."""

import argparse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "index.html", "volunteer.html", "point.html", "shelter.html", "style.css",
    "js/api.js", "js/config.js", "js/map-config.js", "js/map.js",
    "js/volunteer.js", "js/point.js", "js/shelter.js",
)


def package_frontend(frontend, output):
    frontend = Path(frontend).resolve()
    output = Path(output).resolve()
    for name in FILES:
        path = frontend / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Required frontend file missing or symlinked: {name}")
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in FILES:
            archive.write(frontend / name, name)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(ROOT / "build" / "frontend.zip"))
    args = parser.parse_args()
    print(f"Created {package_frontend(ROOT / 'frontend', args.output)}")


if __name__ == "__main__":
    main()
