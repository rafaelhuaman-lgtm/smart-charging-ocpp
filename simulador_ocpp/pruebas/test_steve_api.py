import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from steve_api import SteveApiAdapter


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.adapter = object.__new__(SteveApiAdapter)
        self.adapter.base_url = 'http://127.0.0.1:8180/steve'
        self.reply = {'taskId': 12, 'taskFinished': True, 'successResponses': [
            {'chargeBoxId': 'A', 'response': 'Accepted'}], 'errorResponses': [], 'exceptions': []}
        self.sent = []
        self.adapter.request = lambda path, payload=None: self.sent.append((path,payload)) or self.reply

    def test_json_order_includes_session_and_connector(self):
        result = self.adapter.set_limit('A', 9, 4.5, connector=2)
        self.assertEqual(self.sent[0], ('/api/v1/smart-charging/limits',
            {'chargeBoxId':'A','connectorId':2,'transactionId':9,'limitKw':4.5}))
        self.assertEqual(result['task_id'], 12)
        self.assertEqual(result['transport'], 'steve-json-v1')

    def test_incomplete_rejected_and_wrong_station_are_not_success(self):
        variants = [dict(self.reply,taskFinished=False),
                    dict(self.reply,successResponses=[{'chargeBoxId':'A','response':'Rejected'}]),
                    dict(self.reply,successResponses=[{'chargeBoxId':'B','response':'Accepted'}]),
                    dict(self.reply,exceptions=[{'exceptionMessage':'connection lost'}])]
        for value in variants:
            self.reply=value
            with self.assertRaises((RuntimeError,TimeoutError)): self.adapter.set_limit('A',9,2)
        self.assertEqual(len(self.sent),4)  # Never automatically retries a POST.

    def test_nonfinite_negative_and_excessive_power_never_sent(self):
        for value in [float('nan'),float('inf'),-1,1001]:
            with self.assertRaises(ValueError): self.adapter.set_limit('A',9,value)
        self.assertEqual(self.sent,[])

    def test_transaction_mapping_preserves_start_counter(self):
        self.reply=[dict(id=9,chargeBoxId='A',connectorId=2,ocppIdTag='SIM',startTimestamp='2026-01-01T00:00:00Z',startValue='12000')]
        row=self.adapter.transactions()[0]
        self.assertEqual(row['transaction_pk'],'9')
        self.assertEqual(row['evse_id'],'2')
        self.assertEqual(row['start_value'],'12000')

    def test_remote_cleartext_is_rejected_before_credentials(self):
        with self.assertRaisesRegex(ValueError,'HTTPS'):SteveApiAdapter('http://192.0.2.1/steve')

    def test_contract_version_must_match(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'credentials.json'
            path.write_text(json.dumps({'username':'test','password':'test'}))
            with patch.object(SteveApiAdapter,'request',return_value={'contractVersion':99,'unit':'kW'}):
                with self.assertRaisesRegex(RuntimeError,'incompatible'):SteveApiAdapter(credentials=path)


if __name__=='__main__':unittest.main()
