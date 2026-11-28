# Предсказания

Ответы всех запусков на 400 фото датасета, включая неудачные варианты экспериментов. По ним считается лидерборд (`eval/leaderboard.md`).

| Файл | Модель и настройки | Откуда |
|---|---|---|
| `gdino_tiny__butterfly_moth_t0.25.jsonl` | Grounding DINO tiny, запрос `butterfly. moth.`, порог 0,25 (исходный), NMS 0,30 | `models/grounding_dino_outputs/` |
| `gdino_tiny__butterfly_moth_t0.45.jsonl` | то же, порог 0,45 (лучший) | то же |
| `owlv2_base__photo_of_t0.10.jsonl` | OWLv2 base, запросы `a photo of a butterfly` / `a photo of a moth`, порог 0,10 (исходный), NMS 0,30 | `models/owlv2_outputs/` |
| `owlv2_base__photo_of_t0.58.jsonl` | то же, порог 0,58 (лучший) | то же |
| `qwen3vl2b__detailed.jsonl` | Qwen3-VL-2B-Instruct, базовый промпт `detailed`, без NMS | `models/qwen/outputs/qwen_raw/` |
| `qwen3vl2b__detailed_nms0.95.jsonl` | то же + NMS 0,95 | `models/qwen/outputs/qwen_nms095/` |
| `qwen3vl2b__explicit_negatives_v1.jsonl` | Qwen3-VL-2B-Instruct, промпт `explicit_negatives_v1` — **итоговая конфигурация** | `models/qwen/outputs/qwen_explicit_negatives/` |

Все настройки — `models/README.md`.

- **Grounding DINO и OWLv2.** Рамки — ровно те, что выдал ноутбук: `predictions.jsonl` для лучшего порога и `baseline_predictions.jsonl` для исходного. Совпадение проверено по каждому фото. В эти файлы к рамкам добавлены `score`, а к фото — `time_sec`, оба поля взяты из `raw_predictions.jsonl` того же запуска. Любой порог выше исходного можно проверить без повторного запуска модели по файлу с исходным порогом, например `python eval/evaluate.py golden/golden.jsonl "predictions/owlv2_base__photo_of_t0.10.jsonl@score=0.58"` даёт ту же строку, что и файл с порогом 0,58. Все рамки модели (порог 0,10, без NMS) — в `raw_predictions.jsonl` запуска.
- **Qwen.** Копии `predictions_public.jsonl` из запусков без изменений. `score` = 1,0 — техническая константа: у Qwen нет оценки уверенности.

## Формат

Одна строка на фото:

```json
{"photo_id": 123, "boxes": [{"left": 0.1, "top": 0.25, "width": 0.3, "height": 0.5, "score": 0.83}], "error": null, "time_sec": 0.42}
```

- **Рамки в долях кадра, как в Контесте:** `left`, `top` — левый верхний угол, `width`, `height` — размеры (от 0 до 1). Если модель отдаёт пиксели или два угла, переводим в этот формат до сохранения.
- **`score` сохраняем.** По нему подбирается порог без повторного запуска модели. В файл для Контеста `score` и `time_sec` не попадают.
- **Пустой список и ошибка — разные вещи.** `"boxes": []` — модель обработала фото и бабочек не нашла. Если фото не загрузилось или модель упала, пишем `"boxes": null, "error": "причина"` и заносим случай в журнал ошибок. Подменять ошибку пустым списком нельзя.
- **`time_sec`** — время обработки одного фото: подготовка изображения, работа модели и обработка рамок, без загрузки весов и прогрева.

`errors.log` — журнал технических ошибок: фото, причина, повторная попытка и её результат. Во всех запусках ошибок на фото нет; там же описаны сбои запуска Qwen и повторные скачивания фото экзамена.
