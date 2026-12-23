# Detector fine-tuning

The reasoning stack (retrieval, grounding, severity) is fully evaluated, and the
detector is fine-tuned and measured across all ten dataset classes: **mAP50
0.826**, helmet AP50 **0.903**, mask AP50 **0.924**, vest AP50 **0.908**,
person AP50 **0.839** (YOLO11s, 60 epochs, 640 px, one Kaggle T4). All ten
classes are mapped into ClearCite's canonical labels, so the shipped weights and
`models/label_map.json` already exercise helmet, vest, face-covering, zone,
cone, machinery and vehicle rules with no retraining required.

This folder contains the self-contained Kaggle notebook that produced it, plus
the run's artifacts. The notebook exports:

| Artifact | Purpose |
|---|---|
| `vigil-ppe-yolo11s.pt` | weights → `VIGIL_YOLO_MODEL` |
| `label_map.json` | dataset class names → ClearCite canonical labels → `VIGIL_YOLO_LABEL_MAP` |
| `vigil_metrics.json` | overall + per-class AP50, for the README table |

## 1. Dataset

Use **[Construction Site Safety Image Dataset (Roboflow)](https://www.kaggle.com/datasets/snehilsanyal/construction-site-safety-image-dataset-roboflow)**,
attached directly from Kaggle Datasets.

| | |
|---|---|
| Images | 2,801 |
| Size | 0.23 GB |
| Classes | `Hardhat`, `Mask`, `NO-Hardhat`, `NO-Mask`, `NO-Safety Vest`, `Person`, `Safety Cone`, `Safety Vest`, `machinery`, `vehicle` |
| Layout | Roboflow YOLO: `train/`, `valid/`, `test/`, `data.yaml` |
| License | CC BY 4.0 |

It is the right fit for three reasons:

1. It has all ten classes ClearCite consumes: `Person`, `Hardhat`, `Mask`,
   `Safety Vest`, `Safety Cone`, `machinery`, `vehicle`, plus the explicit
   negatives `NO-Hardhat`, `NO-Mask` and `NO-Safety Vest`. The notebook's alias
   table maps every one of them into ClearCite's canonical labels (`hardhat → helmet`,
   `safety vest → vest`, `NO-Hardhat → no_helmet`, `NO-Mask → no_mask`, …).
2. The `NO-*` classes are ground-truth negatives. They are mapped too, so the
   rule engine can use explicit negative evidence instead of inferring missing
   PPE from box geometry alone.
3. Roboflow layout is what the notebook already discovers and normalises.

Small dataset, so expect modest AP50 — that is fine, the point is to prove the
pipeline end to end. Do **not** use the 174-image `helmet`/`Vest` sets on
Roboflow Universe: no `person` class, so the relational rule cannot run.

