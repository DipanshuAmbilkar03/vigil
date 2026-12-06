# Model card — Vigil PPE detector

## Model details

| | |
|---|---|
| Base model | Ultralytics **YOLO11s** (detection) |
| Fine-tune | 60 epochs, 640 px, batch 32, single T4, seed 0 |
| Task | Object detection: person + PPE |
| Artifact | `vigil-ppe-yolo11s.pt` (19 MB), `label_map.json` |
| Trained | December 2026, Kaggle notebook `training/kaggle_ppe_finetune.ipynb` |
| Code license | MIT (repository); weights inherit the dataset's CC BY 4.0 attribution |

Vigil only consumes three classes: `Hardhat → helmet`, `Safety Vest → vest`,
`Person → person`. The dataset's `NO-Hardhat` and `NO-Safety Vest` classes are
ignored at inference; missing PPE is decided by the relational rule in
`src/vigil/vision/events.py` (does a helmet box overlap *this person's* head?).

## Intended use

- Assist a human reviewer by flagging workers who appear to lack a helmet or
  hi-vis vest in a construction-site image.
- Research/demo use in a portfolio project, with a human in the loop for every
  report.
- Images from fixed cameras with workers at a moderate distance, similar to the
  training distribution.

## Out of scope

- Identity recognition, face recognition, or employee scoring — deliberately
  excluded.
- Legal or regulatory determinations. The bundled policy corpus is synthetic.
- Autonomous enforcement: every report can require human review, and ungrounded
  reports are never presented as fact.
- Other domains (mining, electrical, road work) without re-validation.
- Video tracking or multi-camera identity; the released model is single-frame.

## Training data

[Construction Site Safety Image Dataset (Roboflow)](https://www.kaggle.com/datasets/snehilsanyal/construction-site-safety-image-dataset-roboflow),
2,801 images, 10 classes, CC BY 4.0.

| Split | Images | Boxes |
|---|---:|---:|
| train | 2,605 | — |
| validation | 114 | 593 |
| test | 82 | — |

The validation split selected the checkpoint, so it is not a clean holdout. The
test split was not used for tuning or checkpoint selection.

## Metrics

Measured on the 114-image validation split.

| Metric | Value |
|---|---:|
| mAP50 | **0.826** |
| mAP50-95 | 0.541 |
| Precision | 0.897 |
| Recall | 0.766 |

| Class | AP50 |
|---|---:|
| machinery | 0.928 |
| Mask | 0.924 |
| Safety Vest | 0.908 |
| Hardhat | 0.903 |
| Safety Cone | 0.903 |
| Person | 0.839 |
| NO-Safety Vest | 0.793 |
| NO-Hardhat | 0.740 |
| NO-Mask | 0.673 |
| vehicle | 0.653 |

The number that matters for the product is **helmet AP50 (0.903)** and
**recall (0.766)**: a missed worker is worse than a spurious helmet box.

## Limitations and failure modes

- **Small objects.** Helmets are a few dozen pixels in a 1080p frame; training at
  640 px loses them. Distant workers are the main false-negative source.
- **Domain shift.** One dataset's sites, cameras and lighting. Expect a drop on
  a new site without re-labelling.
- **Class imbalance.** `person` dominates; rare classes (`vehicle`, `NO-Mask`)
  score accordingly.
- **Occlusion and crowding.** Overlapping workers can attach a helmet to the
  wrong person; the geometric rule is intentionally simple.
- **No temporal information.** A single frame cannot distinguish "took the
  helmet off for a second" from "never wore one". Tracking is the next step.
- **Label noise.** The dataset contains occasional mismatches (e.g. a child in a
  chair labelled as a person). Metrics inherit that noise.

## Ethical and privacy considerations

- Frames are processed in memory; the API does not persist images. Only the
  structured event and the report are stored.
- The system does not identify individuals and should not be used to rank or
  discipline workers.
- False positives have a cost (unnecessary stops); false negatives have a
  different cost (missed hazard). The severity floor and human review are there
  to keep a model error from becoming an automatic enforcement action.
- Report every deployment's error rates per site; do not reuse these numbers as
  if they were measured there.

## Reproduction

See [`training/README.md`](../training/README.md). The Kaggle notebook exports
the weights, `label_map.json` and `vigil_metrics.json`. Attach the weights to a
GitHub release; do not commit them.
