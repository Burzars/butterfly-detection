# Передача результатов от участника №4

Нужны **Grounding DINO tiny** и **OWLv2 base**, последовательно запущенные на всём `data/manifest.json`. Все взрослые дневные и ночные бабочки — один класс. В модель передаются изображение и общий текстовый запрос; категории iNaturalist и golden set в inference не используются.

Для каждой модели передайте JSONL и JSON с настройками. Имена и `photo_id` сверяйте с manifest. Внутренний `image_id` — служебный номер, его нельзя использовать вместо выданного `photo_id`.

## JSONL

Одна строка на фотографию, включая пустые. Расширение формата задания для экспериментов и времени:

```json
{"photo_id": 123, "boxes": [{"left": 0.1, "top": 0.2, "width": 0.3, "height": 0.4, "score": 0.87}], "error": null, "time_sec": 0.42, "model_s": 0.31}
{"photo_id": 124, "boxes": [], "error": null, "time_sec": 0.39, "model_s": 0.29}
```

Числа выше — только пример структуры, не результат измерений. Публичное время передаётся в `time_sec`; старое `elapsed_s` также поддерживается. При наличии обоих значения должны совпадать. Техническая ошибка: `{"photo_id":124,"boxes":null,"error":"load failed","time_sec":0.39}`. Ошибки сохраняются, но блокируют оценку.

`score`, `time_sec`, `model_s` необязательны, но без времени нельзя сравнить скорость, а без настоящих score нельзя исследовать confidence threshold. Сохраняйте confidence модели, а не оценку человека. Если результаты уже отфильтрованы, обязательно укажите порог в metadata. Для офлайн-подбора порога сохраните достаточно слабых предсказаний и исходный минимальный порог.

Координаты должны относиться к исходному кадру **после EXIF-поворота**, а не к тензору после resize/padding. Пример перевода `xyxy` в формат задания:

```python
from butterfly_pipeline.formats import to_normalized

# image — строка из manifest; box — xyxy в пикселях исходного кадра.
output_box = to_normalized(box, image)
output_box["score"] = float(confidence)
```

Ошибка загрузки/генерации: `error` со строкой причины. Такие результаты можно импортировать для сохранения, но сравнение и экспорт потребуют исправленного автоматического запуска. Пропущенные строки никогда не считаются пустыми ответами.

## Metadata

Сохраните реальные значения. Пример структуры `grounding_dino.metadata.json`:

```json
{
  "revision": "EXACT_WEIGHT_COMMIT_SHA",
  "prompt": "butterfly. moth.",
  "preprocessing": {"resize": "DESCRIBE_ACTUAL_RULE", "exif_transpose": true},
  "postprocessing": {"box_threshold": 0.1, "text_threshold": 0.1, "nms_iou": 1.0, "target_class": "adult butterfly or moth"},
  "runtime": {
    "device": "mps",
    "platform": "VALUE_FROM_platform.platform()",
    "torch": "ACTUAL_VERSION",
    "transformers": "ACTUAL_VERSION",
    "timing_scope": "image_io+preprocess+inference+postprocess; excludes load,warmup,result_write"
  },
  "load_s": null,
  "warmup_s": null
}
```

Для OWLv2 укажите фактический checkpoint base, точные запросы, порог score, resize и NMS. Значения порогов в примере не являются рекомендацией или зафиксированной конфигурацией модели участника №4. Порядок запросов и объединение результатов двух запросов тоже входят в postprocessing.

Время измеряйте после загрузки модели и прогрева. Перед началом и после конца работы с GPU вызывайте `torch.mps.synchronize()` на MPS. `elapsed_s` включает чтение и preprocessing, генерацию/forward и postprocessing, но не сохранение JSONL. Загрузку весов и прогрев запишите отдельно. На другом компьютере сравнение качества допустимо; вывод о скорости потребует оговорки.

## Ручной импорт и сравнение

```bash
python -m butterfly_pipeline import --manifest data/manifest.json \
  --input data/external/grounding_dino.jsonl --run outputs/grounding_dino \
  --role grounding_dino --model IDEA-Research/grounding-dino-tiny \
  --metadata data/external/grounding_dino.metadata.json

python -m butterfly_pipeline import --manifest data/manifest.json \
  --input data/external/owlv2.jsonl --run outputs/owlv2 \
  --role owlv2 --model google/owlv2-base-patch16-ensemble \
  --metadata data/external/owlv2.metadata.json

python -m butterfly_pipeline compare --manifest data/manifest.json \
  --gold data/annotations/golden.jsonl \
  --run qwen_raw=outputs/qwen_raw --run qwen_nms095=outputs/qwen_nms095 \
  --run grounding_dino=outputs/grounding_dino --run owlv2=outputs/owlv2 \
  --out outputs/comparison
```

Не импортируйте заново поверх существующего запуска. Для обновлённых результатов используйте новый каталог и новое имя в `compare`: это сохранит историю экспериментов.

Если победит внешний детектор, участник №4 должен воспроизвести **его выбранные настройки** на экзаменационном наборе. NMS/threshold-вариант тоже входит в выбранную конфигурацию. Перед финальным `export` импортируйте экзаменационные ответы с отдельным `data/exam_manifest.json`.