**Upgrade path:** [SH17](https://www.kaggle.com/datasets/mugheesahmad/sh17-dataset-for-ppe-detection)
(8,099 images, 17 classes, `Person`/`Helmet`/`Safety-vest`, CC BY-NC-SA). Better
diversity, but 14 GB, non-commercial, and its flat `images/` + `train_files.txt`
layout needs extra notebook work. Only move to it if the first model is too weak.

## 2. Run it on Kaggle

1. **Create → Notebook** on Kaggle.
2. **File → Import Notebook** → upload `kaggle_ppe_finetune.ipynb`.
3. **Add Input → Datasets** → search **"Construction Site Safety Image Dataset Roboflow"**
   → add `snehilsanyal/construction-site-safety-image-dataset-roboflow`.
4. **Settings → Accelerator → GPU T4 x2** (the notebook uses one GPU on purpose;
   DDP on Kaggle restarts too often to be worth it). **Internet on** for the
   `pip install ultralytics` cell.
5. **Run All**.

Runtime: roughly **1.5–2.5 hours** for 60 epochs on 2,801 images with a T4.
Free tier gives 30 GPU-hours per week.

If several `data.yaml` files are attached, the notebook picks the first one —
override `DATASET_YAML` in cell 2.

## 3. Result

The run (seed 0) produced `vigil_metrics.json`:

```json
{
  "metrics": {
    "mAP50": 0.8261,
    "mAP50_95": 0.5408,
    "precision": 0.8973,
    "recall": 0.7663,
    "per_class_AP50": {
      "Hardhat": 0.9027,
      "Mask": 0.9235,
      "NO-Hardhat": 0.7398,
      "NO-Mask": 0.6728,
      "NO-Safety Vest": 0.7926,
      "Person": 0.8388,
      "Safety Cone": 0.9029,
      "Safety Vest": 0.9075,
      "machinery": 0.9275,
      "vehicle": 0.6529
    }
  }
}
```

Measured on the **validation** split (114 images, 593 boxes). That split also
drove best-checkpoint selection, so it is an optimistic estimate; the 82-image
**test** split was never used.

Read **per-class AP50 for `helmet`, `mask`, `vest` and `person`**, not just the
overall number. Helmet (0.903), mask (0.924) and vest (0.908) are strong because
they are high-contrast objects. The weak classes are `vehicle` (0.653),
`NO-Mask` (0.673) and `NO-Hardhat` (0.740) — rare, small, and visually ambiguous
at 640 px. Recall (0.766) is the number to watch for a safety system: a missed
person is worse than a spurious helmet box.

## 4. Wire it into ClearCite

```bash
mkdir -p models
# download the three artifacts from the notebook Output panel
mv ~/Downloads/vigil-ppe-yolo11s.pt models/
mv ~/Downloads/label_map.json models/

export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json
uv sync --extra vision
uv run vigil detect path/to/frame.jpg
uv run vigil analyze data/samples/north-03-hazard.json   # recorded observations, no torch
```

`label_map.json` maps all ten dataset class names onto the canonical names the
rule engine understands. Keys are case-sensitive and must match the model
exactly:

```json
{
  "Hardhat": "helmet",
  "Mask": "mask",
  "NO-Hardhat": "no_helmet",
  "NO-Mask": "no_mask",
  "NO-Safety Vest": "no_vest",
  "Person": "person",
  "Safety Cone": "cone",
  "Safety Vest": "vest",
  "machinery": "machinery",
  "vehicle": "vehicle"
}
```

The `NO-*` classes stay mapped as `no_helmet`, `no_vest` and `no_mask` so the
rule engine can weigh explicit negative detections alongside the geometric rule
in `vision/events.py`. The `cone`, `machinery` and `vehicle` classes feed the
restricted-zone and pedestrian/plant proximity rules.

If you change the alias table or label map, rerun the notebook's export cell and
copy `label_map.json` back to `models/`; the existing shipped weights already
cover all ten classes, so retraining is only needed to improve accuracy or move
to a new site/dataset.

## 5. Reproducing this run

| setting | value |
|---|---|
| base model | `yolo11s.pt` |
| epochs | 60 (early-stop patience 15) |
| image size | 640 |
| batch | 32, single T4 (`device=0`) |
| optimizer | auto, cosine schedule, seed 0 |
| augmentation | HSV jitter, horizontal flip, mosaic (closed for the last 10 epochs) |

The 2,605 / 114 / 82 split comes from the Roboflow export. Checkpoint selection
uses the 114-image validation split; the 82-image test split is untouched. A
second run will not match these numbers exactly (hardware and library versions
differ), but should land within a point or two of mAP50 0.83.

The artifacts from this run are in `kaggle outputs/` (weights, `label_map.json`,
`vigil_metrics.json`) and copied into `models/` for local inference. Weights are
gitignored and belong in a release, not in git.

## Honest caveats

- **Small-object recall is the real problem.** Helmets are a few dozen pixels in
  a 1080p frame. Downscaling to 640 for training loses them. Recall here is
  0.766; the fix is `imgsz=960`, tiling, or more close-up frames — not a bigger
  headline mAP.
- **Class imbalance is severe.** Thousands of `person` boxes, hundreds of
  `helmet`, tens of `vest`. `ultralytics` does not reweight by default, which is
  visible in the weak `NO-*` APs.
- **The validation split is only as good as the dataset.** Roboflow exports are
  usually split by image, but near-duplicate frames can leak across splits and
  inflate mAP. The 0.826 was measured on `valid`, which also selected the
  checkpoint.
- **COCO `person` ≠ site worker.** A model fine-tuned on one site's camera angle
  will not transfer to another site. That is a deployment finding, not a bug.
