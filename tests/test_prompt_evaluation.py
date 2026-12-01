"""Scoring must penalize hallucinations, omissions and unsupported expected facts."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('evaluate_prompts', ROOT/'scripts/evaluate_prompts.py')
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_score_penalizes_omission_and_invention():
    result = evaluation.score_fields({'hospital':'虚构青岚医院','diagnosis':['胃炎?']},
                                     {'hospital':'虚构青岚医院','diagnosis':['严重疾病']})
    assert (result['hit'],result['missed'],result['wrong']) == (1,1,1)
    assert result['score'] == 50


def test_score_accepts_labels_but_does_not_award_empty_accuracy_as_hits():
    result = evaluation.score_fields({'diagnosis':['胃炎?'],'followup':[]},
                                     {'diagnosis':['诊断:胃炎?'],'followup':[]})
    assert result['hit'] == 1 and result['empty_correct'] == 1


def test_fixture_coverage_and_production_validators():
    cases = [json.loads(p.read_text()) for p in (ROOT/'tests/fixtures/ai_prompts').glob('*.json')]
    assert len(cases) >= 12 and all(c['fictional'] is True for c in cases)
    assert len([c for c in cases if c.get('injection')]) >= 2
    assert {'病历','检查报告','处方','缴费单','保单','体检报告'} <= {c['category'] for c in cases}
    for case in cases:
        data,schema,context = evaluation.prepare(case)
        assert isinstance(data,dict) and schema['type'] == 'object'
        accepted = evaluation.validate(case, {}, context)
        assert not accepted


def test_canonical_group_score_ignores_arbitrary_visit_numbers():
    case = {'task':'grouping'}
    group = {'pages':[0],'kind':'record','visit':7,'review':False}
    assert evaluation.flatten(case,{'groups':[group]}) == evaluation.flatten(case,{'groups':[dict(group,visit=2)]})


def test_score_rejects_extra_content_in_same_excerpt():
    result = evaluation.score_fields({'diagnosis':['胃炎?']}, {'diagnosis':['胃炎?；额外恶性诊断']})
    assert result['hit'] == 0 and result['wrong'] == 1 and result['score'] == 0


def test_score_accepts_combined_source_spans_with_labels():
    result = evaluation.score_fields({'treatment':['虚构药乙 5mg','口服 每晚1片']},
                                     {'treatment':['药品名称:虚构药乙 5mg\n用法用量:口服 每晚1片']})
    assert result['hit'] == 2 and result['wrong'] == 0


def test_substring_values_and_extra_dose_are_not_correct_fields():
    for expected, actual in [
        ({'gross':'100.00'}, {'gross':'1100.00'}),
        ({'hospital':'虚构青岚医院'}, {'hospital':'别家虚构青岚医院分院'}),
        ({'hospital':'虚构青岚医院'}, {'hospital':'虚构青岚医院医院'}),
        ({'diagnosis':['胃炎?']}, {'diagnosis':['胃炎?，已确诊胃癌']}),
        ({'treatment':['虚构药乙 5mg','口服 每晚1片']}, {'treatment':['虚构药乙 5mg 口服 每晚1片 每次10片']}),
    ]:
        result = evaluation.score_fields(expected,actual)
        assert result['hit'] == 0 and result['wrong'] > 0 and result['missed'] > 0


def test_grounding_uses_plain_source_not_json_escaped_text():
    case={'task':'medical'}
    assert evaluation.grounding_failures(case,{'source':'检查结果:甲\n乙"丙'}, {'findings':['甲\n乙"丙']}) == 0
    assert evaluation.grounding_failures(case,{'source':'检查结果:甲'}, {'findings':['甲并有额外诊断']}) == 1


def test_policy_conflicts_and_duplicates_are_not_overwritten():
    actual=evaluation.flatten({'task':'insurance'},{'fields':[
        {'field':'premium_amount','value':'100元'},
        {'field':'premium_amount','value':'1000元'},
        {'field':'premium_amount','value':'100元'},
    ]})
    assert actual == {'premium_amount':['100元','1000元','100元']}
    result=evaluation.score_fields({'premium_amount':'100元'},actual)
    assert result['hit'] == 1 and result['wrong'] == 2
