"""Contratos separados: control sin bateria, simulacion reproducible."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from infraestructura import obtener_infraestructura, SIMULATION_FIELDS, DEFAULT
from configuracion_evse import obtener_configuraciones, obtener_configuraciones_validacion
from backend_control import BackendDemo
from control_adaptativo import Controlador
from reserva_adaptativa import ReservaAdaptativa
from test_continuidad import Reference


class SeparatedConfiguration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'infraestructura.json'
        self.data = dict(version=1, equipos=[dict(id='REAL_01', potencia_max_kw=7,
            max_conectores_activos=1, conectores=[dict(connector_id=1,
            potencia_min_kw=1.4, potencia_max_kw=7)])])
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data),encoding='utf-8')

    def test_control_works_without_simulation_file_battery_or_soc(self):
        configs = obtener_infraestructura(self.path)
        self.assertFalse(any(SIMULATION_FIELDS.intersection(c) for c in configs))
        backend = BackendDemo(configs, lambda e:None)
        manager = Controlador(backend, ReservaAdaptativa(Reference()),20,recovery_samples=1)
        backend.advance(0)
        state=manager.step(0,8)
        self.assertEqual(state['status'],'CONTROLADO',state['reason'])
        self.assertGreater(state['targets_kw']['REAL_01'],0)
        self.assertIsNone(state['measurements']['REAL_01']['soc_percent'])
        self.assertFalse((self.root/'simulacion.json').exists())

    def test_simulator_requires_explicit_vehicle_data(self):
        with self.assertRaises(FileNotFoundError): obtener_configuraciones(self.path)

    def test_infrastructure_rejects_fictitious_fields(self):
        for key in SIMULATION_FIELDS:
            with self.subTest(key=key):
                self.data['equipos'][0]['conectores'][0][key]=1
                self.save()
                with self.assertRaises(ValueError): obtener_infraestructura(self.path)
                del self.data['equipos'][0]['conectores'][0][key]

    def test_two_topologies_keep_four_points_and_vehicle_models(self):
        for suffix,stations in [('',4),('_multiconector',2)]:
            path=DEFAULT.with_name('infraestructura'+suffix+'.json')
            pure=obtener_infraestructura(path)
            merged=obtener_configuraciones_validacion(path)
            self.assertEqual(len(pure),4)
            self.assertEqual(len({c['equipment_id'] for c in pure}),stations)
            self.assertEqual([c['id'] for c in pure],[c['id'] for c in merged])
            for a,b in zip(pure,merged):
                self.assertTrue(all(b[k]==v for k,v in a.items()))
                self.assertIn('capacidad_kwh',b)
                self.assertIn('modelo_ev',b)
                self.assertEqual(b['factor_aceleracion'],1)
                self.assertEqual(b['potencia_inicial_kw'],0)

    def scenario(self):
        s=copy.deepcopy(json.loads(DEFAULT.with_name('simulacion.json').read_text())['conectores']['EVSE_01'])
        return dict(version=1,conectores={'REAL_01':s})

    def test_simulation_cannot_override_infrastructure(self):
        sim=self.scenario();sim['conectores']['REAL_01']['potencia_max_kw']=99
        path=self.root/'vehicles.json';path.write_text(json.dumps(sim))
        with self.assertRaises(ValueError):obtener_configuraciones(self.path,path)

    def test_mismatched_connector_rejected(self):
        sim=self.scenario();sim['conectores']['OTHER']=sim['conectores'].pop('REAL_01')
        path=self.root/'vehicles.json';path.write_text(json.dumps(sim))
        with self.assertRaises(ValueError):obtener_configuraciones(self.path,path)

    def test_custom_simulation_path_is_supported(self):
        scenario=self.scenario();scenario['conectores']['REAL_01']['soc_inicial']=37
        path=self.root/'vehicles.json';path.write_text(json.dumps(scenario))
        self.assertEqual(obtener_configuraciones(self.path,path)[0]['soc_inicial'],37)

    def test_invalid_soc_and_efficiency_rejected(self):
        for key,value in [('soc_inicial',float('nan')),('soc_objetivo',101),('eficiencia_carga',0),('watchdog_s',-1)]:
            sim=self.scenario();sim['conectores']['REAL_01'][key]=value
            path=self.root/'vehicles.json';path.write_text(json.dumps(sim))
            with self.assertRaises(ValueError):obtener_configuraciones(self.path,path)


if __name__=='__main__':unittest.main()
