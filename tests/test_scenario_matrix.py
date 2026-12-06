"""直接运行场景目录中的真实输入，检查范围、补证与金额闸门。"""
import json
from pathlib import Path
import tempfile
import unittest

from anli.intake import build_profile, extract_evidence
from anli.materials import parse_material
from anli.models import Role
from anli.orchestrator import Orchestrator
from anli.state import StateStore
from anli.stores import CaseStore, LawStore

ROOT = Path(__file__).resolve().parent.parent
CATALOG = json.loads((ROOT/'data/test_scenarios.json').read_text(encoding='utf-8'))

def run_scenario(scenario, role):
    data=scenario['roles'][role]
    with tempfile.TemporaryDirectory() as directory:
        facts=[]
        for file in data['files']:
            path=Path(directory)/file['name']
            path.write_text(file['text'],encoding='utf-8')
            facts.append(parse_material(path,file['name']))
        profile=build_profile(data['desc'],region=scenario['region'],
            file_names=[f['name'] for f in data['files']],confirmed_evidence=data['evidence'],material_facts=facts,role=role)
    engine=Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'),CaseStore.load(ROOT/'data/cases.seed.json'),StateStore())
    record=engine.run(task_id=scenario['id']+'-'+role,role=Role(role),profile=profile,expectation=data['expect'])
    return record

class ScenarioMatrixTest(unittest.TestCase):
    def test_list_negation_does_not_leak_past_affirmative_turn(self):
        strong, weak = extract_evidence('没有事故认定书、误工证明、工资流水和交通费票据，但有医疗费票据。')
        self.assertIn('医疗费票据',strong)
        for evidence in ('事故认定书','误工证明','工资流水','交通费票据'):
            self.assertNotIn(evidence,strong)
            self.assertIn(evidence,weak)

    def test_all_scenarios_and_roles_reach_expected_gate(self):
        for s in CATALOG:
            for role in ('claimant','defendant','judge'):
                with self.subTest(scenario=s['id'],role=role):
                    record=run_scenario(s,role)
                    self.assertEqual(record.state.value,s['expected_state'])
                    self.assertEqual(record.extra.get('llm_calls',0),0)
                    if s['category'] in ('刑事','行政'):
                        self.assertEqual(record.extra['out_of_scope']['kind'],s['category'])
                        self.assertIsNone(record.assessment)
                        self.assertEqual([a.kind for a in record.artifacts],['out_of_scope'])

    def test_no_evidence_does_not_pass_as_submitted_receipts(self):
        for s in CATALOG:
            if s['category']!='民事' or s['expected_state']!='NEEDS_EVIDENCE' or s['evidence_level']!='无证据': continue
            for role in s['roles']:
                with self.subTest(scenario=s['id'],role=role):
                    r=run_scenario(s,role)
                    self.assertTrue(any(row['missing'] for row in r.extra['evidence_request']))
                    self.assertFalse(any('已上传' in source or '用户确认已有' in source for source in r.profile.evidence_sources.values()))

    def test_responsibility_is_same_in_all_roles(self):
        for id,share in [('civil-01',1.0),('civil-07',0.0),('civil-08',0.5)]:
            s=next(s for s in CATALOG if s['id']==id)
            for role in s['roles']:
                with self.subTest(scenario=id,role=role):
                    self.assertEqual(run_scenario(s,role).profile.responsibility_ratio,share)

    def test_text_attachment_really_gets_parsed(self):
        s=next(s for s in CATALOG if s['id']=='civil-20')
        r=run_scenario(s,'claimant')
        facts=r.profile.extra['material_facts']
        self.assertEqual(len(facts),1)
        self.assertTrue(facts[0]['parsed'])
        self.assertIn(3200,facts[0]['amounts'])
        self.assertIn('材料正文中读到',r.profile.evidence_sources['医疗费票据'])
