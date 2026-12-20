"""Deterministic review candidates; never guess answers or mutate source content."""
from __future__ import annotations

import re
from typing import Any

BRAND_TYPOS = (
    (re.compile(r'\bAW5\b'), 'AWS'),
    (re.compile(r'\bQuickSiqht\b|\bQuickSgqht\b'), 'QuickSight'),
    (re.compile(r'\bAmazon 53\b'), 'Amazon S3'),
    (re.compile(r'\bsecond 53 bucket\b'), 'second S3 bucket'),
)
SUSPECT_BUCKET = re.compile(r'(?<![\w])53\s*(?:버킷|buckets?\b)', re.IGNORECASE)
FOREIGN_SCRIPT = re.compile(r'[\u0400-\u052f\u0900-\u097f\u0e00-\u0e7f]+')


def _text_fields(question: dict[str, Any]):
    for field in ('question_ko', 'question_en'):
        yield field, question.get(field, '')
    for index, choice in enumerate(question.get('choices', [])):
        for field in ('text_ko', 'text_en'):
            yield f'choices.{index}.{field}', choice.get(field, '')
    for index, explanation in enumerate(question.get('explanations', [])):
        for field in ('correct_answer_summary', 'core_reason', 'related_concepts', 'exam_traps', 'memory_summary'):
            yield f'explanations.{index}.{field}', explanation.get(field, '')
        for key, text in explanation.get('choice_analysis_json', {}).items():
            yield f'explanations.{index}.choice_analysis_json.{key}', text
        for keyword, text in enumerate(explanation.get('keywords_json', [])):
            yield f'explanations.{index}.keywords_json.{keyword}', text


def scan_question(question: dict[str, Any]) -> dict[str, Any]:
    findings = []
    for path, text in _text_fields(question):
        if not isinstance(text, str):
            findings.append({'field': path, 'kind': 'invalid_text', 'requires_review': True})
            continue
        corrected = text
        for pattern, replacement in BRAND_TYPOS:
            corrected = pattern.sub(replacement, corrected)
        if corrected != text:
            findings.append({'field': path, 'kind': 'brand_ocr', 'before': text, 'after': corrected, 'requires_review': True})
        # A standalone 53 may be a real count; never silently replace every number.
        if SUSPECT_BUCKET.search(corrected):
            findings.append({'field': path, 'kind': 'ambiguous_53', 'before': corrected, 'requires_review': True})
        if FOREIGN_SCRIPT.search(text):
            findings.append({'field': path, 'kind': 'foreign_script', 'before': text, 'requires_review': True})
    choices = question.get('choices', [])
    keys = [c.get('choice_key', c.get('key')) for c in choices]
    if not keys or len(keys) != len(set(keys)):
        findings.append({'field': 'choices', 'kind': 'invalid_choice_keys', 'requires_review': True})
    versions = [v for v in question.get('answer_versions', []) if v.get('is_current') and v.get('answer_source') == 'admin_final']
    if len(versions) != 1:
        findings.append({'field': 'answer_versions', 'kind': 'ambiguous_current_answer', 'requires_review': True})
    else:
        answers = versions[0].get('answers_json', [])
        if len(answers) != len(set(answers)) or len(answers) != question.get('required_answer_count') or not set(answers) <= set(keys):
            findings.append({'field': 'answer_versions', 'kind': 'invalid_answer_keys_or_count', 'requires_review': True})
    complete = [e for e in question.get('explanations', []) if e.get('language') == 'ko' and e.get('generation_status') == 'complete']
    for explanation in complete:
        if set(explanation.get('choice_analysis_json', {})) != set(keys):
            findings.append({'field': 'explanations', 'kind': 'incomplete_choice_analysis', 'requires_review': True})
        if any(not isinstance(explanation.get(field), str) or not explanation[field].strip() for field in (
            'correct_answer_summary', 'core_reason', 'exam_traps', 'related_concepts', 'memory_summary',
        )) or any(not isinstance(v, str) or not v.strip() for v in explanation.get('choice_analysis_json', {}).values()):
            findings.append({'field': 'explanations', 'kind': 'blank_explanation', 'requires_review': True})
    return {'question_id': question['question_id'], 'question_uid': question['question_uid'],
            'certification_code': question.get('certification_code'), 'domain_id': question.get('domain_id'),
            'has_complete_korean_explanation': bool(complete), 'findings': findings}
