"""Offline reproduction of bbox admission and annotation/review checks."""
import argparse, collections, hashlib, json, subprocess, sys
from decimal import Decimal
from pathlib import Path
HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
WORK=HERE/'ДЗ5/Яндекс_Задания'

def read_rows(path):
    return [json.loads(s) for s in path.read_text(encoding='utf-8').splitlines() if s.strip()]

def require(condition,message):
    if not condition:raise ValueError(message)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path,default=REPO/'local/Максим_разметка')
    args=p.parse_args();out=args.out.resolve()
    require(not out.is_relative_to(HERE),'Keep generated reports outside the historical snapshot.')
    out.mkdir(parents=True,exist_ok=True)
    # The graders themselves and their tests never require the real API here.
    subprocess.run([sys.executable,'-m','unittest','-v','test_bbox_exam_control','test_bbox_learning'],cwd=WORK,check=True)
    subprocess.run([sys.executable,'-m','unittest','-v','test_server'],cwd=HERE/'ДЗ5/Локальная_разметка',check=True)
    bbox_dir=REPO/'labeling/bbox/raw';review_dir=REPO/'labeling/review/raw'
    replay_path=out/'bbox_admission_replayed.json'
    subprocess.run([sys.executable,str(WORK/'replay_bbox.py'),
        '--exam-assignments',str(bbox_dir/'pool_6870108_exam.jsonl'),
        '--training-assignments',str(bbox_dir/'pool_6870109_training.jsonl'),
        '--output',str(replay_path)],cwd=WORK,check=True)
    replay=json.loads(replay_path.read_text(encoding='utf-8'));admissions={}
    for stage,name,key in [('exam','bbox_exam_results.json','assignment_id'),('training','bbox_training_results.json','user_id')]:
        historical=json.loads((WORK/'state'/name).read_text(encoding='utf-8'))['results']
        a={x[key]:x for x in historical};b={x[key]:x for x in replay[stage]}
        require(set(a)==set(b),'Admission source coverage differs for '+stage)
        for identity,old in a.items():
            for field in ['correct','total','passed','photos','course_number']:
                require(old.get(field)==b[identity].get(field),'Admission result differs: '+stage+'/'+field)
        admissions[stage]={'decisions':len(a),'passed':sum(x.get('passed',False) for x in a.values()),'matches_historical':True}
    refs=json.loads((HERE/'ДЗ5/Проверка_эталонов/annotations_reviewed.json').read_text(encoding='utf-8'))
    gold={str(x['photo_id']):x['gold'] for x in refs['items']}
    bbox_assignments=read_rows(bbox_dir/'pool_6870107_main.jsonl')
    review_assignments=read_rows(review_dir/'pool_6870574_main.jsonl')
    source={};bbox_controls=collections.Counter();review_controls=collections.Counter();votes=collections.defaultdict(list)
    # Import pure scoring functions only; this does not initialize an API session.
    sys.path.insert(0,str(WORK))
    from bbox_exam_control import grade_photo
    for a in bbox_assignments:
        if a['status']!='ACCEPTED':continue
        require(len(a['tasks'])==len(a['solutions']),'Incomplete bbox page')
        for t,s in zip(a['tasks'],a['solutions']):
            pid=str(t['input_values']['photo_id']);answer=s.get('output_values',{})
            if t.get('known_solutions'):
                bbox_controls['total']+=1
                bbox_controls['status_correct']+=answer.get('status')==t['known_solutions'][0]['output_values']['status']
                bbox_controls['strict_iou_correct']+=grade_photo(answer,gold[pid],.75)['correct']
                continue
            require(pid not in source,'Duplicate bbox work photo')
            require(answer.get('status') in ('objects','empty'),'Invalid bbox status')
            require((answer['status']=='objects')==bool(answer.get('regions',[])),'Invalid bbox status/regions')
            source[pid]={'regions':answer.get('regions',[]),'image':t['input_values']['image'],
                'user_id':a['user_id'],'assignment_id':a['id'],'task_id':t['id']}
    for a in review_assignments:
        if a['status']!='ACCEPTED':continue
        require(len(a['tasks'])==len(a['solutions']),'Incomplete review page')
        for t,s in zip(a['tasks'],a['solutions']):
            value=s.get('output_values',{}).get('status')
            require(value in ('accept','reject'),'Invalid review verdict')
            if t.get('known_solutions'):
                review_controls['total']+=1
                review_controls['correct']+=value==t['known_solutions'][0]['output_values']['status']
                continue
            v=t['input_values'];pid=str(v['photo_id']);old=source[pid]
            require(v['regions']==old['regions'] and v['image']==old['image'],'Bbox inputs changed in review')
            require(v['source_worker_id']==old['user_id'] and v['source_assignment_id']==old['assignment_id'],'Bbox provenance changed in review')
            require(a['user_id']!=old['user_id'],'Self-review found')
            require(a['user_id'] not in {x['user_id'] for x in votes[pid]},'Repeated reviewer for photo')
            votes[pid].append({'user_id':a['user_id'],'verdict':value})
    require(len(source)==400 and set(votes)==set(source),'Expected the full original 400 photos')
    require(all(len(v)==2 for v in votes.values()),'Expected exactly two independent reviews per photo')
    decisions=collections.Counter('both_accept' if all(x['verdict']=='accept' for x in v) else
        'both_reject' if all(x['verdict']=='reject' for x in v) else 'disagree' for v in votes.values())
    money={}
    for name,file in [('bbox_main',bbox_dir/'pool_6870107_main.jsonl'),('bbox_exam',bbox_dir/'pool_6870108_exam.jsonl'),
            ('review_main',review_dir/'pool_6870574_main.jsonl'),('review_exam',review_dir/'pool_6870571_exam.jsonl')]:
        cost=sum((Decimal(str(x['reward'])) for x in read_rows(file) if x['status']=='ACCEPTED'),Decimal(0))*Decimal('1.40')
        money[name]=str(cost.quantize(Decimal('.01')))
    money['total_rub']=str(sum(Decimal(v) for v in money.values()).quantize(Decimal('.01')))
    report={'mode':'offline_no_api','admissions':admissions,'bbox_work_photos':len(source),
        'review_verdicts':sum(len(v) for v in votes.values()),'review_results_before_team_adjudication':dict(decisions),
        'bbox_controls':dict(bbox_controls),'review_controls':dict(review_controls),
        'costs_including_40_percent_commission':money,
        'gold_reference_sha256':hashlib.sha256((HERE/'ДЗ5/Проверка_эталонов/annotations_reviewed.json').read_bytes()).hexdigest(),
        'self_reviews':0,'duplicate_reviewers_per_photo':0}
    (out/'reproduction_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
    print('OK: scores and review integrity reproduced. Reports:',out)
if __name__=='__main__':main()
