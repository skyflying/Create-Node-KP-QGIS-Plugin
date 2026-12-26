"""Build the installable ZIP in dist/."""
import configparser
import pathlib
import re
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
KEEP = ["*.py", "metadata.txt", "LICENSE", "README.md", "CHANGELOG.md", "core/*.py", "infra/*.py", "report/*.py", "ui/*.py", "icons/*"]

cp = configparser.ConfigParser(interpolation=None)
cp.read(ROOT / "metadata.txt", encoding="utf-8")
dev = re.search(r"^DEV_BUILD = True", (ROOT / "compat.py").read_text(encoding="utf-8"), re.M)
out = ROOT / "dist" / f"line_node_processor-{cp['general']['version']}{'-dev' if dev else ''}.zip"
out.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for pattern in KEEP:
        for f in sorted(ROOT.glob(pattern)):
            z.write(f, pathlib.PurePosixPath("line_node_processor") / f.relative_to(ROOT).as_posix())
print(out)
