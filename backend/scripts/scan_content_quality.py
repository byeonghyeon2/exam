"""Scan a read-only production content export; no database or AI requests."""
import argparse
import json
from collections import Counter
from pathlib import Path

from app.services.content_quality import scan_question
from scripts.explanation_bundle import read_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    data = read_json(args.file)
    rows = [scan_question(question) for question in data['questions']]
    result = {'source_captured_at': data.get('captured_at'), 'questions_checked': len(rows),
              'finding_counts': dict(Counter(f['kind'] for row in rows for f in row['findings'])),
              'missing_complete_korean_explanations': [r['question_id'] for r in rows if not r['has_complete_korean_explanation']],
              'items': [r for r in rows if r['findings']]}
    with args.output.open('x', encoding='utf-8') as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({'questions_checked': len(rows), 'questions_flagged': len(result['items']), 'finding_counts': result['finding_counts']}))


if __name__ == '__main__':
    main()
