"""Compare the optional planners on one saved Finder window, excluding native validation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

PLANNERS = {'legacy': 0, 'beam': 1, 'astar': 2, 'hybrid': 3}


def measure(binary, source, folder, index, planner, steps, config=None, seconds=300):
    """Retain the job, calibrated solutions and separate search/continuation counters."""
    job = json.loads(Path(source).read_bytes())
    window = job['wins'][index]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    options = dict(config or {})
    options.update(planner=PLANNERS[planner], steps=steps, lanes=1, sec=seconds)
    # A saved window can shadow options from the top-level job.
    window.update(options)
    job.update(wins=[window], **options)
    path = folder / 'job.json'
    path.write_text(json.dumps(job, separators=(',', ':')))
    target = folder / 'sol.jsonl'
    target.unlink(missing_ok=True)
    start = time.monotonic()
    proc = subprocess.run([str(binary), str(path), str(target)], text=True, capture_output=True,
                          timeout=seconds + 90)
    elapsed = time.monotonic() - start
    (folder / 'log').write_text(proc.stderr + proc.stdout)
    if proc.returncode:
        raise RuntimeError(f'{planner} exited with {proc.returncode}, see {folder}/log')
    summary = [json.loads(s) for s in proc.stdout.splitlines() if s.startswith('{')]
    if len(summary) != 1 or 'err' in summary[0]:
        raise RuntimeError(f'{planner} calibration or job failed: {summary}, see {folder}/log')
    metrics = [json.loads(s[8:]) for s in proc.stderr.splitlines() if s.startswith('[route] ')]
    if PLANNERS[planner] and (len(metrics) != 1 or metrics[0]['planner'] != PLANNERS[planner]):
        raise RuntimeError('The selected fp executable did not run the requested planner')
    stats = metrics[0] if metrics else {}
    lineage = [json.loads(s[10:]) for s in proc.stderr.splitlines() if s.startswith("[lineage] ")]
    if lineage:
        stats["lineage"] = lineage[0]
    if stats and not (stats['steps'] == stats['beam_steps'] + stats['open_steps'] <= steps):
        raise AssertionError(stats)
    info = dict(name=planner, window=index, job=hashlib.sha256(path.read_bytes()).hexdigest(),
                seconds=round(elapsed, 4), search=stats, result=summary[0],
                solutions=hashlib.sha256(target.read_bytes()).hexdigest())
    (folder / 'metrics.json').write_text(json.dumps(info, indent=2, ensure_ascii=False) + '\n')
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--fp', type=Path, default=os.environ.get('FPBIN', Path(__file__).resolve().parents[1]/'cpp/fp'))
    parser.add_argument('--window', type=int, default=0)
    parser.add_argument('--steps', type=int, default=2_000_000)
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--planners', nargs='+', choices=PLANNERS, default=['beam', 'astar', 'hybrid'])
    parser.add_argument('--options', type=json.loads, default={}, help='Additional fp fields as a JSON object')
    args = parser.parse_args()
    if not 1 <= args.steps <= 10**12 or args.seconds <= 0 or args.window < 0:
        parser.error('invalid step limit, time limit or window index')
    for name in args.planners:
        data = measure(args.fp.resolve(), args.job, args.output/name, args.window, name, args.steps,
                       args.options, args.seconds)
        print(json.dumps(data, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
