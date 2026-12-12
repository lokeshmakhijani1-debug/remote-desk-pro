"""Check or replay a saved workflow on this laptop only (no relay, no Railway).

  python scripts/test_workflow_local.py                  list local workflows
  python scripts/test_workflow_local.py FILE             check only, nothing is clicked
  python scripts/test_workflow_local.py FILE --var name=Asha --csv rows.csv
  python scripts/test_workflow_local.py FILE --run       real replay on this laptop
"""
import argparse, csv, json, os, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import workflow_schema
from agent.workflow_engine import WorkflowReplayEngine, workflow_directory


def check(path, rows):
    """Return a list of problems; performs no desktop input."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        workflow_schema.validate_host_workflow(data)
    except Exception as exc:
        return [f'Host would reject this file: {exc}']
    problems = []
    engine = WorkflowReplayEngine(Path(path).parent)
    for number, row in enumerate(rows, 1):
        known = dict(row)
        for index, step in enumerate(data['steps'], 1):
            missing = engine._unresolved(engine._substitute(step, known))
            if missing:
                problems.append(f'Row {number}, step {index}: no value for {sorted(missing)}')
            if step.get('extract_to'):
                known[step['extract_to']] = 'extracted'
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('file', nargs='?')
    parser.add_argument('--var', action='append', default=[], metavar='NAME=VALUE')
    parser.add_argument('--csv', help='one replay per data row')
    parser.add_argument('--run', action='store_true', help='really click and type on this laptop')
    args = parser.parse_args(argv)
    if not args.file:
        for item in sorted(workflow_directory().glob('workflow_*.json')):
            print(item)
        return 0
    variables = dict(pair.split('=', 1) for pair in args.var if '=' in pair)
    rows = [variables]
    if args.csv:
        with open(args.csv, encoding='utf-8-sig', newline='') as handle:
            rows = [{**variables, **row} for row in csv.DictReader(handle)]
    problems = check(args.file, rows or [variables])
    for problem in problems:
        print('PROBLEM:', problem)
    if problems:
        return 1
    print('CHECK OK: file is valid and every variable has a value.')
    if not args.run:
        return 0
    print('Replaying on THIS laptop in 5 seconds. Move the mouse to the top-left corner to abort.')
    time.sleep(5)
    result = WorkflowReplayEngine(Path(args.file).parent).replay(
        Path(args.file), batch_records=rows, checkpoint_path=Path(tempfile.mkdtemp()) / 'checkpoint.json',
        status_callback=lambda state, detail: print(state, detail))
    print(workflow_schema.describe_result(result))
    return 0 if result.get('status') == 'completed' else 1


if __name__ == '__main__':
    sys.exit(main())
