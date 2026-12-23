"""Assemble two explicitly spliced playback runs from held-out field captures."""
from datetime import datetime
import json
from pathlib import Path
import shutil

ROOT = Path("F:/test")
HERE = Path(__file__).resolve().parent
OUT = HERE / "data" / "slm_power_validation"
MODEL = HERE / "inference_models" / "slm-part-power" / "model_metadata.json"
CHANNELS = ("CH1", "CH2", "CH3_Raw")


def build():
    metadata = json.loads(MODEL.read_text(encoding="utf-8"))
    groups = {}
    for run in metadata["data_runs"]:
        captures = (ROOT / run / "groups.jsonl").read_text(encoding="utf-8").splitlines()
        groups[run] = {(group["layer"], group["phase"]): group for group in map(json.loads, captures)}

    samples = {label: [] for label in ("normal", "HEW", "LEL")}
    for run, layer, _, label in metadata["test_layers"]:
        phases = {phase: groups[run].get((layer, phase)) for phase in ("after", "before")}
        if not all(phases.values()):
            continue
        gap = (datetime.fromisoformat(phases["before"]["trigger_time"]) -
               datetime.fromisoformat(phases["after"]["trigger_time"])).total_seconds()
        # A complete physical layer has a roughly 6 s recoating cycle. The
        # earlier recorder lost stage synchronization at layer 26.
        if 3 <= gap <= 12:
            samples[label].append((run, layer, phases))

    if len(samples["normal"]) < 7 or any(len(samples[label]) < 3 for label in ("HEW", "LEL")):
        raise RuntimeError("独立测试层的完整三通道图像不足")
    for scenario, label, power in (("high-power", "HEW", 130), ("low-power", "LEL", 100)):
        folder = OUT / scenario
        images = folder / "images"
        for channel in CHANNELS:
            (images / channel).mkdir(parents=True, exist_ok=True)
        output = images / "CH1" / "output"
        output.mkdir(exist_ok=True)
        sequence = [(sample, 120) for sample in samples["normal"][:5]]
        sequence += [(sample, power) for sample in samples[label][:3]]
        sequence += [(sample, 120) for sample in samples["normal"][5:7]]
        rows = []
        for index, ((run, source_layer, phases), target_power) in enumerate(sequence, 1):
            record = {"layer": index, "part_id": 0, "power_w": target_power, "source_run": run,
                      "source_layer": source_layer, "phases": {}}
            for phase, group in phases.items():
                timestamp = datetime.fromisoformat(group["trigger_time"])
                stamp = timestamp.strftime("%Y%m%d_%H%M%S_%f")[:-3]
                files = {}
                for channel, source in zip(CHANNELS, group["paths"]):
                    original = Path(source)
                    dest = images / channel / f"L{index:04d}_{phase}_{stamp}{original.suffix}"
                    shutil.copy2(original, dest)
                    files[channel] = {"file": dest.relative_to(folder).as_posix(), "original": str(original)}
                record["phases"][phase] = {"time": group["trigger_time"], "files": files}
            rows.append(record)
        calibration = ROOT / sequence[0][0][0] / "images" / "CH1" / "output" / "calibration_points.json"
        shutil.copy2(calibration, output / "calibration_points.json")
        manifest = {"dataset": scenario, "description": "真实历史图像拼接回放，未实际执行闭环调控",
                    "normal_power_w": 120, "reference_parts": [4, 5, 6, 7],
                    "split": "held-out layers from model_metadata.json; normal images shared by both runs",
                    "layers": rows}
        (folder / "provenance.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(scenario, [(row["layer"], row["power_w"], row["source_layer"]) for row in rows], flush=True)


if __name__ == "__main__":
    build()
