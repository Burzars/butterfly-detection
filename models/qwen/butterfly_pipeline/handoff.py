"""Read-only validation of the team's canonical photographs and reviewed golden set."""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from PIL import Image

from .data import IMAGE_SUFFIXES, file_sha, load_image, read_jsonl, write_json
from .formats import assignment_rows

GOLD_SHA256 = 'f7893a8d2952be0bbaa56b609f9611e84fc9fa6cf791e0507b74b18b36413579'


def audit_handoff(gold, sources, images, out, *, expected_sha=GOLD_SHA256,
                  expected_count=400, expected_boxes=248, expected_empty=160):
    gold, sources, images = Path(gold).resolve(), Path(sources).resolve(), Path(images).resolve()
    before = file_sha(gold)
    annotations, metadata = read_jsonl(gold), read_jsonl(sources)
    issues, rows, orientations = [], [], Counter()
    def problem(photo_id, message):
        issues.append({'photo_id': photo_id, 'explanation': message})
    ids = [r['photo_id'] for r in annotations]
    source_ids = [r['photo_id'] for r in metadata]
    stats = {'photos':len(ids), 'unique_photo_ids':len(set(ids)),
             'boxes':sum(len(r['boxes']) for r in annotations),
             'empty_photos':sum(not r['boxes'] for r in annotations)}
    if before != expected_sha:
        problem(None, 'Golden SHA256 differs from the frozen authoritative file')
    if (len(ids),len(set(ids)),stats['boxes'],stats['empty_photos']) != (expected_count,expected_count,expected_boxes,expected_empty):
        problem(None, f'Unexpected golden statistics: {stats}')
    if len(source_ids) != expected_count or len(set(source_ids)) != expected_count or set(ids) != set(source_ids):
        problem(None, 'Source IDs differ from golden or are duplicated')
    actual = {p.resolve() for p in images.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES}
    expected = set()
    for index, source in enumerate(metadata, 1):
        pid = source['photo_id']
        path = (sources.parent / source['file']).resolve()
        expected.add(path)
        try:
            if path.parent != images or path.stem != str(pid):
                raise ValueError('Canonical filename/path does not match photo_id')
            if file_sha(path) != source['sha256']:
                raise ValueError('Photograph SHA256 differs from handoff')
            with Image.open(path) as original:
                orientations[str(original.getexif().get(274,1))] += 1
            oriented = load_image(path)
            dims = source['original_dimensions']
            if (oriented.width,oriented.height) != (dims['width'],dims['height']):
                raise ValueError('EXIF-oriented size differs from source dimensions; owner must confirm golden coordinate frame')
            rows.append({'image_id':index,'photo_id':pid,'file_name':path.name,
                         'width':oriented.width,'height':oriented.height,'sha256':source['sha256'],
                         'group':source['source_group']})
        except Exception as exc:
            problem(pid, f'{type(exc).__name__}: {exc}')
    if actual != expected:
        problem(None, f'Canonical directory mismatch: {len(expected-actual)} missing, {len(actual-expected)} extra files')
    if len(rows) == expected_count:
        try:
            assignment_rows(gold, {'images':rows})
        except Exception as exc:
            problem(None, f'Golden coordinate/coverage validation: {exc}')
    after = file_sha(gold)
    if after != before:
        problem(None, 'Golden file changed during validation')
    report = {'valid':not issues, 'gold_path':str(gold),'gold_sha256_before':before,
              'gold_sha256_after':after,'canonical_images':str(images),**stats,
              'readable_verified_images':len(rows),'exif_orientations':dict(orientations),
              'coordinate_frame':'EXIF-transposed original pixels; golden normalized xywh',
              'source_groups':dict(Counter(r['source_group'] for r in metadata)),
              'source_sha256':file_sha(sources),'issues':issues}
    write_json(out, report)
    if issues:
        raise ValueError(f'Handoff audit failed; see {out}; golden and photographs were not modified')
    return report


def write_group_metadata(sources, out):
    """Only groups for analysis; review/presence/taxon fields are deliberately omitted."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['file_name','photo_id','group'])
        writer.writeheader()
        for row in read_jsonl(sources):
            writer.writerow({'file_name':Path(row['file']).name,'photo_id':row['photo_id'],'group':row['source_group']})
