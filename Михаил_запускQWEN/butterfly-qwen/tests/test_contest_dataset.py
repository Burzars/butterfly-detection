import pytest
from pathlib import Path
from butterfly_pipeline.data import write_jsonl


def test_dataset_validation_rejects_duplicate_keys_and_mismatched_template(tmp_path):
    from run_contest_dataset import validate_inputs
    d=tmp_path/'dataset.jsonl';t=tmp_path/'template.jsonl'
    write_jsonl(d,[{'photo_id':1,'photo_url':'https://inaturalist-open-data.s3.amazonaws.com/photos/1/original.jpg'}])
    write_jsonl(t,[{'photo_id':2,'boxes':None,'error':None}])
    with pytest.raises(ValueError):validate_inputs(d,t,expected=1)
    d.write_text('{"photo_id":1,"photo_id":2,"photo_url":"x"}\n')
    with pytest.raises(ValueError,match='Duplicate'):validate_inputs(d,t,expected=1)


def test_live_gallery_renders_box_and_empty_success(tmp_path):
    from run_contest_dataset import update_gallery
    from PIL import Image
    images=tmp_path/'images';images.mkdir()
    for i in (1,2):Image.new('RGB',(200,100),'white').save(images/f'{i}.jpg')
    rows=[{'photo_id':1,'file_name':'1.jpg','width':200,'height':100,'status':'ok','detections':[{'bbox':[20,10,120,80],'score':1.0}]},
          {'photo_id':2,'file_name':'2.jpg','width':200,'height':100,'status':'ok','detections':[]}]
    gallery=tmp_path/'gallery';update_gallery(rows,images,gallery,{})
    assert (gallery/'1.jpg').exists() and (gallery/'2.jpg').exists()
    html=(gallery/'index.html').read_text()
    assert 'photo_id=1' in html and 'photo_id=2' in html and 'refresh' in html


@pytest.mark.parametrize('tail',[b'{"broken":',b'{"broken":"\xd0'])
def test_download_resume_recovers_interrupted_journal(tmp_path,tail):
    import json
    from run_contest_dataset import download_all
    from PIL import Image
    from butterfly_pipeline.data import file_sha
    images=tmp_path/'images';images.mkdir();out=tmp_path/'out';out.mkdir()
    photo=images/'1.jpg';Image.new('RGB',(20,10),'red').save(photo)
    row={'photo_id':1,'photo_url':'https://inaturalist-open-data.s3.amazonaws.com/photos/1/original.jpg','status':'ok','sha256':file_sha(photo),'file_name':'1.jpg'}
    (out/'downloads.jsonl').write_bytes((json.dumps(row)+'\n').encode()+tail)
    download_all([row],images,out)
    assert (out/'download_manifest.jsonl').exists()
    assert list(out.glob('downloads.jsonl.interrupted-tail-*'))
