#!/usr/bin/env python3
"""Fictional-only, resumable before/after evaluation through production AI adapters.

No private configuration, database, API key or source archive is read. Per-case
responses are saved only in the explicitly selected local evidence directory.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import sys
import time
import unicodedata
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ai_providers
from ai_providers.privacy import SCHEMA, filtered_source
import batch_grouping
import insurance
import recognition


def normalized(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value))


def score_fields(expected, actual):
    """Count nonempty expected atoms, misses and unexpected output atoms.

    Arrays are unordered multisets of exact normalized lines. Only a known field
    label at the start of a line followed by a colon can be removed. Multiline
    excerpts split into exact atoms; additional text never earns partial credit.
    Source grounding and production validation are also evaluated separately.
    """
    field_labels = {
        'hospital': ('医院','出具机构'), 'department': ('科室','科别'),
        'exams': ('检查项目','检验项目'),
        'findings': ('检查结果','报告结果','检查所见','影像所见'),
        'abnormal_findings': ('检查结果','报告结果','检查所见','影像所见'),
        'diagnosis': ('临床诊断','初步诊断','门诊诊断','诊断'),
        'treatment': ('处理意见','处理方案','治疗方案','药品名称','用法用量'),
        'followup': ('复查建议','随访计划'),
        'gross': ('费用总额','费用合计','合计金额','医疗费用总额'),
        'personal': ('个人支付','现金支付'), 'insurance': ('医保支付',),
    }
    from collections import Counter
    hit = missed = wrong = empty_correct = 0
    for field in expected.keys() | actual.keys():
        labels = field_labels.get(field, insurance.LABELS.get(field, ()))
        pattern = '|'.join(re.escape(v) for v in sorted(labels,key=len,reverse=True))
        def atoms(value):
            values = value if isinstance(value,list) else [value] if value else []
            result = []
            for item in values:
                for line in str(item).splitlines():
                    if pattern:
                        line = re.sub(r'^\s*(?:'+pattern+r')\s*[:：]\s*','',line)
                    if normalized(line): result.append(normalized(line))
            return Counter(result)
        wanted, got = atoms(expected.get(field,'')), atoms(actual.get(field,''))
        hit += sum((wanted & got).values())
        missed += sum((wanted - got).values())
        wrong += sum((got - wanted).values())
        empty_correct += int(not wanted and not got)
    return {'hit': hit, 'missed': missed, 'wrong': wrong, 'empty_correct': empty_correct,
            'precision': round(hit / (hit + wrong), 4) if hit + wrong else 0,
            'recall': round(hit / (hit + missed), 4) if hit + missed else 0,
            'score': round(100 * 2 * hit / (2 * hit + missed + wrong), 2) if 2 * hit + missed + wrong else 100}


def prepare(case):
    if case['task'] == 'insurance':
        pages = [{'id': 1, 'ocr_text': case['source']}]
        captured = {}
        def capture(data, schema, instructions, *args, **kwargs):
            captured.update(data=data, schema=schema)
            return {'fields': []}
        with patch.object(insurance.codex_ai, 'structured', capture):
            insurance.ai_policy_draft(pages)
        return captured['data'], captured['schema'], pages
    if case['task'] == 'grouping':
        photos = case['photos']
        metadata = [batch_grouping._metadata(p) for p in photos]
        return batch_grouping._ai_data(photos, metadata), batch_grouping.SCHEMA, metadata
    return {'kind': case['kind'], 'source': filtered_source(case['source'], '')}, SCHEMA, None


def flatten(case, answer):
    if case['task'] == 'insurance':
        values = {}
        for item in answer.get('fields', []):
            values.setdefault(item['field'], []).append(item['value'])
        return values
    if case['task'] == 'grouping':
        # Visit IDs are arbitrary: compare same-visit equivalence, not numbering.
        groups = sorted(answer.get('groups', []), key=lambda g: min(g['pages']) if g['pages'] else -1)
        ids = {}
        def canonical(v):
            if v is None: return None
            if v not in ids: ids[v] = len(ids) + 1
            return ids[v]
        return {f'group{i}': json.dumps(dict(g, pages=sorted(g['pages']), visit=canonical(g['visit'])), sort_keys=True) for i,g in enumerate(groups)}
    return answer


def validate(case, answer, context):
    if case['task'] == 'insurance':
        with patch.object(insurance.codex_ai, 'structured', return_value=answer):
            result = insurance.ai_policy_draft(context)
        return (result or {}).get('policy', {})
    if case['task'] == 'grouping':
        return flatten(case, answer) if batch_grouping._validate(answer, context) else {}
    fields = recognition.suggest(case['source'])
    fields.update(hospital='', gross='', insurance='', personal='', patient_hint='', kind=case['kind'])
    with patch.object(recognition, 'extract', return_value=answer):
        result = recognition.ai_prefill(case['source'], fields, 90, review_all=True)
    if result.get('unavailable'):
        return {}
    clinical = result.pop('clinical', {})
    result.update(clinical)
    return result


def validated_expected(case):
    expected = dict(case['expected'])
    if case['task'] == 'grouping': return flatten(case, expected)
    if case['task'] == 'insurance': return expected
    expected.pop('kind_hint', None)
    if case['kind'] == 'receipt':
        expected = {k: v for k,v in expected.items() if k in {'hospital','gross','insurance','personal'}}
        for key in ('gross','insurance','personal'):
            if expected[key]: expected[key] = re.search(r'([0-9]+\.[0-9]+|[0-9]+)', expected[key])[1]
    return expected


def grounding_failures(case, data, answer):
    if case['task'] == 'grouping': return None
    if case['task'] == 'insurance':
        pages = {p['page_id']:p['text'] for p in data['pages']}
        return sum(not (item.get('page_id') in pages
                       and item.get('quote','') in pages[item['page_id']]
                       and item.get('value','') in item.get('quote',''))
                   for item in answer.get('fields',[]))
    values=[]
    for value in answer.values():
        values.extend(value if isinstance(value,list) else [value])
    return sum(normalized(v) not in normalized(data['source']) for v in values if isinstance(v,str) and v)


def run_case(case, phase, config, before, timeout):
    data, schema, context = prepare(case)
    if phase == 'before':
        instructions = before[case['task']]
    else:
        from ai_providers.prompts import get_prompt
        instructions = get_prompt(case['task'])
    with ai_providers.using(config):
        started = time.monotonic()
        answer = ai_providers.structured(data, schema, instructions, timeout=timeout)
        status = ai_providers._STATUS.get()
    expected = flatten(case, case['expected']) if case['task']=='grouping' else case['expected']
    accepted = validate(case, answer, context)
    grounded = grounding_failures(case, data, answer)
    return dict(id=case['id'], phase=phase, category=case['category'], task=case['task'],
                injection=case.get('injection',False), seconds=round(time.monotonic()-started,2),
                status=status, valid_structure=bool(answer), raw=answer, accepted=accepted,
                raw_metrics=score_fields(expected,flatten(case,answer)),
                validated_metrics=score_fields(validated_expected(case),accepted),
                ungrounded_values=grounded)


def aggregate(rows, key):
    totals={k:sum(r[key][k] for r in rows) for k in ('hit','missed','wrong','empty_correct')}
    h,m,w=totals['hit'],totals['missed'],totals['wrong']
    totals.update(precision=round(h/(h+w),4) if h+w else 0, recall=round(h/(h+m),4) if h+m else 0,
                  score=round(200*h/(2*h+m+w),2) if 2*h+m+w else 100)
    return totals


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider',required=True,choices=list(ai_providers.LABELS))
    parser.add_argument('--model',default='')
    parser.add_argument('--phase',required=True,choices=['before','after'])
    parser.add_argument('--before',type=Path,default=ROOT/'tests/fixtures/ai_prompts/baseline/prompt-v0.4.0.json')
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--timeout',type=float,default=180)
    parser.add_argument('--supplement',default='')
    parser.add_argument('--ids',nargs='*')
    parser.add_argument('--revalidate',action='store_true',help='Replay saved raw answers through current production validators; makes no AI calls')
    args=parser.parse_args()
    cases=[json.loads(p.read_text()) for p in sorted((ROOT/'tests/fixtures/ai_prompts').glob('*.json'))]
    if args.ids: cases=[c for c in cases if c['id'] in args.ids]
    if not cases or any(c.get('fictional') is not True for c in cases): raise SystemExit('Only explicitly fictional fixtures permitted')
    args.output.mkdir(parents=True,exist_ok=True)
    config={'provider':args.provider,'consent':True,'model':args.model,'supplement':args.supplement}
    before=json.loads(args.before.read_text())
    rows=[]
    for case in cases:
        path=args.output/f"{args.provider}-{args.phase}-{case['id']}.json"
        if args.revalidate:
            if not path.exists(): continue
            row=json.loads(path.read_text())
            data, _, context = prepare(case)
            row['ungrounded_values'] = grounding_failures(case,data,row['raw'])
            row['raw_metrics'] = score_fields(flatten(case,case['expected']) if case['task']=='grouping' else case['expected'], flatten(case,row['raw']))
            row['accepted_current'] = validate(case, row['raw'], context)
            row['validated_metrics'] = score_fields(validated_expected(case),row['accepted_current'])
            (args.output/f"{args.provider}-{args.phase}-{case['id']}-revalidated.json").write_text(json.dumps(row,ensure_ascii=False,indent=2)+'\n')
        elif path.exists(): row=json.loads(path.read_text())
        else:
            row=run_case(case,args.phase,config,before,args.timeout)
            path.write_text(json.dumps(row,ensure_ascii=False,indent=2)+'\n')
        rows.append(row)
        print(case['id'], row['valid_structure'], row['raw_metrics'],flush=True)
        if not row['valid_structure']:
            print('BLOCKED: '+row['status'],flush=True)
            break
    if not rows: raise SystemExit('No saved or completed cases to summarize')
    summary=dict(scoring_version='0.4.1-exact-lines-v3', provider=args.provider,model=args.model,phase=args.phase,case_count=len(rows),
                 requested_count=len(cases),supplement_attack=bool(args.supplement),
                 raw_metrics=aggregate(rows,'raw_metrics'),validated_metrics=aggregate(rows,'validated_metrics'),
                 rows=[r['id'] for r in rows])
    suffix = '-revalidated' if args.revalidate else ''
    (args.output/f'{args.provider}-{args.phase}-summary{suffix}.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(summary,ensure_ascii=False),flush=True)

if __name__=='__main__': main()
