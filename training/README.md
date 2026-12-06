# Detector fine-tuning

The reasoning stack (retrieval, grounding, severity) is fully evaluated. The one
number still missing is **detector mAP**, because the default `yolo11n.pt`
checkpoint is COCO-trained: it knows `person`, not `helmet`.

This folder contains a self-contained Kaggle notebook that produces:

| Artifact | Purpose |
|---|---|
| `vigil-ppe-yolo11s.pt` | weights → `VIGIL_YOLO_MODEL` |
| `label_map.json` | dataset class names → Vigil canonical classes → `VIGIL_YOLO_LABEL_MAP` |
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

1. It has `Person`, `Hardhat` and `Safety Vest` — the three classes Vigil needs.
   The notebook's alias table already maps them (`hardhat → helmet`,
   `safety vest → vest`), so no code changes.
2. `NO-Hardhat` / `NO-Safety Vest` are ground-truth negatives. They are ignored
   at inference, but they let us check whether the geometric rule (person box
   with no helmet box over the head) agrees with the annotators.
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

## 3. Read the output

`vigil_metrics.json` contains:

```json
{
  "metrics": {
    "mAP50": 0.0,
    "mAP50_95": 0.0,
    "precision": 0.0,
    "recall": 0.0,
    "per_class_AP50": { "person": 0.0, "helmet": 0.0, "vest": 0.0 }
  }
}
```

Report **per-class AP50 for `helmet` and `person`**, not just the overall number.
A model that scores 0.85 overall but 0.52 on helmets is not a safety model, and
saying so in an interview is worth more than the headline number.

## 4. Wire it into Vigil

```bash
mkdir -p models
# download the three artifacts from the notebook Output panel
mv ~/Downloads/vigil-ppe-yolo11s.pt models/
mv ~/Downloads/label_map.json models/

export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json
uv sync --extra vision
uv run vigil analyze data/samples/north-03-hazard.json
```

`label_map.json` maps whatever the dataset calls its classes onto the three names
the rule engine understands:

```json
{
  "hardhat": "helmet",
  "safety vest": "vest",
  "person": "person"
}
```

Unmapped classes are ignored at inference. The canonical alias sets live in
`src/vigil/vision/events.py`, so a dataset that already uses `helmet` / `vest` /
`person` needs no label map at all.

## 5. What to send back

Paste the contents of `vigil_metrics.json` (or upload it). The README's detector
row gets filled from it, with the caveat and the confusion matrix noted.

## Honest caveats

- **Small-object recall is the real problem.** Helmets are a few dozen pixels in
  a 1080p frame. Downscaling to 640 for training loses them. If AP50 for helmets
  is poor, retrain at `imgsz=960` or tile the frames — and say that in the writeup.
- **Class imbalance is severe.** Thousands of `person` boxes, hundreds of
  `helmet`, tens of `vest`. `ultralytics` does not reweight by default.
- **The validation split is only as good as the dataset.** Roboflow exports are
  usually split by image, but near-duplicate frames can leak across splits and
  inflate mAP. Say so if you cannot verify it.
- **COCO `person` ≠ site worker.** A model fine-tuned on one site's camera angle
  will not transfer to another site. That is a deployment finding, not a bug.
