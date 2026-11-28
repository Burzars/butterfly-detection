# Метрики

Скрипт метрик сравнивает файл предсказаний с `golden/golden.jsonl` так же, как Контест:
внутри фото — максимальное паросочетание рамок с IoU ≥ порога, TP/FP/FN суммируются по всем фото,
F1 = 2·TP / (2·TP + FP + FN).

Считаем: F1@0.5, precision, recall, F1@0.75, FP на фото без бабочек, число ошибок, время — на всём наборе и по группам.
Проверка скрипта: если подать эталон вместо предсказаний, должно получиться F1 = 1.

Файлы:

- `leaderboard.md` — итоговая таблица всех конфигураций (копия в корневом README);
- `results.md` — подробно по каждой конфигурации и по группам источников;
- `error_analysis.md` — разбор ошибок моделей на конкретных фото: почему у моделей разные precision и recall.

```bash
python eval/evaluate.py golden/golden.jsonl predictions/*.jsonl --by source_group --leaderboard eval/leaderboard.md
python eval/test_evaluate.py   # 20 тестов
```
