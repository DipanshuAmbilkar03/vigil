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

## 1. Pick a dataset

| Dataset | Classes | Notes |
|---|---|---|
| **Roboflow Universe — PPE detection** | person, helmet, vest, goggles, gloves… | Best fit. Search "PPE detection" on [universe.roboflow.com](https://universe.roboflow.com), export as **YOLOv11**, download the zip. ~2–5k images. |
| **SHWD** (Safety Helmet Wearing Dataset) | hat, person | Large and clean, but its `person` boxes are **head regions**, not full bodies. Vigil's relational rule needs full-body persons, so treat SHWD as a helmet-detection-only run. |
| Any Kaggle YOLO dataset | varies | `kaggle datasets list -s "ppe yolov8"` then attach it directly. |

You need a `person` class for the full pipeline. PPE boxes alone cannot answer
"is *this person* missing a helmet".

## 2. Run it on Kaggle

1. **Create → Notebook** on Kaggle.
2. **File → Import Notebook** → upload `kaggle_ppe_finetune.ipynb`.
3. **Add Input** → your dataset (Roboflow zip uploaded as a Kaggle dataset — the notebook unpacks it, or a
   public Kaggle dataset).
4. **Settings → Accelerator → GPU T4 x2** (the notebook uses one GPU on purpose;
   DDP on Kaggle restarts too often to be worth it).
5. **Run All**.

Runtime: roughly **1–3 hours** for 60 epochs on 2–5k images with a T4. Free tier
gives 30 GPU-hours per week.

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
