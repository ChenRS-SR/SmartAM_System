"""Portable archives for the two SLM validation sequences."""
from pathlib import Path
from threading import Lock
from zipfile import ZipFile, ZIP_DEFLATED
import hashlib
import json

HERE = Path(__file__).resolve().parent
VALIDATION_ROOT = HERE / "data" / "slm_power_validation"
PACKAGE_ROOT = HERE / "slm_validation_packages"
DATASETS = ("high-power", "low-power")
_restore_lock = Lock()


def _files(row):
    return [item["file"] for phase in row["phases"].values() for item in phase["files"].values()]


def _write_archive(name, folder, files):
    path = PACKAGE_ROOT / name
    with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
        for relative in files:
            archive.write(folder / relative, relative)
    if path.stat().st_size >= 50 * 1024 * 1024:
        raise RuntimeError(f"验证数据分包超过50 MiB：{path.name}")
    print(f"{path.name}: {path.stat().st_size / 1024**2:.1f} MiB")


def pack_validation_datasets():
    PACKAGE_ROOT.mkdir(exist_ok=True)
    manifests = {dataset: json.loads((VALIDATION_ROOT / dataset / "provenance.json").read_text(encoding="utf-8"))
                 for dataset in DATASETS}
    first, second = DATASETS
    normal = [row for row in manifests[first]["layers"] if row["power_w"] == 120]
    other = [row for row in manifests[second]["layers"] if row["power_w"] == 120]
    if [row["layer"] for row in normal] != [row["layer"] for row in other]:
        raise RuntimeError("两组正常层位置不一致")
    for a, b in zip(normal, other):
        if _files(a) != _files(b):
            raise RuntimeError("两组正常层文件名不一致")
        for relative in _files(a):
            if hashlib.sha256((VALIDATION_ROOT / first / relative).read_bytes()).digest() != hashlib.sha256((VALIDATION_ROOT / second / relative).read_bytes()).digest():
                raise RuntimeError(f"两组正常层图像内容不一致：{relative}")
    shared_archives = []
    for start in range(0, len(normal), 3):
        name = f"normal-{start//3+1:02d}.zip"
        _write_archive(name, VALIDATION_ROOT / first, [path for row in normal[start:start+3] for path in _files(row)])
        shared_archives.append(name)
    packages = {"shared": shared_archives, "datasets": {}}
    for dataset in DATASETS:
        name = f"{dataset}.zip"
        files = [path for row in manifests[dataset]["layers"] if row["power_w"] != 120 for path in _files(row)]
        files.extend(["images/CH1/output/calibration_points.json", "validation_results.json", "provenance.json"])
        _write_archive(name, VALIDATION_ROOT / dataset, files)
        packages["datasets"][dataset] = name
    (PACKAGE_ROOT / "packages.json").write_text(json.dumps(packages, indent=2), encoding="utf-8")


def packaged_dataset_available(dataset):
    if dataset not in DATASETS:
        return False
    try:
        index = json.loads((PACKAGE_ROOT / "packages.json").read_text(encoding="utf-8"))
        names = [*index["shared"], index["datasets"][dataset]]
        return all((PACKAGE_ROOT / name).is_file() for name in names)
    except (OSError, ValueError, KeyError):
        return False


def restore_validation_dataset(dataset):
    if dataset not in DATASETS:
        raise ValueError("未知验证数据集")
    folder = VALIDATION_ROOT / dataset
    with _restore_lock:
        if (folder / "provenance.json").is_file():
            return
        if not packaged_dataset_available(dataset):
            raise FileNotFoundError("验证数据压缩包缺失")
        index = json.loads((PACKAGE_ROOT / "packages.json").read_text(encoding="utf-8"))
        folder.mkdir(parents=True, exist_ok=True)
        for name in [*index["shared"], index["datasets"][dataset]]:
            with ZipFile(PACKAGE_ROOT / name) as archive:
                archive.extractall(folder)


if __name__ == "__main__":
    pack_validation_datasets()
