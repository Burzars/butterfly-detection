#!/usr/bin/env python3
"""One-factor prompt experiment and exact replay on a separate exam dataset.

The inference package is deliberately unchanged. Its existing prompt registry is
extended with a frozen base instruction, and its normal settings guards remain active.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT=Path(__file__).resolve().parent
os.environ.setdefault('HF_HOME',str(ROOT/'.cache/huggingface'))
os.environ.setdefault('PYTORCH_ENABLE_MPS_FALLBACK','0')
os.environ.setdefault('HF_HUB_OFFLINE','1')

from butterfly_pipeline.cli import build_parser
from butterfly_pipeline.data import (digest,file_sha,load_manifest,manifest_hash,prepare,read_json,
                                     read_jsonl,validate_predictions,write_json,write_jsonl)
from butterfly_pipeline.evaluation import compare,postprocess,qwen_spec
from butterfly_pipeline.formats import export_submission
from butterfly_pipeline.handoff import GOLD_SHA256,audit_handoff
from butterfly_pipeline.qwen import DEFAULT_MODEL,PROMPTS,build_prompt,doctor,run_inference
from butterfly_pipeline.visualize import visualize
from run_team import session_limits

PROMPT_NAME='explicit_negatives_v1'
INFERENCE_KEYS=('model','revision','family','device','dtype','attention','min_pixels','max_pixels',
                'max_new_tokens','nms_iou','seed','warmup')


def core_hash():
    return digest({p.name:file_sha(p) for p in sorted((ROOT/'butterfly_pipeline').glob('*.py'))})


def freeze_json(path,value):
    path=Path(path)
    if path.exists():
        if read_json(path)['frozen']!=value:
            raise ValueError(f'Changed frozen specification: {path}; use a new experiment directory')
    else:
        write_json(path,{'created_at_unix':time.time(),'frozen':value})
    return read_json(path)['frozen']


def variant_config(baseline,body):
    PROMPTS[PROMPT_NAME]=body
    result={**baseline,'prompt_name':PROMPT_NAME,'prompt':build_prompt(PROMPT_NAME,baseline['family'])}
    result.pop('signature',None)
    result['signature']=digest(result)
    return result


def frozen_args(config,manifest,run,*,prompt_base=None,limit=None):
    if config['code_sha256']!=core_hash():
        raise ValueError('Inference code changed since the selected run; restore the recorded source')
    name=config['prompt_name']
    old=PROMPTS.get(name)
    if prompt_base is not None:
        PROMPTS[name]=prompt_base
    try:
        actual=build_prompt(name,config['family'])
        if actual!=config['prompt']:
            raise ValueError('Frozen prompt text does not match selected configuration')
    except (KeyError,ValueError):
        if old is None: PROMPTS.pop(name,None)
        else: PROMPTS[name]=old
        raise ValueError('Frozen prompt cannot be reproduced exactly') from None
    args=build_parser().parse_args(['infer','--manifest',str(manifest),'--run',str(run),'--resume'])
    for key in INFERENCE_KEYS:
        setattr(args,key,config[key])
    args.prompt=name
    args.limit=limit
    return args


def worker(spec_path,limit):
    spec=read_json(spec_path)['frozen']
    manifest,_=load_manifest(spec['manifest'],verify=True)
    if manifest_hash(manifest)!=spec['manifest_hash']:
        raise ValueError('Worker manifest differs from frozen specification')
    args=frozen_args(spec['config'],spec['manifest'],spec['run'],prompt_base=spec['prompt_base'],limit=limit)
    return run_inference(args)


def completed_prefix(spec):
    manifest,_=load_manifest(spec['manifest'])
    journal=Path(spec['run'])/'records.jsonl'
    latest={r['file_name']:r for r in read_jsonl(journal,journal=True)} if journal.exists() else {}
    prefix=0
    for image in manifest['images']:
        if latest.get(image['file_name'],{}).get('status')!='ok': break
        prefix+=1
    return prefix


def run_batches(spec_path,*,pilot=False,chunk_size=25):
    spec=read_json(spec_path)['frozen']
    manifest,_=load_manifest(spec['manifest'])
    total=len(manifest['images'])
    run=Path(spec['run'])
    def execute(limit):
        command=[sys.executable,'-u',str(Path(__file__).resolve()),'worker','--spec',str(spec_path)]
        if limit is not None: command+=['--limit',str(limit)]
        for attempt in range(1,4):
            print(f'Session through {limit or total}/{total}; attempt {attempt}/3',flush=True)
            result=subprocess.run(command,cwd=ROOT)
            if result.returncode==0: return
            summary=run/'summary.json'
            if not summary.exists() or not read_json(summary).get('active_errors'):
                raise RuntimeError(f'Worker exited {result.returncode}; inspect console log')
        raise RuntimeError('Unresolved per-image errors after 3 attempts; results retained')
    pilot_file=run.parent/(run.name+'_pilot_validation.json')
    if pilot and not pilot_file.exists():
        execute(min(3,total))
        rows=validate_predictions(run/'predictions.jsonl',manifest,selected=manifest['images'][:3])
        write_json(pilot_file,{'technical_success':True,'photo_ids':[r['photo_id'] for r in manifest['images'][:3]],
                             'elapsed_s':[rows[r['file_name']]['elapsed_s'] for r in manifest['images'][:3]],
                             'prompt_sha256':digest(spec['config']['prompt'])})
    for limit in session_limits(total,chunk_size,completed_prefix(spec)):
        execute(limit)
    validate_predictions(run/'predictions.jsonl',manifest)


def export_exam(spec,selection,out,*,expected_count=400):
    source=Path(spec['run'])
    for index,step in enumerate(selection.get('postprocess_steps',[]),1):
        destination=source.parent/f'postprocess_{index}'
        postprocess(argparse.Namespace(manifest=spec['manifest'],source=source,run=destination,**step))
        source=destination
    return export_submission(argparse.Namespace(manifest=spec['manifest'],predictions=source/'predictions.jsonl',
                                                out=out,expected_count=expected_count))


def finish_experiment(manifest,gold,runs,out):
    out=Path(out)
    compare(argparse.Namespace(manifest=manifest,gold=gold,run=[f'{name}={path}' for name,path in runs.items()],
                               out=out/'comparison',partial=True))
    board=read_json(out/'comparison/leaderboard.json')
    baseline=next(r for r in board['rows'] if r['configuration']=='qwen_raw')
    variant=next(r for r in board['rows'] if r['configuration']=='qwen_explicit_negatives')
    fields=('f1','precision','recall','f1_75','tp','fp','fn','negative_fp_boxes','negative_fp_images','negative_image_fp_rate')
    delta={key:variant[key]-baseline[key] for key in fields}
    write_json(out/'prompt_experiment.json',{'factor':'prompt only','baseline':baseline,'variant':variant,
                'delta_variant_minus_baseline':delta,'selection_rule':'maximum F1@.5; exact ties retain baseline',
                'timing_note':'Baseline first72 used long sessions before memory repair; do not use speed to break a quality tie.'})
    # A Qwen-only selection never pretends the missing detector comparison is complete.
    winner=max(board['rows'],key=lambda r:(r['f1'],r['configuration']=='qwen_raw'))
    name=winner['configuration']; run=Path(runs[name]); config=read_json(run/'config.json')
    base,steps=qwen_spec(config)
    selection={'schema_version':1,'selection_scope':'Qwen configurations only; three-model selection pending',
               'configuration':name,'model_role':'qwen','f1_50':winner['f1'],'qwen_inference':base,
               'runtime':read_json(run/'runtime.json'),'postprocess_steps':steps,
               'custom_prompt':{'name':base['prompt_name'],'base_text':PROMPTS[base['prompt_name']],
                                'full_prompt':base['prompt']},
               'execution_driver_sha256':file_sha(__file__),'gold_sha256':file_sha(gold),
               'manifest_hash':board['manifest_hash'],'prediction_sha256':file_sha(run/'predictions_public.jsonl'),
               'overall_model_selection_complete':False}
    write_json(out/'qwen_selection.json',selection)
    if file_sha(gold)!=GOLD_SHA256 and len(load_manifest(manifest)[0]['images'])==400:
        raise ValueError('Authoritative golden changed')
    lines=['# Дополнительный опыт: явные исключения в промпте','',
           'Один фактор: текст. Веса, генерация, preprocessing, postprocessing и весь набор неизменны.',
           'Предварительная гипотеза и риск роста FN: plan.json. NMS disabled в обоих сравниваемых prompt-вариантах.',
           '', '| Вариант | F1@.5 | P | R | TP | FP | FN | F1@.75 | FP на пустых | Пустых с FP | с/фото |',
           '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in board['rows']:
        lines.append(f"| {r['configuration']} | {r['f1']:.6f} | {r['precision']:.6f} | {r['recall']:.6f} | {r['tp']} | {r['fp']} | {r['fn']} | {r['f1_75']:.6f} | {r['negative_fp_boxes']} | {r['negative_fp_images']}/{r['negative_images']} | {r['mean_elapsed_s']:.3f} |")
    lines+=['',f"Изменение F1@.5: {delta['f1']:+.6f}; FP: {delta['fp']:+d}; FN: {delta['fn']:+d}.",
            f'Выбран Qwen-вариант **{name}** по максимальному F1@.5; равенство оставляет baseline.',
            'Скорость не используется для выбора: у baseline первые 72 кадра обработаны до ремонта управления кешем MPS.',
            'Это подбор на наборе команды и потенциально оптимистичная оценка. Экзаменационный набор остаётся отдельным.',
            'Нет результатов Grounding DINO tiny и OWLv2 base; общего победителя трёх моделей пока нет.',
            '', 'Группы: comparison/groups.csv. Ошибки по фото: comparison/*_per_image.jsonl. Галерея: gallery/index.html.',
            'Точная выбранная конфигурация и промпт: qwen_selection.json. Исходные ответы: ../qwen_explicit_negatives/records.jsonl.']
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n')
    return selection


def experiment():
    manifest=ROOT/'data/manifest.json'; gold=ROOT.parent/'golden.jsonl'
    out=ROOT/'outputs/prompt_experiment'; out.mkdir(parents=True,exist_ok=True)
    baseline=ROOT/'outputs/qwen_raw'; new=ROOT/'outputs/qwen_explicit_negatives'
    status=out/'status.json'; started=time.time()
    try:
        audit_handoff(gold,ROOT.parent/'dataset_handoff_400/sources_and_labels.jsonl',
                      ROOT.parent/'dataset_handoff_400/final_dataset_400',out/'handoff_audit.json')
        m,_=load_manifest(manifest,verify=True); validate_predictions(baseline/'predictions.jsonl',m)
        config=read_json(baseline/'config.json')
        if config['model']!=DEFAULT_MODEL or config['device']!='mps' or config['nms_iou']!=1.0:
            raise ValueError('Expected mandatory Qwen on MPS with NMS disabled')
        body=(ROOT/'experiments/prompts/explicit_negatives_v1.txt').read_text().strip()
        variant=variant_config(config,body)
        frozen_args(variant,manifest,new,prompt_base=body)
        preserved={str((baseline/name).relative_to(ROOT)):file_sha(baseline/name)
                   for name in ('config.json','runtime.json','records.jsonl','predictions.jsonl','predictions_public.jsonl')}
        plan={'factor':'prompt only','hypothesis':'Explicit non-target insects may reduce negative-image FP; narrow/folded-wing moths may be missed more often.',
              'baseline_f1_50':.9508840864440079,'primary_metric':'micro F1@IoU.5 on all400; exact ties retain baseline',
              'risk_metric':'FN and recall, including moths','planned_config':variant,'prompt_base':body,
              'manifest_hash':manifest_hash(m),'gold_sha256':file_sha(gold),'baseline_files':preserved,
              'driver_sha256':file_sha(__file__),'chunk_size':25,'number_of_new_prompts':1}
        freeze_json(out/'plan.json',plan)
        spec={'config':variant,'prompt_base':body,'manifest':str(manifest),'manifest_hash':manifest_hash(m),'run':str(new)}
        spec_path=out/'worker_spec.json'; freeze_json(spec_path,spec)
        env=doctor(); write_json(out/'environment.json',env)
        if not env.get('mps_available'): raise RuntimeError('MPS required; no CPU fallback')
        (out/'requirements-resolved.txt').write_text('\n'.join(sorted(f'{d.metadata["Name"]}=={d.version}' for d in importlib.metadata.distributions()))+'\n')
        write_json(status,{'status':'running','started_at_unix':started})
        run_batches(spec_path,pilot=True)
        runs={'qwen_raw':baseline,'qwen_nms095':ROOT/'outputs/qwen_nms095','qwen_explicit_negatives':new}
        selection=finish_experiment(manifest,gold,runs,out)
        write_json(ROOT/'outputs/qwen_selection.json',selection)
        visualize(argparse.Namespace(manifest=manifest,predictions=new/'predictions.jsonl',gold=gold,out=out/'gallery',limit=40))
        for relative,sha in preserved.items():
            if file_sha(ROOT/relative)!=sha: raise ValueError(f'Baseline changed: {relative}')
        if file_sha(gold)!=GOLD_SHA256: raise ValueError('Golden changed')
        write_json(status,{'status':'complete','successful_photos':400,'wall_s':time.time()-started,
                           'baseline_unchanged':True,'gold_unchanged':True,'selected_qwen':selection['configuration']})
    except BaseException as exc:
        rows=read_jsonl(new/'records.jsonl',journal=True) if (new/'records.jsonl').exists() else []
        latest={r['photo_id']:r for r in rows}
        write_json(status,{'status':'interrupted' if isinstance(exc,KeyboardInterrupt) else 'blocked',
                           'error':f'{type(exc).__name__}: {exc}','traceback':traceback.format_exc(),
                           'successful_photos':sum(r['status']=='ok' for r in latest.values()),'gold_sha256':file_sha(gold)})
        raise


def pinned_exam_config(selection):
    config=dict(selection['qwen_inference'])
    def exact(value):
        return isinstance(value,str) and len(value)==40 and all(c in '0123456789abcdef' for c in value)
    recorded=selection.get('runtime',{}).get('model_commit')
    revision=config['revision']
    if recorded is not None and not exact(recorded):
        raise ValueError('Invalid recorded model revision')
    if exact(revision) and recorded and revision!=recorded:
        raise ValueError('Selected revision and recorded weight revision disagree')
    if not recorded and not exact(revision):
        raise ValueError('Missing exact weight revision for exam replay')
    config['revision']=recorded or revision
    if 'signature' in config:
        config.pop('signature')
        config['signature']=digest(config)
    return config


def exam(images,run,selection_path,out):
    images=Path(images).resolve(); run=Path(run).resolve(); selection=read_json(selection_path)
    if selection.get('model_role')!='qwen' or not selection.get('qwen_inference'):
        raise ValueError('Selected model is an external detector; Qwen cannot reproduce its submission')
    expected_driver=selection.get('execution_driver_sha256')
    if expected_driver is None:
        plan=ROOT/'outputs/prompt_experiment/plan.json'
        if plan.exists(): expected_driver=read_json(plan)['frozen']['driver_sha256']
    if expected_driver and expected_driver!=file_sha(__file__): raise ValueError('Frozen execution driver changed')
    if images==(ROOT.parent/'dataset_handoff_400/final_dataset_400').resolve():
        raise ValueError('Team photographs cannot be exported as an exam submission')
    config=pinned_exam_config(selection)
    if selection.get('custom_prompt'):
        body=selection['custom_prompt']['base_text']
        if selection['custom_prompt']['full_prompt']!=config['prompt']:
            raise ValueError('Selected prompt specification is inconsistent')
    elif config['prompt_name'] in PROMPTS:
        body=PROMPTS[config['prompt_name']]
    elif config['prompt_name']==PROMPT_NAME:
        body=(ROOT/'experiments/prompts/explicit_negatives_v1.txt').read_text().strip()
    else:
        raise ValueError('Missing frozen base text for selected prompt')
    manifest=run/'manifest.json'
    if not manifest.exists(): prepare(images,manifest)
    m,root=load_manifest(manifest,verify=True)
    if root!=images or len(m['images'])!=400: raise ValueError('Expected400 exam images at the frozen path')
    team,_=load_manifest(ROOT/'data/manifest.json')
    if {r['photo_id'] for r in m['images']}=={r['photo_id'] for r in team['images']}:
        raise ValueError('Team dataset IDs cannot be presented as an exam dataset')
    spec={'config':config,'prompt_base':body,'manifest':str(manifest),'manifest_hash':manifest_hash(m),
          'run':str(run/'inference')}
    frozen_args(config,manifest,run/'inference',prompt_base=body)
    freeze_json(run/'selection.json',selection)
    spec_path=run/'worker_spec.json'; freeze_json(spec_path,spec)
    run_batches(spec_path,pilot=True)
    print(export_exam(spec,selection,Path(out).resolve()))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest='command',required=True)
    subs.add_parser('experiment')
    p=subs.add_parser('worker'); p.add_argument('--spec',required=True); p.add_argument('--limit',type=int)
    p=subs.add_parser('exam'); p.add_argument('--images',required=True)
    p.add_argument('--run',default=str(ROOT/'outputs/exam_qwen'))
    p.add_argument('--selection',default=str(ROOT/'outputs/qwen_selection.json'))
    p.add_argument('--out',default=str(ROOT/'outputs/exam_qwen/submission.jsonl'))
    args=parser.parse_args()
    if args.command=='worker': print(json.dumps(worker(args.spec,args.limit),indent=2))
    elif args.command=='experiment': experiment()
    else: exam(args.images,args.run,args.selection,args.out)


if __name__=='__main__':
    main()
