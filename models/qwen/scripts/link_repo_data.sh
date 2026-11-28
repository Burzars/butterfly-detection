#!/usr/bin/env bash
# Подключает данные репозитория туда, где их ищет код Qwen.
#
# Код Qwen перенесён из рабочей папки Михаила без изменений: SHA-256 файлов butterfly_pipeline/*.py
# и qwen_experiments.py записаны в выбранной конфигурации (outputs/qwen_selection.json), и при любом
# изменении кода повторный прогон экзамена откажется запускаться. Поэтому пути в коде не правим:
# код ищет данные рядом с пакетом, в models/, — этот скрипт кладёт туда ссылки на файлы репозитория.
# Созданные файлы в git не попадают (.gitignore в корне). Запускается сам из run_*.sh.
#
# Перед запуском скачать фото: python scripts/download_images.py  (→ data/images/, 400 фото со сверкой SHA-256)
set -euo pipefail
QWEN="$(cd "$(dirname "$0")/.." && pwd)"
MODELS="$(dirname "$QWEN")"
REPO="$(dirname "$MODELS")"

ln -sfn ../golden/golden.jsonl "$MODELS/golden.jsonl"
ln -sfn ../data/exam/dataset.jsonl "$MODELS/dataset.jsonl"
ln -sfn ../data/exam/submission-template.jsonl "$MODELS/submission-template.jsonl"

# Проверка данных ищет фото рядом со списком (поле file = final_dataset_400/<photo_id>.jpg),
# поэтому список копируется, а папка с фото подключается ссылкой.
mkdir -p "$MODELS/dataset_handoff_400"
cp "$REPO/data/sources_and_labels.jsonl" "$MODELS/dataset_handoff_400/sources_and_labels.jsonl"
ln -sfn ../../data/images "$MODELS/dataset_handoff_400/final_dataset_400"

if [[ ! -d "$REPO/data/images" ]]; then
  echo "Нет data/images/. Сначала из корня репозитория: python scripts/download_images.py" >&2
fi
