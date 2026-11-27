from pathlib import Path

import pytest

from butterfly_pipeline.data import file_sha, prepare, read_json, read_jsonl
from butterfly_pipeline.qwen import PROMPTS, build_prompt, run_inference
from test_pipeline import FakeBackend, inference_args


def baseline(tmp_path):
    from PIL import Image
    images=tmp_path/'images'; images.mkdir()
    for pid in range(1,4):
        Image.new('RGB',(160+pid,100),(pid*20,30,40)).save(images/f'{pid}.jpg')
    manifest=tmp_path/'manifest.json'; prepare(images,manifest)
    run=tmp_path/'baseline'; FakeBackend.fail=False
    run_inference(inference_args(manifest,run),backend_factory=FakeBackend)
    return manifest,run,read_json(run/'config.json')


def test_variant_changes_only_prompt_and_replays_exactly(tmp_path):
    from qwen_experiments import variant_config, frozen_args
    manifest,old,config=baseline(tmp_path)
    before=file_sha(old/'records.jsonl')
    body=PROMPTS['detailed']+' Exclude flies and beetles. Keep adult moths with folded wings.'
    variant=variant_config(config,body)
    changed={k for k in config if config[k]!=variant[k]}
    assert changed=={'prompt','prompt_name','signature'}
    args=frozen_args(variant,manifest,tmp_path/'new',prompt_base=body,limit=1)
    assert build_prompt(args.prompt,args.family)==variant['prompt']
    run_inference(args,backend_factory=FakeBackend)
    assert read_json(tmp_path/'new/config.json')==variant
    assert file_sha(old/'records.jsonl')==before
    with pytest.raises(ValueError,match='prompt'):
        frozen_args(variant,manifest,tmp_path/'new',prompt_base='changed')


def test_frozen_plan_rejects_changed_settings_without_overwriting(tmp_path):
    from qwen_experiments import freeze_json
    p=tmp_path/'plan.json'
    freeze_json(p,{'seed':42})
    before=file_sha(p)
    freeze_json(p,{'seed':42})
    assert file_sha(p)==before
    with pytest.raises(ValueError,match='frozen'):
        freeze_json(p,{'seed':43})
    assert file_sha(p)==before


def test_frozen_custom_prompt_exam_resume_and_export(tmp_path):
    from qwen_experiments import variant_config,frozen_args,export_exam
    manifest,_,config=baseline(tmp_path)
    body=PROMPTS['detailed']+' Exclude flies and beetles.'
    variant=variant_config(config,body)
    run=tmp_path/'exam/inference'
    for limit in (1,2,None):
        run_inference(frozen_args(variant,manifest,run,prompt_base=body,limit=limit),backend_factory=FakeBackend)
    assert len(read_jsonl(run/'records.jsonl'))==3
    spec={'manifest':str(manifest),'run':str(run),'config':variant,'prompt_base':body}
    out=tmp_path/'exam/submission.jsonl'
    export_exam(spec,{'postprocess_steps':[]},out,expected_count=3)
    rows=read_jsonl(out)
    assert len(rows)==3 and all(set(r)=={'photo_id','boxes','error'} and r['error'] is None for r in rows)
    with pytest.raises(ValueError,match='Expected 400'):
        export_exam(spec,{'postprocess_steps':[]},out,expected_count=400)


def test_frozen_replay_rejects_changed_inference_code(tmp_path):
    from qwen_experiments import frozen_args
    manifest,_,config=baseline(tmp_path)
    config['code_sha256']='0'*64
    with pytest.raises(ValueError,match='code'):
        frozen_args(config,manifest,tmp_path/'new')


def test_prompt_report_selects_better_variant_and_carries_exact_prompt(tmp_path):
    from qwen_experiments import variant_config,frozen_args,finish_experiment
    from butterfly_pipeline.data import write_jsonl
    from butterfly_pipeline.formats import public_rows
    manifest,old,config=baseline(tmp_path)
    body=PROMPTS['detailed']+' Exclude flies and beetles.'
    variant=variant_config(config,body); new=tmp_path/'variant'
    run_inference(frozen_args(variant,manifest,new,prompt_base=body),backend_factory=FakeBackend)
    predictions=read_jsonl(new/'predictions.jsonl')
    predictions[0]['detections']=[{'bbox':[0.,0.,80.5,50.],'category_id':1,'score':1.0}]
    write_jsonl(new/'predictions.jsonl',predictions)
    write_jsonl(new/'predictions_public.jsonl',public_rows(predictions))
    gold=tmp_path/'gold.jsonl'
    write_jsonl(gold,[{'photo_id':i,'boxes':[{'left':0.,'top':0.,'width':.5,'height':.5}] if i==1 else []} for i in range(1,4)])
    selection=finish_experiment(manifest,gold,{'qwen_raw':old,'qwen_explicit_negatives':new},tmp_path/'report')
    assert selection['configuration']=='qwen_explicit_negatives'
    assert selection['f1_50']==1.
    assert selection['custom_prompt']['base_text']==body
    assert selection['overall_model_selection_complete'] is False
    assert read_json(tmp_path/'report/prompt_experiment.json')['delta_variant_minus_baseline']['fn']==-1


def test_main_pipeline_includes_completed_prompt_experiment(tmp_path,monkeypatch):
    import shutil,sys
    import run_pipeline
    from test_pipeline import make_run
    from butterfly_pipeline.cli import build_parser
    from butterfly_pipeline.data import write_json
    from PIL import Image
    root=tmp_path/'project'; images=root/'data/images'; images.mkdir(parents=True)
    for pid in range(1,4):Image.new('RGB',(100,60),(20*pid,30,40)).save(images/f'{pid}.jpg')
    gold=root/'data/annotations/golden.jsonl'; gold.parent.mkdir()
    from butterfly_pipeline.data import write_jsonl
    write_jsonl(gold,[{'photo_id':i,'boxes':[]} for i in range(1,4)])
    monkeypatch.setattr(run_pipeline,'ROOT',root)
    monkeypatch.setattr(sys,'argv',['run_pipeline.py','--device','cpu'])
    monkeypatch.chdir(root)
    def execute(argv):
        args=build_parser().parse_args(list(map(str,argv)))
        if args.command=='infer':run_inference(args,backend_factory=FakeBackend)
        else:args.handler(args)
    monkeypatch.setattr(run_pipeline,'run',execute)
    FakeBackend.fail=False
    run_pipeline.pipeline()
    m=read_json(root/'data/manifest.json')
    variant=make_run(root/'outputs',m,'qwen_explicit_negatives','qwen',[[],[],[]])
    write_json(variant/'summary.json',{'complete':True})
    run_pipeline.pipeline()
    names={r['configuration'] for r in read_json(root/'outputs/comparison/leaderboard.json')['rows']}
    assert 'qwen_explicit_negatives' in names


def test_exam_resolves_evaluated_weight_commit_without_mutating_selection():
    from qwen_experiments import pinned_exam_config
    selection={'qwen_inference':{'revision':'main','prompt':'same'},'runtime':{'model_commit':'a'*40}}
    assert pinned_exam_config(selection)['revision']=='a'*40
    assert selection['qwen_inference']['revision']=='main'
    selection['qwen_inference']['revision']='b'*40
    with pytest.raises(ValueError,match='revision'):
        pinned_exam_config(selection)
    selection={'qwen_inference':{'revision':'main'},'runtime':{}}
    with pytest.raises(ValueError,match='revision'):
        pinned_exam_config(selection)
