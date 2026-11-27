#!/usr/bin/env python3
"""Canonical team run: read-only audit, pinned weights, pilot, full inference and report."""
from __future__ import annotations

import importlib.metadata
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent
os.environ.setdefault('HF_HOME',str(ROOT/'.cache/huggingface'))
os.environ.setdefault('PYTORCH_ENABLE_MPS_FALLBACK','0')


def session_limits(total, chunk_size, completed_prefix=0):
    if chunk_size < 1 or not 0 <= completed_prefix <= total:
        raise ValueError('Invalid session size or completed prefix')
    # A final unrestricted call evaluates the complete dataset and applies NMS.
    return list(range((completed_prefix//chunk_size+1)*chunk_size,total,chunk_size)) + [None]


def main():
    from butterfly_pipeline.data import file_sha, read_json, read_jsonl, write_json
    from butterfly_pipeline.qwen import DEFAULT_MODEL, doctor
    from butterfly_pipeline.handoff import GOLD_SHA256, audit_handoff
    out = ROOT/'outputs'
    out.mkdir(exist_ok=True)
    golden = ROOT.parent/'golden.jsonl'
    started = time.time()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--chunk-size',type=int,default=25)
    controls, forwarded = parser.parse_known_args()
    try:
        audit_handoff(golden,ROOT.parent/'dataset_handoff_400/sources_and_labels.jsonl',
                      ROOT.parent/'dataset_handoff_400/final_dataset_400',out/'handoff_audit.json')
        env = doctor()
        write_json(out/'environment.json',env)
        print(json.dumps(env,indent=2),flush=True)
        if not env.get('mps_available'):
            raise RuntimeError('MPS unavailable to this process; CPU substitution is forbidden. Run with macOS GPU access.')
        packages = sorted(f'{d.metadata["Name"]}=={d.version}' for d in importlib.metadata.distributions())
        (out/'requirements-resolved.txt').write_text('\n'.join(packages)+'\n')
        write_json(out/'run_status.json',{'status':'running','started_at_unix':started,
                                         'gold_sha256_before':file_sha(golden)})
        revision_path = out/'model_revision.json'
        if not revision_path.exists():
            from huggingface_hub import model_info
            info = model_info(DEFAULT_MODEL)
            write_json(revision_path,{'model':DEFAULT_MODEL,'revision':info.sha,'resolved_at_unix':time.time()})
        revision = read_json(revision_path)['revision']
        command = [sys.executable,'-u',str(ROOT/'run_pipeline.py'),'--auto-pilot','--revision',revision,*forwarded]
        journal = out/'qwen_raw/records.jsonl'
        latest = {r['file_name']:r for r in read_jsonl(journal,journal=True)} if journal.exists() else {}
        manifest_path = ROOT/'data/manifest.json'
        prefix = 0
        if manifest_path.exists():
            for image in read_json(manifest_path)['images']:
                if latest.get(image['file_name'],{}).get('status') != 'ok':
                    break
                prefix += 1
        explicit_pilot = '--pilot' in forwarded or any(s.startswith('--pilot=') for s in forwarded)
        limits = [None] if explicit_pilot else session_limits(400,controls.chunk_size,prefix)
        write_json(out/'execution_plan.json',{'chunk_size':controls.chunk_size,'completed_prefix_at_start':prefix,
                  'cumulative_limits':limits,'reason':'Reset unused MPS allocator cache between fresh processes on 18 GiB RAM',
                  'model_settings_unchanged':True,'successful_photos_repeated':False,
                  'timing_note':'Each fresh model load and warmup is recorded separately in sessions.jsonl'})
        for limit in limits:
            stage = command + (['--pilot',str(limit)] if limit is not None else [])
            for attempt in range(1,4):
                print(f'Session through {limit or 400}/400, attempt {attempt}/3, model revision {revision}',flush=True)
                result = subprocess.run(stage,cwd=ROOT)
                if result.returncode == 0:
                    break
                summary_path = out/'qwen_raw/summary.json'
                if not summary_path.exists() or not read_json(summary_path).get('errors'):
                    raise RuntimeError(f'Pipeline exited {result.returncode}; inspect console log')
            else:
                raise RuntimeError('Per-image failures remain after three attempts; inspect records.jsonl')
        rows = read_jsonl(out/'qwen_raw/predictions.jsonl')
        successful = sum(r['status']=='ok' for r in rows)
        write_json(out/'run_status.json',{'status':'complete' if successful==400 else 'pilot_complete',
                                         'successful_photos':successful,
                                         'wall_s':time.time()-started,'gold_sha256_final':file_sha(golden),
                                         'gold_unchanged':file_sha(golden)==GOLD_SHA256})
        subprocess.run([sys.executable,str(ROOT/'scripts/summarize_run.py')],check=True,cwd=ROOT)
    except BaseException as exc:
        rows = read_jsonl(out/'qwen_raw/records.jsonl',journal=True) if (out/'qwen_raw/records.jsonl').exists() else []
        latest = {r['photo_id']:r for r in rows}
        write_json(out/'run_status.json',{'status':'blocked' if not isinstance(exc,KeyboardInterrupt) else 'interrupted',
                  'error':f'{type(exc).__name__}: {exc}','traceback':traceback.format_exc(),
                  'successful_photos':sum(r['status']=='ok' for r in latest.values()),'journal_attempts':len(rows),
                  'wall_s':time.time()-started,'gold_sha256_final':file_sha(golden),
                  'gold_unchanged':file_sha(golden)==GOLD_SHA256})
        raise


if __name__=='__main__':
    main()
