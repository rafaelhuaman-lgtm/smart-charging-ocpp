import unittest
from registro_instalacion import InstallationEstimate, installation_point

class Total(unittest.TestCase):
    def setUp(self):
        self.model=InstallationEstimate()
        self.read=dict(status='CONTROLADO',base_kw=8,measured_total_kw=19.6,
            measurements={'A':dict(transaction_id='1',power_kw=6.6),'B':dict(transaction_id='2',power_kw=5)},
            operations=[dict(box='A',transaction_id='1',target_kw=6.7,status='Accepted')])
        self.fault=dict(status='DEGRADADO_CONECTOR',base_kw=8,measured_total_kw=None,
            measurements={'B':dict(transaction_id='2',power_kw=5)},
            isolated_connectors={'A':dict(transaction='1')}, unknown_ev_reserved_kw=7)
    def test_visual_only(self):
        self.assertIs(self.read,self.model.annotate(self.read))
        out=self.model.annotate(self.fault)
        self.assertEqual(installation_point(out)['display_estimate_kw'],19.7)
        self.assertIsNone(out['measured_total_kw'])
        self.assertEqual(out['unknown_ev_reserved_kw'],7)
        self.assertNotIn('display_estimate_kw',self.fault)
    def test_missing_and_changed_id(self):
        self.assertNotIn('display_estimate_kw',self.model.annotate(self.fault))
        self.model.annotate(self.read)
        self.fault['isolated_connectors']['A']['transaction']='3'
        self.assertNotIn('display_estimate_kw',self.model.annotate(self.fault))
    def test_rejected_and_zero(self):
        self.model.annotate(self.read)
        self.fault['operations']=[dict(box='A',transaction_id='1',target_kw=0,status='Rejected')]
        self.assertEqual(self.model.annotate(self.fault)['display_estimate_kw'],19.7)
        self.fault['isolated_connectors']['A']['zero_accepted']=True
        self.assertEqual(self.model.annotate(self.fault)['display_estimate_kw'],13)
    def test_incomplete(self):
        self.model.annotate(self.read)
        for update in [dict(base_kw=None),dict(waiting_first_meter=['C']),dict(measured_total_kw=19),dict(targets_kw={'C':3})]:
            self.assertNotIn('display_estimate_kw',self.model.annotate(dict(self.fault,**update)))
    def test_two_isolated(self):
        self.fault.update(measurements={},isolated_connectors={'A':dict(transaction='1'),'B':dict(transaction='2')},
           verified_limits={'A':['1',6.7],'B':['2',5]})
        self.assertEqual(self.model.annotate(self.fault)['display_estimate_kw'],19.7)
