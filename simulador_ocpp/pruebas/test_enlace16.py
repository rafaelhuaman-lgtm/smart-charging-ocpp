import unittest
from unittest.mock import Mock,patch
from confirmacion_continua import BackendSteVeContinuo
from datos_control import iso

class Enlace(unittest.TestCase):
    def setUp(self):
        self.box='ESP32_TEST_02'
        self.b=BackendSteVeContinuo([dict(id=self.box,potencia_max_kw=7.4)],Mock())
        self.api=self.b.adapter=Mock()
        self.api.set_limit.return_value={'status':'Accepted'}
        self.tx=dict(transaction_pk='103',charge_box_id=self.box,evse_id='1',
                     id_tag='U02',start_timestamp=iso(900),start_value=23000)
        self.api.transactions.return_value=[self.tx]
        self.b.link_status=Mock(return_value={self.box})
        self.clock=patch('backend_control.time.time',return_value=1000)
        self.now=self.clock.start()
        self.addCleanup(self.clock.stop)
        self.rows(999,23010)
        self.b.snapshot()
        self.b.permissions[self.box]=dict(tx='103',kw=2,valid_from=999)

    def rows(self,t,e,p=2000):
        self.api.readings.return_value=[
            dict(measurand='Power.Active.Import',unit='W',value=p,valueTimestamp=iso(t)),
            dict(measurand='Energy.Active.Import.Register',unit='Wh',value=e,valueTimestamp=iso(t))]

    def outage(self):
        self.b.link_status.return_value=set()
        self.now.return_value=1025
        self.assertFalse(self.b.snapshot())
        self.assertEqual(self.b.held_power(),7.4)
        self.b.link_status.return_value={self.box}
        self.assertFalse(self.b.snapshot())
        self.api.set_limit.assert_not_called()

    def test_continua(self):
        self.outage()
        self.now.return_value=1030
        self.rows(1029,23027)
        self.api.readings.return_value += [self.api.readings.return_value[1],dict(self.api.readings.return_value[1],valueTimestamp=iso(1010),value=23015)]
        before=self.b.snapshot()
        self.assertAlmostEqual(before[self.box]['session_energy_kwh'],.027)
        self.api.set_limit.assert_not_called()
        self.b.apply({self.box:1.8},before)
        self.api.set_limit.assert_called_once_with(self.box,'103',1.8)
        self.assertEqual(self.b.bound(self.box),7.4)
        self.now.return_value=1040
        self.b.observe_readings(self.box,self.tx,[dict(measurand='Power.Active.Import',unit='W',value=1800,valueTimestamp=iso(i)) for i in range(1031,1035)])
        self.assertEqual(self.b.bound(self.box),1.8)
    def test_exceso(self):
        self.outage()
        self.rows(1025,23026,3000)
        self.assertFalse(self.b.snapshot())
        self.api.set_limit.assert_called_once_with(self.box,'103',0)
    def test_sin_muestras(self):
        self.outage()
        self.now.return_value=1046
        self.assertFalse(self.b.snapshot())
        self.api.set_limit.assert_called_once_with(self.box,'103',0)
    def test_medidor_vencido_con_red(self):
        self.now.return_value=1030
        self.assertFalse(self.b.snapshot())
        self.api.set_limit.assert_not_called()
        self.now.return_value=1041
        self.assertFalse(self.b.snapshot())
        self.api.set_limit.assert_called_once_with(self.box,'103',0)

    def test_socket_obsoleto(self):
        self.now.return_value=1030
        self.assertFalse(self.b.snapshot())
        self.assertEqual(self.b.held_power(),7.4)
        self.now.return_value=1038
        self.rows(1036,23028)
        self.assertEqual(self.b.snapshot()[self.box]['power_kw'],2)
        self.api.set_limit.assert_not_called()

    def test_renovacion_perdida_sin_doble_reserva(self):
        from aislamiento_control import ConnectorFault
        self.api.set_limit.side_effect=TimeoutError('Respuesta OCPP incompleta')
        with self.assertRaises(ConnectorFault):
            self.b.issue(self.box,2,'renew_permission')
        self.api.set_limit.side_effect=None
        self.now.return_value=1007
        self.assertFalse(self.b.snapshot())
        self.assertEqual(self.b.held_power(),7.4)
        self.now.return_value=1017
        self.rows(1016,23019)
        before=self.b.snapshot()
        self.assertEqual(before[self.box]['power_kw'],2)
        self.assertEqual(self.b.held_power(),0)
        self.b.apply({self.box:1.8},before)
        self.assertEqual([call.args[2] for call in self.api.set_limit.call_args_list],[2,1.8])

    def test_cambio_no_confirmado_conserva_proteccion(self):
        from aislamiento_control import ConnectorFault
        self.api.set_limit.side_effect=TimeoutError()
        with self.assertRaises(ConnectorFault):
            self.b.issue(self.box,1.5,'reduce_permission')
        self.api.set_limit.side_effect=None
        self.assertFalse(self.b.snapshot())
        self.api.set_limit.assert_called_with(self.box,'103',0)

    def test_edad_fifo_comun(self):
        other='ESP32_TEST_03'
        self.b.configs[other]=dict(id=other,potencia_max_kw=15)
        self.b.link_status.return_value.add(other)
        self.api.transactions.return_value=[self.tx,dict(self.tx,charge_box_id=other,
            transaction_pk='104',start_timestamp=iso(901))]
        def delayed(tx):
            if tx=='104':self.now.return_value=1007
            return self.api.readings.return_value
        self.api.readings.side_effect=delayed
        rows=self.b.snapshot()
        self.assertEqual(rows[self.box]['session_age_s']-rows[other]['session_age_s'],1)
