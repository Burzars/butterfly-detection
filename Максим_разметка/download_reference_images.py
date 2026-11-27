"""Download the 66 original reference photos and verify their recorded SHA-256."""
import argparse,hashlib,json,ssl,time
from pathlib import Path
from urllib.request import urlopen
HERE=Path(__file__).resolve().parent
APP=HERE/'ДЗ5/Локальная_разметка'
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only-bbox',action='store_true',help='Only 8 training and 8 exam bbox photos')
    args=parser.parse_args();data=json.loads((APP/'dataset.json').read_text(encoding='utf-8'))
    try:
        import certifi
    except ImportError:context=ssl.create_default_context()
    else:context=ssl.create_default_context(cafile=certifi.where())
    rows=[r for r in data['items'] if not args.only_bbox or r['section'] in ('01_bbox_training','02_bbox_exam')]
    for i,row in enumerate(rows,1):
        target=(APP/row['image']).resolve()
        if not target.is_relative_to(APP):raise ValueError('Unsafe local image path')
        expected=row['sha256']
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()==expected:
            print(i,len(rows),'already verified',row['id']);continue
        raw=None
        for attempt in range(3):
            try:
                with urlopen(row['photo_url'],timeout=60,context=context) as response:raw=response.read()
                if hashlib.sha256(raw).hexdigest()!=expected:raise ValueError('Image differs from recorded reference: '+row['id'])
                break
            except (OSError,ValueError):
                if attempt==2:raise
                time.sleep(1)
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary=target.with_suffix(target.suffix+'.download');temporary.write_bytes(raw);temporary.replace(target)
        print(i,len(rows),'downloaded and verified',row['id'])
if __name__=='__main__':main()
