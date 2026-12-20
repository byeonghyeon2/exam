from copy import deepcopy

from app.services.content_quality import scan_question


def question():
    return {'question_id': 1, 'question_uid': 'test', 'required_answer_count': 1,
            'question_ko': '정상 문제', 'question_en': 'A normal question',
            'choices': [{'choice_key': k, 'text_ko': k, 'text_en': k} for k in 'AB'],
            'answer_versions': [{'answer_source': 'admin_final', 'is_current': True, 'answers_json': ['A']}],
            'explanations': []}


def test_brand_candidates_preserve_original_and_never_mutate_data():
    data = question()
    data['question_en'] = 'AW5 Glue writes to Amazon 53. QuickSiqht reads a second 53 bucket.'
    original = deepcopy(data)
    result = scan_question(data)
    finding = result['findings'][0]
    assert finding['before'] == original['question_en']
    assert finding['after'] == 'AWS Glue writes to Amazon S3. QuickSight reads a second S3 bucket.'
    assert finding['requires_review']
    assert data == original


def test_real_counts_and_route53_are_not_silently_replaced():
    data = question()
    data['question_en'] = 'Route 53 resolves names; 53 buckets exist.'
    result = scan_question(data)
    assert [f['kind'] for f in result['findings']] == ['ambiguous_53']
    assert 'after' not in result['findings'][0]


def test_scans_choice_and_explanation_text_not_only_question():
    data = question()
    data['choices'][0]['text_ko'] = 'Amazon 53 저장소'
    data['explanations'] = [{'language': 'en', 'core_reason': 'अर्थ', 'choice_analysis_json': {'A': 'AW5'}}]
    paths = {f['field'] for f in scan_question(data)['findings']}
    assert {'choices.0.text_ko', 'explanations.0.core_reason', 'explanations.0.choice_analysis_json.A'} <= paths


def test_answer_count_and_unknown_keys_require_review_not_guessed_answer():
    data = question()
    data['answer_versions'][0]['answers_json'] = ['Z', 'Z']
    result = scan_question(data)
    assert result['findings'][0]['kind'] == 'invalid_answer_keys_or_count'
    assert 'after' not in result['findings'][0]


def test_missing_explanations_are_not_misrepresented_as_complete():
    assert not scan_question(question())['has_complete_korean_explanation']
    data = question()
    data['explanations'] = [{'language': 'ko', 'generation_status': 'stale'}]
    assert not scan_question(data)['has_complete_korean_explanation']


def test_incomplete_existing_explanation_is_flagged():
    data = question()
    data['explanations'] = [{'language': 'ko', 'generation_status': 'complete', 'choice_analysis_json': {'A': ''}}]
    assert {f['kind'] for f in scan_question(data)['findings']} == {'incomplete_choice_analysis', 'blank_explanation'}
