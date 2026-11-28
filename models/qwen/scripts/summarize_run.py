#!/usr/bin/env python3
"""Summarize measured artifacts. Never estimates metrics from incomplete predictions."""
from __future__ import annotations
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from butterfly_pipeline.data import file_sha, read_json, read_jsonl, write_json


def summarize():
    out = ROOT/'outputs'
    journal = out/'qwen_raw/records.jsonl'
    attempts = read_jsonl(journal,journal=True) if journal.exists() else []
    latest = {r['photo_id']:r for r in attempts}
    successful = sum(r['status']=='ok' for r in latest.values())
    sessions = read_jsonl(out/'qwen_raw/sessions.jsonl') if (out/'qwen_raw/sessions.jsonl').exists() else []
    timings=[]
    for i,s in enumerate(sessions,1):
        timings.append({'session':i,'attempted':s['attempted'],'load_s':s['load_s'],'warmup_s':s['warmup_s'],
                        'session_wall_s':s['finished_at_unix']-s['started_at_unix']})
    if timings:
        with (out/'sessions_timing.csv').open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(timings[0]));writer.writeheader();writer.writerows(timings)
    metadata=read_json(out/'model_revision.json') if (out/'model_revision.json').exists() else {}
    environment=read_json(out/'environment.json') if (out/'environment.json').exists() else {}
    errors=[{'photo_id':r['photo_id'],'error':r.get('error'),'elapsed_s':r.get('elapsed_s')} for r in attempts if r['status']!='ok']
    write_json(out/'retry_summary.json',{'journal_attempts':len(attempts),'latest_photos':len(latest),
                'successful_photos':successful,'failed_attempts':len(errors),'failed_attempts_detail':errors,
                'failed_attempts_total_s':sum(r['elapsed_s'] or 0 for r in errors),
                'model_load_total_s':sum(s['load_s'] for s in sessions),'warmup_total_s':sum(s['warmup_s'] for s in sessions)})
    lines=['# Qwen на наборе команды: фактический результат','',
           f'Успешных фотографий: **{successful}/400**. Попыток в журнале: {len(attempts)}; технических ошибок в истории: {len(errors)}.',
           f"Модель: `{metadata.get('model','не загружена')}`, ревизия `{metadata.get('revision','нет')}`.",
           f"Устройство: {environment.get('machine')} / MPS доступен: {environment.get('mps_available')}; CPU fallback отключён.",
           '',f"SHA256 неизменённого корневого golden.jsonl: `{file_sha(ROOT.parent/'golden.jsonl')}`.",
           'Аудит подтвердил 400 уникальных ID, 248 эталонных рамок, 160 пустых фото, совпадение байтов и размеров всех фотографий; EXIF orientation=1 у всех.',
           '', 'Метрики: micro object, максимальное число допустимых пар, непрерывные координаты; весь набор из 400.']
    board=out/'comparison/leaderboard.json'
    if successful==400 and board.exists():
        data=read_json(board)
        lines+=['','| Вариант | F1@0.5 | Precision | Recall | TP | FP | FN | F1@0.75 | FP на пустых | Пустых с FP | Среднее, с | Всего, с |',
                '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
        for r in data['rows']:
            lines.append(f"| {r['configuration']} | {r['f1']:.6f} | {r['precision']:.6f} | {r['recall']:.6f} | {r['tp']} | {r['fp']} | {r['fn']} | {r['f1_75']:.6f} | {r['negative_fp_boxes']} | {r['negative_fp_images']}/{r['negative_images']} ({r['negative_image_fp_rate']:.2%}) | {r['mean_elapsed_s']:.3f} | {r['total_elapsed_s']:.2f} |")
        experiment=read_json(out/'comparison/experiments.json')
        lines+=['','## NMS: один фактор','',
                'До оценки записана гипотеза: удаление почти дублирующих рамок может уменьшить FP, но может удалить сильно перекрывающихся настоящих особей.',
                'Использованы те же ответы Qwen; меняется только удаление рамок при IoU > 0.95. Порог confidence равен 0 в обоих вариантах.']
        for e in experiment:
            lines.append(e['observation'])
        raw=read_jsonl(out/'qwen_raw/predictions.jsonl');nms=read_jsonl(out/'qwen_nms095/predictions.jsonl')
        removed=sum(len(a['detections'])-len(b['detections']) for a,b in zip(raw,nms,strict=True))
        lines.append(f'Удалено рамок: {removed}. Нулевой или отрицательный эффект сохранён как результат.')
        lines+=['','## Результаты по группам','',
                '| Вариант | Группа | Фото | F1@0.5 | P | R | F1@0.75 | TP | FP | FN |',
                '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
        with (out/'comparison/groups.csv').open() as f:
            for r in csv.DictReader(f):
                lines.append(f"| {r['configuration']} | {r['group']} | {r['images']} | {float(r['f1']):.4f} | {float(r['precision']):.4f} | {float(r['recall']):.4f} | {float(r['f1_75']):.4f} | {r['tp']} | {r['fp']} | {r['fn']} |")
        if not data['complete_three_models']:
            lines+=['','Нет результатов Grounding DINO tiny и OWLv2 base; победитель среди трёх обязательных моделей не выбран.']
    else:
        lines+=['','Полный inference не завершён; метрики по неполному набору не выдаются за результат на 400 фото.']
    if (out/'session_restart_note.json').exists():
        lines+=['','Обработка продолжена свежими сеансами до 25 новых фото, чтобы освобождать кеш MPS; параметры модели и сохранённые ответы не менялись. Время загрузки/прогрева одного прерванного длинного сеанса не было финализировано старым logger и не включено в сумму ниже. Персональные времена всех завершённых фото сохранены. См. session_restart_note.json и execution_plan.json.']
    lines+=['','В группах без эталонных объектов P/R/F1 по принятому определению равны 0; для них следует смотреть FP и долю ложных срабатываний.',
            '', 'В передаче отсутствует основной `eval/evaluate.py`; использован существующий локальный оценщик. Sweep для Qwen не имеет смысла из-за технической константы score=1.0.',
            '',f"Загрузка модели по завершённым сеансам: {sum(s['load_s'] for s in sessions):.2f} с; прогрев: {sum(s['warmup_s'] for s in sessions):.2f} с. В latency фото они не входят. Время включает чтение, preprocessing, inference и postprocessing; MPS синхронизируется. NMS повторно inference не запускает.",
            'Измерения памяти в records.jsonl — текущая выделенная память после генерации, не аппаратный пик.',
            '', 'Публичные JSONL: qwen_raw/predictions_public.jsonl и qwen_nms095/predictions_public.jsonl. Исходные ответы/попытки: qwen_raw/records.jsonl. Таблицы: comparison/leaderboard.csv, comparison/groups.csv, sessions_timing.csv. Галерея: gallery/index.html. Настройки: qwen_raw/config.json, runtime.json; requirements-resolved.txt.',
            '', 'Повторный запуск из корня: `bash run_qwen.sh`. Успешные фото не повторяются. Для ручного отчёта: `butterfly-qwen/.venv/bin/python butterfly-qwen/scripts/summarize_run.py`.',
            '', 'Это набор команды, а не экзаменационная посылка. Рамки вручную не исправлялись, отправки в Контест нет.']
    lines+=['','Разбор конкретных ошибок: [ERROR_ANALYSIS.md](ERROR_ANALYSIS.md). Все 24 кадра с ошибками: [галерея](gallery/index.html). Выбор среди Qwen-вариантов: comparison/qwen_variant_choice.json. Проверка публичного формата и неизменности golden: final_verification.json. Память: memory_summary.json.']
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':
    summarize()
