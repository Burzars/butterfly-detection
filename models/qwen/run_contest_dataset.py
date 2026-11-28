#!/usr/bin/env python3
"""Download official URLs, replay frozen Qwen exam configuration, render live previews."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
import html,json,os
from pathlib import Path
import subprocess,sys,threading,time,traceback
from urllib.parse import urlparse

ROOT=Path(__file__).resolve().parent
from PIL import Image,ImageOps,ImageDraw
import requests
from butterfly_pipeline.data import file_sha,read_json,read_jsonl,write_json,write_jsonl,load_image
from qwen_experiments import freeze_json


def strict_rows(path):
    def pairs(items):
        result={}
        for k,v in items:
            if k in result:raise ValueError(f'Duplicate JSON key: {k}')
            result[k]=v
        return result
    return [json.loads(line,object_pairs_hook=pairs) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def validate_inputs(dataset,template,expected=400):
    rows=strict_rows(dataset); blanks=strict_rows(template)
    def ids(records):
        values=[r['photo_id'] for r in records]
        if len(values)!=expected or len(set(values))!=expected or any(type(v)is not int for v in values):
            raise ValueError(f'Expected {expected} distinct integer photo IDs')
        return set(values)
    if ids(rows)!=ids(blanks):raise ValueError('Dataset and submission template IDs differ')
    byid={r['photo_id']:r for r in rows}
    for row in rows:
        url=urlparse(row['photo_url'])
        if url.scheme!='https' or url.hostname!='inaturalist-open-data.s3.amazonaws.com' or not url.path.startswith(f"/photos/{row['photo_id']}/original."):
            raise ValueError(f'Unexpected original photo URL: {row["photo_id"]}')
    for row in blanks:
        if row.get('photo_url',byid[row['photo_id']]['photo_url'])!=byid[row['photo_id']]['photo_url']:
            raise ValueError('Template URL differs from official dataset')
    return rows


def download_all(rows,images,out):
    images.mkdir(parents=True,exist_ok=True)
    journal=out/'downloads.jsonl'
    previous={r['photo_id']:r for r in read_jsonl(journal,journal=True)} if journal.exists() else {}
    lock=threading.Lock()
    def fetch(row):
        pid=row['photo_id']; ext=Path(urlparse(row['photo_url']).path).suffix.lower()
        target=images/f'{pid}{ext}'
        old=previous.get(pid,{})
        if old.get('status')=='ok' and target.exists() and file_sha(target)==old['sha256']:
            return old
        for attempt in range(1,5):
            start=time.time();record={'photo_id':pid,'photo_url':row['photo_url'],'file_name':target.name,'attempt':attempt}
            temp=target.with_suffix(target.suffix+'.part')
            try:
                with requests.get(row['photo_url'],stream=True,timeout=(20,90)) as response:
                    response.raise_for_status()
                    with temp.open('wb') as f:
                        for block in response.iter_content(1024*1024):
                            if block:f.write(block)
                with Image.open(temp) as im:im.verify()
                oriented=load_image(temp)
                with Image.open(temp) as im:orientation=im.getexif().get(274,1)
                temp.replace(target)
                record.update(status='ok',sha256=file_sha(target),bytes=target.stat().st_size,
                              width=oriented.width,height=oriented.height,exif_orientation=orientation)
            except Exception as exc:
                record.update(status='error',error=f'{type(exc).__name__}: {exc}')
            record['elapsed_s']=time.time()-start
            with lock:
                with journal.open('a',encoding='utf-8') as f:
                    f.write(json.dumps(record,ensure_ascii=False)+'\n');f.flush();os.fsync(f.fileno())
            if record['status']=='ok':return record
            time.sleep(min(2**attempt,10))
        return record
    latest=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks={pool.submit(fetch,row):row for row in rows}
        for task in as_completed(tasks):
            r=task.result();latest.append(r)
            if len(latest)%10==0 or r['status']!='ok':
                print(f"Downloaded {len(latest)}/{len(rows)}; photo_id={r['photo_id']} {r['status']}",flush=True)
            write_json(out/'download_status.json',{'finished':len(latest),'total':len(rows),
                       'ok':sum(r['status']=='ok' for r in latest),'errors':sum(r['status']!='ok' for r in latest)})
    write_jsonl(out/'download_manifest.jsonl',sorted(latest,key=lambda r:r['photo_id']))
    bad=[r for r in latest if r['status']!='ok']
    if bad:
        write_json(out/'unavailable_photos.json',bad)
        raise RuntimeError(f'{len(bad)} unavailable official URLs; no substitutions. See unavailable_photos.json')


def update_gallery(rows,images,gallery,seen):
    gallery.mkdir(parents=True,exist_ok=True)
    for row in rows:
        pid=row['photo_id'];signature=json.dumps(row.get('detections'))+row['status']
        if seen.get(pid)==signature:continue
        if row['status']=='ok':
            canvas=ImageOps.contain(load_image(images/row['file_name']),(1200,1000));draw=ImageDraw.Draw(canvas)
            sx,sy=canvas.width/row['width'],canvas.height/row['height']
            for d in row['detections']:
                b=d['bbox'];xy=[b[0]*sx,b[1]*sy,b[2]*sx,b[3]*sy]
                draw.rectangle(xy,outline='#ff34d3',width=3)
                draw.text((xy[0]+3,max(0,xy[1]-14)),'QWEN',fill='#ff34d3',stroke_width=1,stroke_fill='black')
            temp=gallery/f'{pid}.tmp.jpg';canvas.save(temp,quality=91);temp.replace(gallery/f'{pid}.jpg')
        seen[pid]=signature
    parts=['<!doctype html><html lang="ru"><meta charset="utf-8"><meta http-equiv="refresh" content="10"><title>Экзамен: разметка Qwen</title><style>body{font:16px system-ui;max-width:1100px;margin:auto;padding:24px;background:#f5f5f3}figure{background:white;margin:20px 0;padding:14px}img{max-width:100%;height:auto}figcaption{padding:8px}</style>',
           f'<h1>Экзаменационный набор: {sum(r["status"]=="ok" for r in rows)}/400 обработано</h1><p>Розовые рамки — автоматический Qwen. Страница обновляется каждые10 секунд. Пустой успешный ответ означает отсутствие найденных объектов. Эталона здесь нет, ручных исправлений нет.</p>']
    for r in rows:
        pid=r['photo_id'];text=f"photo_id={pid} · boxes={len(r['detections'])} · {r['status']}"
        if r['status']=='ok':parts.append(f'<figure><figcaption>{html.escape(text)}</figcaption><img loading="lazy" src="{pid}.jpg"></figure>')
        else:parts.append(f'<p>{html.escape(text+" · "+r.get("error",""))}</p>')
    parts.append('</html>');temp=gallery/'index.html.tmp';temp.write_text('\n'.join(parts),encoding='utf-8');temp.replace(gallery/'index.html')


def observe(run,images,gallery,stop,errors):
    seen={};previous=None
    while True:
        p=run/'inference/predictions.jsonl'
        try:
            version=p.stat().st_mtime_ns if p.exists() else None
            if version!=previous:
                rows=read_jsonl(p) if p.exists() else []
                update_gallery(rows,images,gallery,seen);previous=version
        except Exception as exc:
            errors.append(f'{type(exc).__name__}: {exc}')
        if stop.wait(1):
            if p.exists():update_gallery(read_jsonl(p),images,gallery,seen)
            break


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--download-only',action='store_true');args=parser.parse_args()
    out=ROOT/'outputs/contest_exam';out.mkdir(parents=True,exist_ok=True)
    dataset=ROOT.parent/'dataset.jsonl';template=ROOT.parent/'submission-template.jsonl'
    rows=validate_inputs(dataset,template)
    selection=ROOT/'outputs/qwen_selection.json'
    freeze_json(out/'inputs.json',{'dataset_sha256':file_sha(dataset),'template_sha256':file_sha(template),
              'selection_sha256':file_sha(selection),'target_rule':'All adult daytime/nighttime butterflies including moths, as explicitly confirmed by user; original selected prompt unchanged.'})
    images=ROOT/'data/contest_exam/images'
    start=time.time()
    try:
        download_all(rows,images,out)
        if args.download_only:return
        gallery=out/'gallery';update_gallery([],images,gallery,{})
        stop=threading.Event();errors=[]
        thread=threading.Thread(target=observe,args=(out,images,gallery,stop,errors),daemon=True);thread.start()
        command=[sys.executable,'-u',str(ROOT/'qwen_experiments.py'),'exam','--images',str(images),
                 '--run',str(out),'--selection',str(selection),'--out',str(out/'submission.jsonl')]
        try:subprocess.run(command,cwd=ROOT,check=True)
        finally:stop.set();thread.join();write_json(out/'gallery_log.json',{'observer_errors':errors})
        result=strict_rows(out/'submission.jsonl')
        if len(result)!=400 or {r['photo_id'] for r in result}!={r['photo_id'] for r in rows}:raise ValueError('Submission ID coverage mismatch')
        if any(set(r)!={'photo_id','boxes','error'} or r['error'] is not None or not isinstance(r['boxes'],list) for r in result):raise ValueError('Invalid final schema')
        if (out/'submission.jsonl').stat().st_size>5*1024*1024:raise ValueError('Submission exceeds5MiB')
        frozen=read_json(out/'inputs.json')['frozen']
        assert file_sha(dataset)==frozen['dataset_sha256'] and file_sha(template)==frozen['template_sha256']
        write_json(out/'status.json',{'status':'complete','successful_photos':400,'submission_sha256':file_sha(out/'submission.jsonl'),
                   'bytes':(out/'submission.jsonl').stat().st_size,'wall_s':time.time()-start,'uploaded_to_contest':False})
    except BaseException as exc:
        write_json(out/'status.json',{'status':'interrupted' if isinstance(exc,KeyboardInterrupt) else 'blocked','error':str(exc),'traceback':traceback.format_exc()});raise


if __name__=='__main__':main()
