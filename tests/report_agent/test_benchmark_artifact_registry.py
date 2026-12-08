import hashlib
import unittest
from unittest.mock import Mock
from report_agent.evaluation.artifact_registry import resolve_artifact_spec


class ArtifactRegistryTests(unittest.TestCase):
    def setUp(self):
        self.raw=b'candidate';self.sha=hashlib.sha256(self.raw).hexdigest()
        self.request={'cpt_sha256':self.sha,'artifact_role':'candidate','context':{'parameters':{'id':'001'}}}
        self.config={'artifacts':{},'allow_generated_candidates':True,'candidate_aliases':['READONLY']}
        self.contract=Mock(return_value={'original_alias':'READONLY','columns':[{'name':'id','type':'text'}]})

    def test_new_candidate_is_bound_without_changing_reference_registry(self):
        spec=resolve_artifact_spec(self.raw,self.request,self.config,self.contract)
        self.assertEqual(spec['parameters'],{'id':'001'})
        self.assertEqual(spec['registration'],'new_candidate_from_validated_catalog')
        self.assertEqual(self.config['artifacts'],{})

    def test_unknown_reference_and_wrong_fingerprint_never_reach_adapter(self):
        for change in [{'artifact_role':'reference'},{'artifact_role':'reference_after'},{'cpt_sha256':'bad'}]:
            with self.assertRaises(ValueError):resolve_artifact_spec(self.raw,{**self.request,**change},self.config,self.contract)
        self.contract.assert_not_called()

    def test_opt_in_and_registered_target_are_required(self):
        with self.assertRaises(ValueError):resolve_artifact_spec(self.raw,self.request,{**self.config,'allow_generated_candidates':False},self.contract)
        self.contract.return_value['original_alias']='OTHER'
        with self.assertRaises(ValueError):resolve_artifact_spec(self.raw,self.request,self.config,self.contract)

    def test_existing_reference_keeps_frozen_contract(self):
        spec={'original_alias':'REFERENCE','columns':[{'name':'id','type':'integer'}],'parameters':{}}
        result=resolve_artifact_spec(self.raw,self.request,{**self.config,'artifacts':{self.sha:spec}},self.contract)
        self.assertEqual(result,spec)
        self.contract.assert_not_called()

    def test_callback_failure_is_not_swallowed_or_registered(self):
        self.contract.side_effect=ValueError('unsafe')
        with self.assertRaises(ValueError):resolve_artifact_spec(self.raw,self.request,self.config,self.contract)
        self.assertFalse(self.config['artifacts'])
