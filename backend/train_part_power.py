"""Build and evaluate a part-level power classifier using the Dec 23 trial.

Labels come from successful parameter-send log timestamps, with a transition
exclusion of 40 seconds. No guessed image labels or random adjacent-layer split.
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path

import cv2
import joblib
import numpy as np
from sklearn.ensemble import RandomForestClassifier, ExtraTreesClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score, confusion_matrix, classification_report
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

from image_demo import rectify, obstructed_or_scanning
from slm_control.native_acquisition import LayerTrigger
from slm_control.part_diagnosis import all_part_features, part_vector, PART_BOXES

ROOT = Path("F:/test")
OUT = Path(__file__).resolve().parent / "inference_models" / "slm-part-power"
RUNS = ("vibration_recording_20261223_162711_509569", "vibration_recording_20261223_170422_970677")
LABELS = ["normal", "HEW", "LEL"]
# The first four physical blocks were changed in order. The bottom four stayed at 120 W.
COMMANDS = {
    0: [("2026-12-23T16:52:48.836", 130), ("2026-12-23T17:14:10.902", 100)],
    1: [("2026-12-23T16:53:05.832", 130), ("2026-12-23T17:14:19.449", 100)],
    2: [("2026-12-23T16:53:16.510", 130), ("2026-12-23T17:14:27.480", 100)],
    3: [("2026-12-23T16:53:30.296", 130), ("2026-12-23T17:14:36.908", 100)],
}
TRANSITION_S = 40


def timestamp(value):
    return datetime.fromisoformat(value)


def power_label(time, part):
    power = 120
    for change, target in COMMANDS[part]:
        elapsed = (time - timestamp(change)).total_seconds()
        if elapsed < 0:
            break
        if elapsed < TRANSITION_S:
            return None
        power = target
    return {120: "normal", 130: "HEW", 100: "LEL"}[power]


def vibration_start_times(folder):
    trigger = LayerTrigger(.5, True, 3)
    start = None
    events = []
    with (folder/"csv_data/vibration_data.csv").open(encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            time = timestamp(row["timestamp"])
            if start is None:
                start = time
            if trigger.update(float(row["magnitude"]), (time-start).total_seconds()) == "after":
                events.append(time)
    return events


def extract():
    samples = []
    excluded = {}
    for run in RUNS:
        folder = ROOT/run
        document = json.loads((folder/"images/CH1/output/calibration_points.json").read_text(encoding="utf-8-sig"))
        true_starts = vibration_start_times(folder)
        with (folder/"groups.jsonl").open(encoding="utf-8") as stream:
            captures = [json.loads(line) for line in stream if line.strip()]
        excluded[run] = {"phase": 0, "transition": 0, "obstruction": 0}
        for capture in captures:
            if capture["phase"] != "after":
                continue
            time = timestamp(capture["trigger_time"])
            if not true_starts or min(abs((time-t).total_seconds()) for t in true_starts) > .25:
                excluded[run]["phase"] += 1
                continue
            labels = [power_label(time, part) for part in range(4)]
            # Exclude transition layers, then keep whole layer groups together.
            if None in labels or len(set(labels)) != 1:
                excluded[run]["transition"] += 1
                continue
            images = [rectify(cv2.imdecode(np.fromfile(capture["paths"][i], np.uint8), cv2.IMREAD_COLOR),
                              "CH"+str(i+1), document) for i in range(2)]
            if obstructed_or_scanning(cv2.cvtColor(images[0], cv2.COLOR_BGR2GRAY)):
                excluded[run]["obstruction"] += 1
                continue
            features = all_part_features(images)
            samples.append((run, capture["layer"], time.isoformat(), labels[0], features, capture["paths"]))
    print("EXCLUDED", excluded, flush=True)
    return samples, excluded


def split_by_class(samples, fraction=.30):
    train, test = [], []
    for label in LABELS:
        indices = [i for i, sample in enumerate(samples) if sample[3] == label]
        boundary = max(1, len(indices)-max(1, round(fraction*len(indices))))
        train.extend(indices[:boundary])
        test.extend(indices[boundary:])
    return train, test


def vectors(samples, indices, mode, parts=(0, 1, 2, 3)):
    x = np.asarray([part_vector(samples[i][4], part, mode) for i in indices for part in parts])
    y = np.asarray([samples[i][3] for i in indices for part in parts])
    return x, y


def candidates():
    return {
        "logistic": lambda: make_pipeline(StandardScaler(), LogisticRegression(C=.3, max_iter=2000, class_weight="balanced")),
        "svm": lambda: make_pipeline(StandardScaler(), SVC(C=2, probability=True, class_weight="balanced", random_state=42)),
        "forest": lambda: RandomForestClassifier(n_estimators=240, min_samples_leaf=5, class_weight="balanced", random_state=42, n_jobs=4),
        "extra_trees": lambda: ExtraTreesClassifier(n_estimators=240, min_samples_leaf=5, class_weight="balanced", random_state=42, n_jobs=4),
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    samples, excluded = extract()
    counts = {label: sum(s[3] == label for s in samples) for label in LABELS}
    print("VALID LAYERS", counts, flush=True)
    train, test = split_by_class(samples)
    print("TRAIN", {label: sum(samples[i][3] == label for i in train) for label in LABELS}, flush=True)
    print("TEST", {label: sum(samples[i][3] == label for i in test) for label in LABELS}, flush=True)
    # Four blocked folds on training layers only, preserving all parts in one fold.
    folds = [[] for _ in range(4)]
    for label in LABELS:
        group = [i for i in train if samples[i][3] == label]
        for j, block in enumerate(np.array_split(group, 4)):
            folds[j].extend(block.tolist())
    scores = []
    for mode in ("relative", "full", "absolute"):
        for name, factory in candidates().items():
            fold_score = []
            for validation in folds:
                inner_train = [i for i in train if i not in validation]
                x, y = vectors(samples, inner_train, mode)
                v, truth = vectors(samples, validation, mode, (0,))
                model = factory()
                model.fit(x, y)
                fold_score.append(balanced_accuracy_score(truth, model.predict(v)))
            score = float(np.mean(fold_score))
            scores.append((score, mode, name))
            print("CV", mode, name, round(score, 4), [round(s, 3) for s in fold_score], flush=True)
    cv_score, mode, name = max(scores)
    model = candidates()[name]()
    x, y = vectors(samples, train, mode)
    model.fit(x, y)
    evaluation, truth = vectors(samples, test, mode, (0,))
    predictions = model.predict(evaluation)
    probabilities = model.predict_proba(evaluation)
    accuracy = balanced_accuracy_score(truth, predictions)
    matrix = confusion_matrix(truth, predictions, labels=LABELS)
    report = classification_report(truth, predictions, labels=LABELS, output_dict=True, zero_division=0)
    print("BEST",mode,name,"CV",cv_score,"TEST",accuracy,flush=True)
    print("CONFUSION",matrix.tolist(),flush=True)
    print(classification_report(truth,predictions,labels=LABELS,zero_division=0),flush=True)
    print("PROBABILITIES")
    for i, index in enumerate(test):
        run, layer, time, label, _, _ = samples[index]
        print(run[-13:],layer,time[11:],label,predictions[i],round(float(max(probabilities[i])),3))
    # Preserve the held-out model for tomorrow rather than training on the test layers.
    artifact = OUT/"model.joblib"
    joblib.dump(model, artifact)
    metadata = {
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        "model": name, "feature_mode": mode, "classes": list(model.classes_),
        "data_runs": list(RUNS), "target": "physical blocks 1--4, first block independently evaluated",
        "control_reference": "physical blocks 5--8; 120 W",
        "label_source": "successful HTTP power writes, 40 s transition exclusion",
        "commands": COMMANDS, "normal_power": 120, "part_boxes": PART_BOXES,
        "valid_layers": counts, "excluded": excluded, "blocked_cv_balanced_accuracy": cv_score,
        "holdout_balanced_accuracy": float(accuracy), "holdout_confusion_labels": LABELS,
        "holdout_confusion_matrix": matrix.tolist(), "report": report,
        "train_layers": [list(samples[i][:4]) for i in train],
        "test_layers": [list(samples[i][:4]) for i in test],
    }
    (OUT/"model_metadata.json").write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding="utf-8")
    print("ARTIFACT", artifact, flush=True)


if __name__ == "__main__":
    main()
